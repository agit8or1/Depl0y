"""Setup API endpoints for automated configuration"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from app.api.auth import require_admin
from app.core.errors import api_error
from app.core.identifiers import check_node_name
from app.models import ProxmoxHost, ProxmoxNode
from app.core.database import get_db
from sqlalchemy.orm import Session
import logging
from app.services.host_ssh import ssh_address
from app.services.execution import join, on_node, run_local, run_ssh, shell
import shutil
import subprocess  # nosec B404 - only for TimeoutExpired
import os

logger = logging.getLogger(__name__)

router = APIRouter()


SSH_KEY = "/opt/depl0y/.ssh/id_rsa"

# Adds one public key to root's authorized_keys, once
_ADD_KEY = ("mkdir -p ~/.ssh && chmod 700 ~/.ssh && echo {key} >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys "
            "&& sort -u ~/.ssh/authorized_keys -o ~/.ssh/authorized_keys")

# Runs on the node that serves the API, with the node names as its arguments. Node-to-node SSH
# checks each target against the cluster's own record of its host key
# (/etc/pve/nodes/<node>/ssh_known_hosts), as Proxmox does itself.
_CLUSTER_KEYS_SCRIPT = r"""
set -e
[ -f ~/.ssh/id_rsa ] || ssh-keygen -t rsa -b 4096 -f ~/.ssh/id_rsa -N '' -q
PUB_KEY=$(cat ~/.ssh/id_rsa.pub)
hop() {
    echo "-o BatchMode=yes -o HostKeyAlias=$1 -o UserKnownHostsFile=/etc/pve/nodes/$1/ssh_known_hosts -o GlobalKnownHostsFile=none -o StrictHostKeyChecking=yes"
}
SELF=$(hostname)
for node in "$@"; do
    ssh-copy-id $(hop "$node") -i ~/.ssh/id_rsa.pub "root@$node" 2>/dev/null || true
    ssh $(hop "$node") "root@$node" "mkdir -p ~/.ssh && chmod 700 ~/.ssh && echo \"$PUB_KEY\" >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys && sort -u ~/.ssh/authorized_keys -o ~/.ssh/authorized_keys" 2>/dev/null </dev/null || true
done
# Reverse keys: each node can also reach this one
for node in "$@"; do
    ssh $(hop "$node") "root@$node" "ssh-keygen -t rsa -b 4096 -f ~/.ssh/id_rsa -N '' -q 2>/dev/null || true; ssh-copy-id $(hop "$SELF") -i ~/.ssh/id_rsa.pub root@$SELF 2>/dev/null || true" 2>/dev/null </dev/null || true
done
echo SSH_SETUP_COMPLETE
"""


class CloudImageSetupRequest(BaseModel):
    proxmox_password: str


class ProxmoxClusterSSHRequest(BaseModel):
    proxmox_password: str


@router.post("/cloud-images/enable")
def enable_cloud_images(
    request: CloudImageSetupRequest,
    db: Session = Depends(get_db),
    current_user=Depends(require_admin)
):
    """
    Automatically enable cloud images by running the setup script
    This sets up SSH access to Proxmox for cloud image template creation
    """
    try:
        # Get Proxmox host
        host = db.query(ProxmoxHost).first()
        if not host:
            raise HTTPException(
                status_code=404,
                detail="No Proxmox host configured. Please add a Proxmox host first."
            )

        proxmox_host = ssh_address(host)
        password = request.proxmox_password

        if not password:
            raise HTTPException(
                status_code=400,
                detail="Proxmox root password is required"
            )

        logger.info(f"Starting cloud image setup for host {proxmox_host}")

        if run_ssh(proxmox_host, shell("echo test"), timeout=15).ok:
            logger.info("SSH already configured")
            return {
                "success": True,
                "already_configured": True,
                "message": "SSH access is already configured! Cloud images are ready to use."
            }

        if not shutil.which("sshpass"):
            logger.info("Installing sshpass")
            # The exact command that sudoers allows
            run_local(["/usr/bin/sudo", "/usr/bin/apt-get", "install", "-y", "-qq", "sshpass"], timeout=120, check=True)

        if not os.path.exists(SSH_KEY):
            logger.info("Generating SSH key")
            os.makedirs(os.path.dirname(SSH_KEY), mode=0o700, exist_ok=True)
            run_local(["ssh-keygen", "-t", "rsa", "-b", "4096", "-f", SSH_KEY, "-N", "", "-q"], timeout=60, check=True)

        logger.info(f"Copying SSH key to {proxmox_host}")
        with open(f"{SSH_KEY}.pub") as f:
            public_key = f.read().strip()
        run_ssh(proxmox_host, shell(_ADD_KEY, key=public_key), password=password, timeout=30, check=True)

        verified = run_ssh(proxmox_host, shell("echo SSH_CONFIGURED"), timeout=15, check=True)
        if "SSH_CONFIGURED" not in verified.stdout:
            raise RuntimeError("SSH verification failed")

        logger.info("Cloud image setup completed successfully")

        return {
            "success": True,
            "already_configured": False,
            "message": "SSH access configured successfully! Cloud images are now enabled.",
            "details": {
                "host": proxmox_host,
                "ssh_key": f"{SSH_KEY}.pub"
            }
        }

    except subprocess.TimeoutExpired:
        logger.error("Setup timed out")
        raise HTTPException(
            status_code=408,
            detail="Setup operation timed out. Please check network connectivity to Proxmox."
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Cloud image setup failed: {e}")
        raise api_error(500, 'Failed to enable cloud images', e)


@router.post("/proxmox-cluster-ssh/enable")
def enable_proxmox_cluster_ssh(
    request: ProxmoxClusterSSHRequest,
    db: Session = Depends(get_db),
    current_user=Depends(require_admin)
):
    """
    Set up SSH access between Proxmox cluster nodes
    This allows the deployment system to target specific nodes for template creation
    """
    try:
        # Get Proxmox host
        host = db.query(ProxmoxHost).first()
        if not host:
            raise HTTPException(
                status_code=404,
                detail="No Proxmox host configured. Please add a Proxmox host first."
            )

        # Get all nodes
        nodes = db.query(ProxmoxNode).filter(ProxmoxNode.host_id == host.id).all()
        if len(nodes) < 2:
            return {
                "success": True,
                "already_configured": True,
                "message": "Only one node detected - inter-node SSH not needed for single node setups."
            }

        proxmox_host = ssh_address(host)
        password = request.proxmox_password

        if not password:
            raise HTTPException(
                status_code=400,
                detail="Proxmox root password is required"
            )

        logger.info("Starting inter-node SSH setup for Proxmox cluster")

        node_names = [check_node_name(n.node_name) for n in nodes]
        test_node_1, test_node_2 = node_names[0], node_names[1]

        def hop_works() -> bool:
            result = run_ssh(proxmox_host, on_node(test_node_2, test_node_2, shell("echo VERIFIED")), timeout=20)
            return result.ok and "VERIFIED" in result.stdout

        if hop_works():
            logger.info("Inter-node SSH already configured")
            return {
                "success": True,
                "already_configured": True,
                "message": "Inter-node SSH is already configured! Nodes can communicate with each other."
            }

        logger.info("Setting up SSH keys between nodes...")
        # `bash -c script name arg...`: the names are arguments, not text in the script
        run_ssh(proxmox_host, join(["bash", "-c", _CLUSTER_KEYS_SCRIPT, "depl0y-setup", *node_names]),
                password=password, timeout=120, check=True)

        logger.info("Verifying inter-node SSH connectivity...")
        if not hop_works():
            raise RuntimeError("Inter-node SSH verification failed")

        logger.info("Inter-node SSH setup completed successfully")

        return {
            "success": True,
            "already_configured": False,
            "message": f"Inter-node SSH configured successfully! All {len(nodes)} nodes can now communicate.",
            "details": {
                "nodes": node_names,
                "tested": f"{test_node_1} → {test_node_2}"
            }
        }

    except subprocess.TimeoutExpired:
        logger.error("Setup timed out")
        raise HTTPException(
            status_code=408,
            detail="Setup operation timed out. Please check network connectivity."
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Inter-node SSH setup failed: {e}")
        raise api_error(500, 'Failed to enable inter-node SSH', e)

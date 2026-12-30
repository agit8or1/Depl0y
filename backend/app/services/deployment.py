"""VM deployment service"""
from app.core.logsafe import log_safe
from typing import Dict, Any, Optional
from sqlalchemy.orm import Session
from app.models import (
    VirtualMachine,
    VMStatus,
    ProxmoxHost,
    ProxmoxNode,
    ISOImage,
    OSType,
)
from app.core.identifiers import check_file_name, check_node_name, check_storage_id, check_vmid
from app.core.timeutil import utcnow
from app.services.proxmox import ProxmoxService
from app.services.cloudinit import (
    build_deploy_user_data, check_cpu_baseline, deploy_snippet_extension,
    resolve_os_family,
)
from app.services.vmid_reservations import release_vmid, reserve_vmid
from app.core.security import decrypt_data
import logging
import os
import subprocess  # nosec B404 - only for TimeoutExpired; execution.py runs the commands
from app.services.host_ssh import ssh_address
from app.services import execution
from app.services.execution import shell
import re
import threading
import time
from collections import defaultdict

logger = logging.getLogger(__name__)

LOCK_ATTEMPTS = 20
LOCK_WAIT = 15           # seconds between attempts: five minutes in all
TEMPLATE_MARKER = "Depl0y cloud image template"
_template_locks = defaultdict(threading.Lock)   # (host id, node, image id): one build at a time


def _template_name(cloud_image) -> str:
    """The image's name as a DNS name, which Proxmox requires."""
    name = re.sub(r"[^a-z0-9.-]+", "-", cloud_image.name.lower())
    return re.sub(r"-+", "-", name).strip("-.")[:63].rstrip("-.") or f"cloud-image-{cloud_image.id}"


def _public_reason(exc: Exception) -> str:
    """What the VM page shows. A failed command's output can hold paths and addresses, so
    it stays in the log."""
    if isinstance(exc, (execution.CommandFailed, subprocess.TimeoutExpired)):
        return "A command on the Proxmox host failed or timed out; details are in the Depl0y server log"
    return str(exc)


class DeploymentService:
    """Service for deploying VMs"""

    def __init__(self, db: Session):
        self.db = db
        self._reserved_vmids = []   # VMIDs this deploy holds until it ends

    def _retry_while_locked(self, operation_func, attempts: int = LOCK_ATTEMPTS):
        """Run a Proxmox call, waiting while another task holds the guest's lock.

        The lock is never removed here: it belongs to a clone, backup or migration that is
        still running, and working on the disks next to it damages the guest.
        """
        for attempt in range(1, attempts + 1):
            try:
                return operation_func()
            except Exception as e:
                message = str(e)
                if "is locked" not in message and "can't lock file" not in message:
                    raise
                if attempt == attempts:
                    raise RuntimeError(
                        "The VM or its template stayed locked by another Proxmox task. Try again when that task "
                        "has finished.") from e
                logger.info(f"Guest is locked by another task, waiting (attempt {attempt}/{attempts})")
                time.sleep(LOCK_WAIT)

    def _ensure_virtio_iso(
        self,
        proxmox: ProxmoxService,
        node_name: str,
        storage: str = "local"
    ) -> Optional[str]:
        """
        Ensure VirtIO drivers ISO exists in storage, download if needed

        Args:
            proxmox: ProxmoxService instance
            node_name: Node name where to check/download
            storage: Storage name (default: local)

        Returns:
            ISO path if available, None otherwise
        """
        try:
            virtio_filename = "virtio-win.iso"

            # Check if VirtIO ISO already exists in storage
            logger.info(f"Checking for VirtIO ISO in {storage}:iso/")
            try:
                storage_content = proxmox.proxmox.nodes(node_name).storage(storage).content.get()
                for item in storage_content:
                    if item.get('volid', '').endswith(virtio_filename):
                        logger.info(f"Found existing VirtIO ISO: {item['volid']}")
                        return f"{storage}:iso/{virtio_filename}"
            except Exception as e:
                logger.warning(f"Could not check storage content: {e}")

            # VirtIO ISO not found, download it
            logger.info(f"VirtIO ISO not found in {storage}, downloading...")

            # Use latest stable VirtIO drivers ISO URL
            virtio_url = "https://fedorapeople.org/groups/virt/virtio-win/direct-downloads/stable-virtio/virtio-win.iso"

            # Download ISO to storage using Proxmox API
            logger.info(f"Downloading VirtIO ISO from {virtio_url}")
            download_task = proxmox.proxmox.nodes(node_name).storage(storage).download_url.post(
                content='iso',
                filename=virtio_filename,
                url=virtio_url
            )

            logger.info(f"VirtIO ISO download initiated: {download_task}")

            # Wait for download to complete (with timeout)
            max_wait = 300  # 5 minutes timeout
            waited = 0
            while waited < max_wait:
                try:
                    # Check if ISO now exists
                    storage_content = proxmox.proxmox.nodes(node_name).storage(storage).content.get()
                    for item in storage_content:
                        if item.get('volid', '').endswith(virtio_filename):
                            logger.info(f"VirtIO ISO download completed: {item['volid']}")
                            return f"{storage}:iso/{virtio_filename}"
                except Exception:
                    pass

                time.sleep(5)
                waited += 5

            logger.warning("VirtIO ISO download timed out")
            return None

        except Exception as e:
            logger.error(f"Failed to ensure VirtIO ISO: {e}")
            return None

    def deploy_linux_vm(self, vm_id: int, extra_vm_config: Optional[Dict[str, Any]] = None) -> bool:
        """Deploy, then give back the VMID reservation (the VM exists by then, or the deploy failed).

        extra_vm_config: additional Proxmox VM config keys (e.g. hostpci0 for GPU
        passthrough) applied with the hardware settings, before the first start.
        """
        try:
            if extra_vm_config:
                return self._deploy_linux_vm(vm_id, extra_vm_config=extra_vm_config)
            return self._deploy_linux_vm(vm_id)
        finally:
            for vmid in self._reserved_vmids:
                release_vmid(vmid)
            self._reserved_vmids = []

    def _ensure_iso_on_proxmox(self, vm, iso, proxmox, node, iso_storage):
        """Upload a library ISO to the node's ISO storage unless it is there; return its volume ID."""
        # Sanitize filename for Proxmox (replace spaces and special chars)
        # Proxmox has issues with spaces and parentheses in filenames
        import re
        sanitized_filename = re.sub(r'[^\w\.-]', '_', iso.filename)
        logger.info(f"Original filename: {iso.filename}, Sanitized: {sanitized_filename}")

        # Check if ISO exists on Proxmox storage (with sanitized name)
        logger.info(f"Checking if ISO {sanitized_filename} exists on {node.node_name}:{iso_storage}")
        iso_exists = proxmox.iso_exists_on_storage(node.node_name, iso_storage, sanitized_filename)

        if not iso_exists:
            logger.info(f"ISO {sanitized_filename} not found on Proxmox, uploading...")

            # Define progress callback to update VM status
            def update_progress(percent, message):
                vm.status_message = message
                self.db.commit()
                logger.info(f"Upload progress: {message}")

            vm.status_message = f"Uploading ISO {iso.name} to Proxmox (this may take several minutes)..."
            self.db.commit()

            # Upload ISO to Proxmox with sanitized filename
            upload_success = proxmox.upload_iso(
                node_name=node.node_name,
                storage=iso_storage,
                iso_path=iso.storage_path,
                filename=sanitized_filename,
                progress_callback=update_progress
            )

            if not upload_success:
                raise Exception(f"Failed to upload ISO {sanitized_filename} to Proxmox")

            logger.info(f"Successfully uploaded ISO {sanitized_filename} to Proxmox")
            vm.status_message = "ISO upload complete! Preparing VM configuration..."
            self.db.commit()
        else:
            logger.info(f"ISO {sanitized_filename} already exists on Proxmox")
            vm.status_message = "ISO found on Proxmox. Preparing VM configuration..."
            self.db.commit()

        return f"{iso_storage}:iso/{sanitized_filename}"

    def _deploy_linux_vm(
        self,
        vm_id: int,
        extra_vm_config: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """
        Deploy a Linux VM with cloud-init

        Args:
            vm_id: Database ID of the VM to deploy
            extra_vm_config: Extra Proxmox config keys applied before the first start

        Returns:
            True if deployment successful, False otherwise
        """
        try:
            # Get VM record
            vm = self.db.query(VirtualMachine).filter(VirtualMachine.id == vm_id).first()
            if not vm:
                logger.error('VM %s not found', log_safe(vm_id))
                return False

            logger.info(f"Starting Linux VM deployment for VM ID {vm_id}, Name: {vm.name}, OS: {vm.os_type.value}")

            # Update status
            vm.status = VMStatus.CREATING
            vm.status_message = "Initializing VM deployment..."
            self.db.commit()

            # Get Proxmox host
            vm.status_message = "Connecting to Proxmox datacenter..."
            self.db.commit()
            host = (
                self.db.query(ProxmoxHost)
                .filter(ProxmoxHost.id == vm.proxmox_host_id)
                .first()
            )
            if not host:
                raise Exception("Proxmox host not found")

            # Get node
            vm.status_message = "Locating target node..."
            self.db.commit()
            node = self.db.query(ProxmoxNode).filter(ProxmoxNode.id == vm.node_id).first()
            if not node:
                raise Exception("Proxmox node not found")

            # Initialize Proxmox service
            vm.status_message = "Establishing connection to Proxmox API..."
            self.db.commit()
            proxmox = ProxmoxService(host)

            # Get next VMID
            vm.status_message = "Allocating VM ID..."
            self.db.commit()
            vmid = reserve_vmid(proxmox.proxmox)
            self._reserved_vmids.append(vmid)
            vm.vmid = vmid
            logger.info(f"Allocated VMID {vmid} for VM {vm.name}")

            # Check if using cloud image instead of ISO
            if vm.cloud_image_id:
                from app.models import CloudImage
                cloud_image = self.db.query(CloudImage).filter(CloudImage.id == vm.cloud_image_id).first()
                if not cloud_image:
                    raise Exception("Cloud image not found")

                logger.info(f"Using cloud image {cloud_image.name} for VM {vm.name}")
                return self._deploy_from_cloud_image(
                    vm, host, node, proxmox, vmid, cloud_image, extra_vm_config=extra_vm_config
                )
            if extra_vm_config:
                raise Exception("Extra VM config (e.g. GPU passthrough) needs a cloud-image deployment")

            # Get ISO if specified
            vm.status_message = "Preparing installation media..."
            self.db.commit()
            iso_path = None
            if vm.iso_id:
                iso = self.db.query(ISOImage).filter(ISOImage.id == vm.iso_id).first()
                if iso:
                    # Use user-selected ISO storage or default to 'local'
                    iso_storage = vm.iso_storage if vm.iso_storage else "local"
                    logger.info(f"Using ISO storage: {iso_storage}")

                    iso_path = self._ensure_iso_on_proxmox(vm, iso, proxmox, node, iso_storage)

            # Create VM
            vm.status_message = f"Creating VM {vmid} on node {node.node_name}..."
            self.db.commit()
            logger.info(f"Creating VM {vmid} on node {node.node_name}")

            # Use selected storage or default to local-lvm
            storage = vm.storage if vm.storage else "local"
            network_bridge = vm.network_bridge if vm.network_bridge else "vmbr0"
            logger.info(f"Using storage: {storage}, network bridge: {network_bridge} for VM {vmid}")

            success = proxmox.create_vm(
                node_name=node.node_name,
                vmid=vmid,
                name=vm.name,
                sockets=vm.cpu_sockets,
                cores=vm.cpu_cores,
                memory=vm.memory,
                disk_size=vm.disk_size,
                storage=storage,
                iso=iso_path,
                network_bridge=network_bridge,
                # Advanced options
                cpu_type=vm.cpu_type or "host",
                cpu_flags=vm.cpu_flags,
                numa_enabled=vm.numa_enabled or False,
                bios_type=vm.bios_type or "seabios",
                machine_type=vm.machine_type or "pc",
                vga_type=vm.vga_type or "std",
                boot_order=vm.boot_order or "cdn",
                network_interfaces=vm.network_interfaces,
            )

            if not success:
                raise Exception("Failed to create VM in Proxmox")

            # Wait a moment for Proxmox to finalize VM creation
            vm.status_message = "VM created successfully! Finalizing configuration..."
            self.db.commit()
            logger.info(f"Waiting for Proxmox to finalize VM {vmid} configuration...")
            time.sleep(2)

            # NOTE: Cloud-init only works with cloud images, not ISO deployments
            # ISO deployments always require manual setup through the installer
            logger.info(f"ISO deployment for {vm.os_type.value} - manual OS installation required")
            vm.status_message = "VM created from ISO. Boot VM to begin OS installation..."
            self.db.commit()

            # Start VM
            vm.status_message = "Starting VM and initializing OS..."
            self.db.commit()
            logger.info(f"Starting VM {vmid}")
            success = proxmox.start_vm(node.node_name, vmid)

            if not success:
                raise Exception("Failed to start VM")

            # Wait for VM to start
            vm.status_message = "Waiting for VM to boot up..."
            self.db.commit()
            time.sleep(5)

            # Update VM status with appropriate message
            # Check again which OSes support cloud-init for status message
            cloud_init_os_types = [OSType.UBUNTU, OSType.DEBIAN, OSType.CENTOS, OSType.ROCKY, OSType.ALMA]
            vm.status = VMStatus.RUNNING
            if vm.os_type in cloud_init_os_types:
                vm.status_message = "VM deployed successfully! Cloud-init is configuring the OS..."
            else:
                vm.status_message = f"VM created successfully! Access via console for initial {vm.os_type.value} setup."
            vm.deployed_at = utcnow()
            self.db.commit()

            logger.info(f"Successfully deployed VM {vmid} ({vm.os_type.value})")
            return True

        except Exception as e:
            logger.error(f"Failed to deploy VM: {e}")
            if vm:
                vm.status = VMStatus.ERROR
                vm.error_message = _public_reason(e)
                self.db.commit()
            return False

    def deploy_windows_vm(self, vm_id: int) -> bool:
        """Deploy, then give back the VMID reservation (the VM exists by then, or the deploy failed)."""
        try:
            return self._deploy_windows_vm(vm_id)
        finally:
            for vmid in self._reserved_vmids:
                release_vmid(vmid)
            self._reserved_vmids = []

    def _deploy_windows_vm(
        self,
        vm_id: int,
    ) -> bool:
        """
        Deploy a Windows VM

        Args:
            vm_id: Database ID of the VM to deploy

        Returns:
            True if deployment successful, False otherwise
        """
        try:
            # Get VM record
            vm = self.db.query(VirtualMachine).filter(VirtualMachine.id == vm_id).first()
            if not vm:
                logger.error('VM %s not found', log_safe(vm_id))
                return False

            logger.info(f"Starting Windows VM deployment for VM ID {vm_id}, Name: {vm.name}, OS: {vm.os_type.value}")

            # Update status
            vm.status = VMStatus.CREATING
            vm.status_message = "Initializing Windows VM deployment..."
            self.db.commit()

            # Get Proxmox host
            vm.status_message = "Connecting to Proxmox datacenter..."
            self.db.commit()
            host = (
                self.db.query(ProxmoxHost)
                .filter(ProxmoxHost.id == vm.proxmox_host_id)
                .first()
            )
            if not host:
                raise Exception("Proxmox host not found")

            # Get node
            vm.status_message = "Locating target node..."
            self.db.commit()
            node = self.db.query(ProxmoxNode).filter(ProxmoxNode.id == vm.node_id).first()
            if not node:
                raise Exception("Proxmox node not found")

            # Initialize Proxmox service
            vm.status_message = "Establishing connection to Proxmox API..."
            self.db.commit()
            proxmox = ProxmoxService(host)

            # Get next VMID
            vm.status_message = "Allocating VM ID..."
            self.db.commit()
            vmid = reserve_vmid(proxmox.proxmox)
            self._reserved_vmids.append(vmid)
            vm.vmid = vmid
            logger.info(f"Allocated VMID {vmid} for VM {vm.name}")

            # Get ISO
            vm.status_message = "Preparing Windows installation media..."
            self.db.commit()
            iso_path = None
            if vm.iso_id:
                iso = self.db.query(ISOImage).filter(ISOImage.id == vm.iso_id).first()
                if iso:
                    # Use user-selected ISO storage or default to 'local'
                    iso_storage = vm.iso_storage if vm.iso_storage else "local"
                    logger.info(f"Using ISO storage: {iso_storage} for Windows VM")

                    # Uploaded like the Linux path: before, a Windows ISO that existed only in
                    # Depl0y's library was referenced on Proxmox storage without being uploaded,
                    # and the create call failed.
                    iso_path = self._ensure_iso_on_proxmox(vm, iso, proxmox, node, iso_storage)

            # Create Windows VM (different settings than Linux)
            vm.status_message = f"Creating Windows VM {vmid} on node {node.node_name}..."
            self.db.commit()
            logger.info(f"Creating Windows VM {vmid} on node {node.node_name}")

            # Use selected storage or default to local-lvm
            storage = vm.storage if vm.storage else "local"
            network_bridge = vm.network_bridge if vm.network_bridge else "vmbr0"
            logger.info(f"Using storage: {storage}, network bridge: {network_bridge} for Windows VM {vmid}")

            # For Windows, we create the VM manually with appropriate settings
            vm_config = {
                "vmid": vmid,
                "name": vm.name,
                "cores": vm.cpu_cores,
                "memory": vm.memory,
                "scsihw": "virtio-scsi-pci",
                "scsi0": f"{storage}:{vm.disk_size}",
                "net0": f"virtio,bridge={network_bridge}",
                "ostype": "win10",  # Windows OS type
                "agent": 1,  # Enable QEMU guest agent
                "cpu": "host",
                "bios": "ovmf",  # UEFI for modern Windows
            }

            if iso_path:
                vm_config["ide2"] = f"{iso_path},media=cdrom"

            # Ensure VirtIO drivers ISO is available and add it
            vm.status_message = "Preparing VirtIO drivers..."
            self.db.commit()
            iso_storage = vm.iso_storage if vm.iso_storage else "local"
            virtio_iso_path = self._ensure_virtio_iso(proxmox, node.node_name, iso_storage)

            if virtio_iso_path:
                logger.info(f"Adding VirtIO ISO: {virtio_iso_path}")
                vm_config["ide0"] = f"{virtio_iso_path},media=cdrom"
            else:
                logger.warning("VirtIO ISO not available, Windows VM will be created without VirtIO drivers ISO")

            proxmox.proxmox.nodes(node.node_name).qemu.post(**vm_config)

            # Update VM status
            vm.status = VMStatus.STOPPED  # Windows needs manual installation
            vm.status_message = "Windows VM created. Ready for manual OS installation."
            vm.deployed_at = utcnow()
            self.db.commit()

            logger.info(
                f"Successfully created Windows VM {vmid}. Manual installation required."
            )
            return True

        except Exception as e:
            logger.error(f"Failed to deploy Windows VM: {e}")
            if vm:
                vm.status = VMStatus.ERROR
                vm.error_message = _public_reason(e)
                self.db.commit()
            return False

    def check_vm_status(self, vm_id: int) -> Optional[Dict[str, Any]]:
        """Check VM status in Proxmox"""
        try:
            vm = self.db.query(VirtualMachine).filter(VirtualMachine.id == vm_id).first()
            if not vm or not vm.vmid:
                return None

            host = (
                self.db.query(ProxmoxHost)
                .filter(ProxmoxHost.id == vm.proxmox_host_id)
                .first()
            )
            if not host:
                return None

            node = self.db.query(ProxmoxNode).filter(ProxmoxNode.id == vm.node_id).first()
            if not node:
                return None

            proxmox = ProxmoxService(host)
            status = proxmox.get_vm_status(node.node_name, vm.vmid)

            return status

        except Exception as e:
            logger.error(f"Failed to check VM status: {e}")
            return None

    def _deploy_from_cloud_image(self, vm, host, node, proxmox, vmid, cloud_image, extra_vm_config=None) -> bool:
        """Deploy a VM from a cloud image using API-only approach (no SSH required)"""
        try:
            import time

            vm.status_message = f"Preparing cloud image: {cloud_image.name}..."
            self.db.commit()
            # Decide the provisioning format (cloud-init per family, or Ignition for
            # Flatcar) before touching Proxmox, so an unsupported image fails fast.
            os_family = resolve_os_family(cloud_image.os_type, cloud_image.name, cloud_image.filename)
            # EL10 images need an x86-64-v3 CPU; refuse a lower CPU type before cloning.
            required_level = check_cpu_baseline(cloud_image.os_type, cloud_image.name,
                                                cloud_image.filename, vm.cpu_type)
            logger.info(f"Deploying VM {vmid} from cloud image {cloud_image.name} "
                        f"(os_type={cloud_image.os_type}, family={os_family})")
            # The cicustom user-data snippet: create the user with password and keys,
            # install the guest agent and SSH server, enable password SSH logins.
            user_data = build_deploy_user_data(
                hostname=vm.hostname or vm.name,
                username=vm.username,
                password=decrypt_data(vm.password) if vm.password else None,
                ssh_keys=vm.ssh_key,
                extra=vm.cloud_init_config,
                os_family=os_family,
            )

            # Use selected storage or default to local-lvm
            storage = vm.storage if vm.storage else "local"
            network_bridge = vm.network_bridge if vm.network_bridge else "vmbr0"
            logger.info(f"Using storage: {storage}, network bridge: {network_bridge} for VM {vmid}")

            # Validate storage availability on target node
            vm.status_message = "Validating storage availability..."
            self.db.commit()
            try:
                node_storage = proxmox.proxmox.nodes(node.node_name).storage.get()
                storage_names = [s['storage'] for s in node_storage if s.get('enabled', True)]
                if storage not in storage_names:
                    available_storages = ', '.join(storage_names[:5])
                    raise Exception(
                        f"Storage '{storage}' is not available on node '{node.node_name}'. "
                        f"Available storage: {available_storages}"
                    )
                logger.info(f"Validated storage '{storage}' exists on node '{node.node_name}'")
            except Exception as e:
                if "not available on node" in str(e) or "Storage" in str(e):
                    raise
                logger.warning(f"Could not validate storage (continuing anyway): {e}")

            # Templates are created on first use, then cloned
            with _template_locks[(host.id, node.node_name, cloud_image.id)]:
                template_vmid = self._find_template(proxmox, node, cloud_image)
                if template_vmid is None:
                    vm.status_message = "Setting up cloud image (first time - takes ~5 min)..."
                    self.db.commit()
                    template_vmid = reserve_vmid(proxmox.proxmox)
                    self._reserved_vmids.append(template_vmid)
                    logger.info(f"Creating template {template_vmid} for cloud image {cloud_image.id} on {node.node_name}")
                    try:
                        self._create_cloud_template_automated(
                            host=host,
                            node=node,
                            template_vmid=template_vmid,
                            cloud_image=cloud_image,
                            storage=storage
                        )
                    except Exception as e:
                        logger.error(f"Failed to create template: {e}")
                        if "Permission denied" in str(e) or "Host key verification failed" in str(e):
                            raise RuntimeError(
                                "SSH access to Proxmox is not configured. An administrator can set it up once in "
                                "Settings → Cloud Image Setup (Enable Cloud Images Now); after that, cloud images "
                                "deploy automatically."
                            ) from e
                        raise

            # Clone template to create VM (pure API - instant!)
            vm.status_message = "Cloning cloud image template..."
            self.db.commit()

            source_node = node.node_name
            logger.info(f"Cloning template {template_vmid} from node {source_node} to create VM {vmid} on node {node.node_name}")

            # Waits while another task holds the lock
            clone_result = self._retry_while_locked(
                lambda: proxmox.proxmox.nodes(source_node).qemu(template_vmid).clone.post(
                    newid=vmid,
                    name=vm.name,
                    full=1,  # Full clone
                    target=node.node_name,  # Clone to target node
                    storage=storage
                )
            )
            logger.info(f"Clone initiated: {clone_result}")

            # Wait for clone to complete
            vm.status_message = "Cloning VM from template (copying disks)..."
            self.db.commit()
            time.sleep(5)
            # Timeout based on disk size: 1 minute per 50GB, minimum 5 minutes, max 30 minutes
            vm_disk_size = vm.disk_size if hasattr(vm, 'disk_size') and vm.disk_size else 100
            estimated_minutes = max(5, min(30, vm_disk_size // 50))
            max_wait = estimated_minutes * 60
            logger.info(f"Clone timeout set to {estimated_minutes} minutes ({max_wait} seconds) for {vm_disk_size}GB disk")
            waited = 0
            clone_completed = False
            last_status_update = 0

            while waited < max_wait:
                try:
                    # Get VM config
                    vm_config = proxmox.proxmox.nodes(node.node_name).qemu(vmid).config.get()

                    # Update status message every 30 seconds
                    if waited - last_status_update >= 30:
                        progress_pct = int((waited / max_wait) * 100)
                        vm.status_message = f"Cloning VM from template ({progress_pct}% - {waited}s / {max_wait}s)..."
                        self.db.commit()
                        last_status_update = waited

                    # Check if clone lock is still active
                    if 'lock' in vm_config and vm_config['lock'] == 'clone':
                        if waited % 30 == 0:  # Log every 30 seconds to avoid log spam
                            logger.info(f"VM {vmid} is still cloning (lock active), waited {waited}s / {max_wait}s...")
                        time.sleep(3)
                        waited += 3
                        continue

                    # Clone lock is gone, check for disk
                    if 'scsi0' in vm_config:
                        logger.info(f"✓ VM {vmid} clone completed successfully!")
                        logger.info(f"  Disk: scsi0={vm_config.get('scsi0')}")
                        logger.info(f"  Boot: {vm_config.get('boot', 'not set')}")
                        logger.info(f"  Total time: {waited} seconds")
                        clone_completed = True
                        break
                    else:
                        # Clone lock released but no disk yet - this may indicate a problem
                        logger.warning(f"VM {vmid} clone lock released but no scsi0 disk found (waited {waited}s)")
                        logger.debug(f"Current VM config: {vm_config}")

                        # Wait a bit more but log if this persists
                        if waited > 60:  # After 60 seconds without disk, something is wrong
                            logger.error(f"VM {vmid} cloning appears to have failed - no disk after {waited}s")
                            logger.error(f"Full VM config: {vm_config}")
                            # Check the template to see if it has a disk
                            try:
                                template_config = proxmox.proxmox.nodes(source_node).qemu(template_vmid).config.get()
                                logger.error(f"Template {template_vmid} config: {template_config}")
                                if 'scsi0' not in template_config:
                                    logger.error(f"⚠ Template {template_vmid} has no scsi0 disk! This is the root cause.")
                                    raise Exception(f"Template {template_vmid} is missing scsi0 disk. Template needs to be recreated.")
                            except Exception as template_err:
                                logger.error(f"Could not check template config: {template_err}")

                            raise Exception(f"Clone failed: VM {vmid} has no disk after cloning. Template may be corrupted.")

                        time.sleep(3)
                        waited += 3

                except Exception as e:
                    error_msg = str(e)
                    if "Template" in error_msg or "missing" in error_msg:
                        # Re-raise template errors immediately
                        raise
                    logger.debug(f"Error checking clone status: {e}")
                    time.sleep(3)
                    waited += 3

            if not clone_completed:
                logger.error(f"❌ Clone timeout: VM {vmid} did not complete within {max_wait} seconds")
                try:
                    vm_config = proxmox.proxmox.nodes(node.node_name).qemu(vmid).config.get()
                    logger.error(f"Final VM config: {vm_config}")

                    # Check if template has a disk
                    template_config = proxmox.proxmox.nodes(source_node).qemu(template_vmid).config.get()
                    logger.error(f"Template {template_vmid} config: {template_config}")
                    if 'scsi0' not in template_config:
                        raise Exception(f"Clone failed: Template {template_vmid} has no scsi0 disk. Delete template and redeploy.")
                except Exception as check_err:
                    logger.error(f"Error during final diagnostic check: {check_err}")

                raise Exception(f"VM {vmid} clone timeout. Clone did not complete within {max_wait} seconds.")

            # Customize VM resources
            vm.status_message = "Customizing VM resources..."
            self.db.commit()

            # Build config update with all options
            config_update = {
                'cores': vm.cpu_cores,
                'sockets': vm.cpu_sockets,
                'memory': vm.memory
            }

            # CPU options
            if vm.cpu_type and vm.cpu_type != "host":
                config_update['cpu'] = vm.cpu_type
            elif required_level:
                # "host" normally means "leave the template's CPU model", which is
                # Proxmox's default (below x86-64-v3); set it explicitly here.
                config_update['cpu'] = 'host'
            if vm.cpu_flags:
                cpu_val = config_update.get('cpu', 'host')
                config_update['cpu'] = f"{cpu_val},{vm.cpu_flags}"
            if vm.cpu_limit:
                config_update['cpulimit'] = vm.cpu_limit
            if vm.cpu_units:
                config_update['cpuunits'] = vm.cpu_units
            if vm.numa_enabled:
                config_update['numa'] = 1

            # Memory options
            if vm.balloon is not None:
                config_update['balloon'] = vm.balloon
            if vm.shares:
                config_update['shares'] = vm.shares

            # Hardware options
            if vm.bios_type == "ovmf":
                config_update['bios'] = 'ovmf'
            if vm.machine_type and vm.machine_type != "pc":
                config_update['machine'] = vm.machine_type
            # Always apply VGA type to override Proxmox defaults (which may be spice)
            if vm.vga_type:
                config_update['vga'] = vm.vga_type
            if vm.scsihw and vm.scsihw != "virtio-scsi-pci":
                config_update['scsihw'] = vm.scsihw

            # Device options
            if not vm.tablet:
                config_update['tablet'] = 0
            if vm.hotplug:
                config_update['hotplug'] = vm.hotplug
            if vm.protection:
                config_update['protection'] = 1
            if not vm.kvm:
                config_update['kvm'] = 0
            if not vm.acpi:
                config_update['acpi'] = 0
            if not vm.agent_enabled:
                config_update['agent'] = 0

            # Startup options
            if vm.startup_order or vm.startup_up or vm.startup_down:
                startup_parts = []
                if vm.startup_order:
                    startup_parts.append(f"order={vm.startup_order}")
                if vm.startup_up:
                    startup_parts.append(f"up={vm.startup_up}")
                if vm.startup_down:
                    startup_parts.append(f"down={vm.startup_down}")
                config_update['startup'] = ','.join(startup_parts)

            # Description and tags
            if vm.description:
                config_update['description'] = vm.description
            if vm.tags:
                config_update['tags'] = vm.tags

            # ALWAYS set boot order using Proxmox 8.x format (order=device1;device2;...)
            # Convert legacy format to new format
            boot_order_map = {
                'cdn': 'scsi0;ide2;net0',  # CD, Disk, Network -> Disk, CD, Network (disk should be first!)
                'dnc': 'scsi0;net0;ide2',  # Disk, Network, CD
                'ncd': 'net0;scsi0;ide2',  # Network, CD, Disk (for PXE boot)
                'ndc': 'net0;scsi0;ide2',  # Network, Disk, CD
                'c': 'scsi0',              # Disk only
                'd': 'scsi0',              # Disk only (legacy)
                'n': 'net0',               # Network only
            }

            if vm.boot_order:
                # If already in new format (contains semicolon or equals), use as-is
                if ';' in vm.boot_order or '=' in vm.boot_order:
                    config_update['boot'] = vm.boot_order if '=' in vm.boot_order else f"order={vm.boot_order}"
                else:
                    # Convert legacy format to new format
                    boot_devices = boot_order_map.get(vm.boot_order.lower(), 'scsi0;ide2;net0')
                    config_update['boot'] = f"order={boot_devices}"
                    logger.info(f"Converted boot order '{vm.boot_order}' to 'order={boot_devices}'")
            else:
                # Default: disk first for cloud images
                config_update['boot'] = 'order=scsi0;net0'
                logger.info("Using default boot order: order=scsi0;net0")

            # Set onboot (start at boot) if specified
            if hasattr(vm, 'onboot') and vm.onboot is not None:
                config_update['onboot'] = 1 if vm.onboot else 0
                logger.info(f"Setting onboot={config_update['onboot']}")

            # Caller-supplied hardware (e.g. hostpci0 GPU passthrough) goes in now,
            # while the VM is still stopped, so it is present on first boot.
            if extra_vm_config:
                config_update.update(extra_vm_config)
                logger.info(f"Applying extra VM config before first start: {sorted(extra_vm_config)}")

            # Waits while another task holds the lock
            self._retry_while_locked(
                lambda: proxmox.proxmox.nodes(node.node_name).qemu(vmid).config.put(**config_update)
            )

            # Resize disk if needed
            if vm.disk_size > 10:
                logger.info(f"Resizing disk to {vm.disk_size}GB")
                try:
                    self._retry_while_locked(
                        lambda: proxmox.proxmox.nodes(node.node_name).qemu(vmid).resize.put(
                            disk='scsi0',
                            size=f'+{vm.disk_size - 10}G'
                        )
                    )
                    time.sleep(2)
                except Exception as e:
                    logger.warning(f"Disk resize: {e}")

            logger.info(f"VM {vmid} cloned and customized successfully")

            # Step 2: Configure cloud-init
            vm.status_message = "Configuring cloud-init..."
            self.db.commit()

            use_dhcp = not bool(vm.ip_address)

            # Prepare IP configuration for cloud-init
            ip_config = None
            if not use_dhcp:
                # Format: ip=192.168.1.100/24,gw=192.168.1.1
                ip_config = f"ip={vm.ip_address}/{vm.netmask},gw={vm.gateway}"

            # Prepare nameserver
            nameserver = None
            if vm.dns_servers:
                nameserver = vm.dns_servers.replace(",", " ")

            # Apply cloud-init config to VM
            # Decrypt password before passing to Proxmox
            plain_password = decrypt_data(vm.password) if vm.password else None
            proxmox.configure_cloud_init(
                node_name=node.node_name,
                vmid=vmid,
                user=vm.username,
                password=plain_password,
                ssh_keys=vm.ssh_key if vm.ssh_key else None,
                ip_config=ip_config,
                nameserver=nameserver,
                searchdomain=(vm.cloud_init_config or {}).get("searchdomain") or None,
            )

            # Create custom cloud-init user-data snippet to install packages and enable SSH password auth
            logger.info(f"Creating cloud-init user-data snippet for VM {vmid}")
            try:
                # user_data (user, packages, SSH configuration) was built before cloning. It holds
                # the VM's password, so it goes over stdin and the file is readable by root only.
                snippet_name = f"cloud-init-{check_vmid(vmid)}{deploy_snippet_extension(os_family)}"
                execution.run_on_cluster_node(
                    ssh_address(host), node.node_name,
                    shell("umask 077 && mkdir -p -m 755 /var/lib/vz/snippets && cat > {path} && chmod 600 {path}",
                          path=f"/var/lib/vz/snippets/{snippet_name}"),
                    stdin=user_data, timeout=60, check=True)

                # Note: Snippets must be on directory-based storage (local), not LVM
                proxmox.proxmox.nodes(node.node_name).qemu(vmid).config.put(
                    cicustom=f"user=local:snippets/{snippet_name}"
                )
                logger.info(f"Applied custom cloud-init user-data for VM {vmid}")
            except Exception as e:
                logger.warning(f"Could not create custom cloud-init snippet: {e}")

            # IMPORTANT: Regenerate cloud-init drive after configuration so the
            # new user/password/ssh-key/network-config actually land on the VM.
            #
            # The cloned template already has an ide2 cloud-init drive at
            # /var/lib/vz/images/<vmid>/vm-<vmid>-cloudinit.qcow2, so a bare
            # `set ide2={storage}:cloudinit` returns
            # "500 Internal Server Error: disk image ... already exists".
            # Fix: detach first (which deletes the qcow2), then re-attach
            # (which recreates it with the newly-applied cicustom snippet).
            # As a fallback we call the proper cloudinit/update API.
            logger.info(f"Regenerating cloud-init drive for VM {vmid}")
            try:
                # 1) Detach the existing cloud-init drive
                self._retry_while_locked(
                    lambda: proxmox.proxmox.nodes(node.node_name).qemu(vmid).unlink.put(
                        idlist="ide2", force=1
                    )
                )
                time.sleep(0.5)
                # 2) Re-attach — this generates a fresh cloud-init drive that
                # picks up the cicustom snippet we just uploaded.
                self._retry_while_locked(
                    lambda: proxmox.proxmox.nodes(node.node_name).qemu(vmid).config.put(
                        ide2=f"{storage}:cloudinit"
                    )
                )
                time.sleep(1)
                logger.info(f"Cloud-init drive regenerated for VM {vmid}")
            except Exception as e:
                logger.warning(f"Cloud-init drive detach/reattach failed for VM {vmid}: {e} — falling back to cloudinit/update API")
                # Fallback: the official "regenerate" endpoint. It only updates
                # the on-disk drive in place (works when the drive exists but
                # not when it doesn't); detach/reattach above covers both.
                try:
                    proxmox.proxmox.nodes(node.node_name).qemu(vmid).cloudinit.put()
                    logger.info(f"Cloud-init regenerated via cloudinit API for VM {vmid}")
                except Exception as e2:
                    logger.error(
                        f"Cloud-init regeneration completely failed for VM {vmid}: {e2} — "
                        f"VM will boot with the template's stale cloud-init (wrong user/password)"
                    )

            # Step 3: Start the VM
            vm.status_message = "Starting VM..."
            self.db.commit()
            logger.info(f"Starting VM {vmid}")

            start_success = proxmox.start_vm(node.node_name, vmid)
            if not start_success:
                logger.warning(f"Failed to start VM {vmid}, but VM was created successfully")

            # Update VM status
            vm.status = VMStatus.RUNNING
            vm.status_message = f"VM {vmid} deployed successfully from cloud image!"
            vm.deployed_at = utcnow()
            self.db.commit()

            logger.info(f"Successfully deployed VM {vmid} from cloud image {cloud_image.name}")
            return True

        except Exception as e:
            logger.error(f"Failed to deploy VM from cloud image: {e}", exc_info=True)
            vm.status = VMStatus.ERROR
            vm.status_message = "Deployment failed"
            vm.error_message = _public_reason(e)
            self.db.commit()
            return False

    @staticmethod
    def _find_template(proxmox, node, cloud_image) -> Optional[int]:
        """The VMID of Depl0y's template for this image on this node, or None.

        Templates carry a marker with the image ID. Those made by 2.2.146 and earlier have none;
        they are recognised by their fixed VMID together with their name. Any other guest is
        left alone, whatever its VMID.
        """
        legacy_vmid = 9000 + (node.id - 1) * 100 + cloud_image.id
        marker = re.compile(re.escape(f"{TEMPLATE_MARKER} {cloud_image.id}") + r"(?!\d)")
        for guest in proxmox.proxmox.cluster.resources.get(type="vm"):
            if not guest.get("template") or guest.get("type") != "qemu" or guest.get("node") != node.node_name:
                continue
            if guest.get("name") != _template_name(cloud_image):
                continue
            vmid = int(guest["vmid"])
            config = proxmox.proxmox.nodes(node.node_name).qemu(vmid).config.get()
            if marker.search(config.get("description") or "") or vmid == legacy_vmid:
                return vmid
        return None

    def _create_cloud_template_automated(self, host, node, template_vmid, cloud_image, storage):
        """
        Automatically create a cloud image template on Proxmox via SSH
        This runs automatically when needed - no manual steps required
        """
        address = ssh_address(host)
        target_node = check_node_name(node.node_name)
        storage = check_storage_id(str(storage))
        cloud_filename = check_file_name(cloud_image.filename)
        template_vmid = check_vmid(int(template_vmid))

        logger.info(f"Creating cloud image template {template_vmid} on node {target_node} automatically...")
        image_path = self._download_cloud_image(cloud_image, cloud_filename)

        node_ip = execution.cluster_node_ip(address, target_node)

        def on_target(command, *, timeout=60, **kw):
            """Run on the node that holds the VM; qm needs its local configuration."""
            if node_ip:
                command = execution.on_node(target_node, node_ip, command)
            return execution.run_ssh(address, command, timeout=timeout, **kw)

        # qm create refuses a VMID that is in use, so an existing guest is never touched
        on_target(shell("qm create {vmid} --name {name} --memory 2048 --cores 2 --net0 virtio,bridge=vmbr0 "
                        "--vga qxl --ostype l26 --scsihw virtio-scsi-pci --agent enabled=1 --description {marker}",
                        vmid=template_vmid, name=_template_name(cloud_image),
                        marker=f"{TEMPLATE_MARKER} {cloud_image.id}"), timeout=120, check=True)
        try:
            self._fill_template(on_target, template_vmid, image_path, cloud_filename, storage, target_node)
        except Exception:
            # Created by this call a moment ago, so it is ours to remove
            try:
                on_target(shell("qm destroy {vmid} --purge 1", vmid=template_vmid), timeout=300, check=True)
            except Exception as e:
                logger.warning(f"Could not remove the unfinished template {template_vmid}: {e}")
            raise
        logger.info(f"Template {template_vmid} created successfully on node {target_node}!")

    @staticmethod
    def _fill_template(on_target, template_vmid, image_path, cloud_filename, storage, target_node):
        """Import the image into the new VM, attach it and convert the VM to a template."""

        # A private directory on the node: a fixed name in /tmp could be prepared by someone else
        workdir = on_target(shell("mktemp -d /var/tmp/depl0y-template.XXXXXXXXXX"), check=True).stdout.strip()
        if not re.fullmatch(r"/var/tmp/depl0y-template\.[A-Za-z0-9]{10}", workdir):
            raise RuntimeError("the node returned an unexpected work directory")
        try:
            remote_image = f"{workdir}/{cloud_filename}"
            logger.info(f"Uploading cloud image to {target_node}...")
            with open(image_path, "rb") as image:
                on_target(shell("cat > {path}", path=remote_image), stdin_file=image, timeout=3600, check=True)
            logger.info(f"Importing disk to storage {storage}...")
            on_target(shell("qm importdisk {vmid} {path} {storage} --format qcow2",
                            vmid=template_vmid, path=remote_image, storage=storage), timeout=1800, check=True)
        finally:
            try:
                on_target(shell("rm -rf -- {path}", path=workdir))
            except Exception as e:
                logger.warning(f"Could not remove {workdir} on {target_node}: {e}")

        # qm lists the imported disk as "unused0: <storage>:<volume>"
        config = on_target(shell("qm config {vmid}", vmid=template_vmid), check=True)
        disk = re.search(r"^unused0: (\S+)$", config.stdout, re.MULTILINE)
        if not disk:
            raise RuntimeError(f"the imported disk is missing from VM {template_vmid}")
        on_target(shell("qm set {vmid} --scsi0 {disk} --boot order=scsi0 --ide2 {cloudinit}", vmid=template_vmid,
                        disk=disk.group(1), cloudinit=f"{storage}:cloudinit"), timeout=120, check=True)
        config = on_target(shell("qm config {vmid}", vmid=template_vmid), check=True)
        if not re.search(r"^scsi0: ", config.stdout, re.MULTILINE):
            raise RuntimeError(f"the disk was not attached to VM {template_vmid}")
        on_target(shell("qm template {vmid}", vmid=template_vmid), timeout=300, check=True)

    def _download_cloud_image(self, cloud_image, cloud_filename: str) -> str:
        """The image's local path, downloading it first if needed."""
        path = cloud_image.storage_path or f"/var/lib/depl0y/cloud-images/{cloud_filename}"
        if cloud_image.is_downloaded:
            return path
        if not cloud_image.download_url.startswith(("https://", "http://")):
            raise ValueError("cloud image download URL must be http or https")
        logger.info(f"Downloading {cloud_image.name}")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        partial = path + ".partial"
        try:
            execution.run_local(["wget", "-q", "-O", partial, "--", cloud_image.download_url], timeout=300, check=True)
            os.replace(partial, path)
        finally:
            if os.path.exists(partial):
                os.unlink(partial)
        cloud_image.is_downloaded = True
        cloud_image.download_status = 'completed'
        cloud_image.download_progress = 100
        self.db.commit()
        return path

    @staticmethod
    def _remove_snippets(host, node_name: str, vmid: int) -> None:
        """The deleted VM's cloud-init files hold its password. Best effort."""
        paths = [f"/var/lib/vz/snippets/cloud-init-{check_vmid(int(vmid))}{ext}" for ext in (".yml", ".ign")]
        try:
            execution.run_on_cluster_node(ssh_address(host), node_name, shell("rm -f -- {yml} {ign}", yml=paths[0], ign=paths[1]),
                                          timeout=30, check=True)
        except Exception as e:
            logger.warning(f"Could not remove the cloud-init files of VM {vmid}: {e}")

    def delete_vm(self, vm_id: int) -> bool:
        """Delete a VM"""
        try:
            vm = self.db.query(VirtualMachine).filter(VirtualMachine.id == vm_id).first()
            if not vm:
                logger.error('VM %s not found', log_safe(vm_id))
                return False

            if vm.vmid:
                host = (
                    self.db.query(ProxmoxHost)
                    .filter(ProxmoxHost.id == vm.proxmox_host_id)
                    .first()
                )
                node = self.db.query(ProxmoxNode).filter(ProxmoxNode.id == vm.node_id).first()

                if host and node:
                    from app.services.ha_failover import wait_task
                    pve = ProxmoxService(host).proxmox
                    # Find the guest wherever it runs now (it may have been migrated).
                    res = next((r for r in pve.cluster.resources.get(type="vm")
                                if r.get("type") == "qemu" and int(r.get("vmid", 0)) == int(vm.vmid)), None)
                    if res is None:
                        logger.info(f"VM {vm.vmid} no longer exists in Proxmox; removing the record only")
                    elif (res.get("name") or "") != vm.name:
                        # The VMID was reused by another guest: never destroy that one.
                        logger.warning(f"VMID {vm.vmid} now belongs to '{res.get('name')}', not '{vm.name}'; "
                                       "leaving it alone and removing the record only")
                    else:
                        api = pve.nodes(res["node"]).qemu(vm.vmid)
                        if res.get("status") != "stopped":
                            logger.info(f"Powering off VM {vm.vmid} on {res['node']}")
                            wait_task(pve, res["node"], api.status.stop.post(), timeout=180)
                        logger.info(f"Destroying VM {vm.vmid} on {res['node']}")
                        wait_task(pve, res["node"], api.delete(purge=1, **{"destroy-unreferenced-disks": 1}),
                                  timeout=900)
                        self._remove_snippets(host, res["node"], vm.vmid)

            # Delete from database (only reached once the guest is really gone)
            self.db.delete(vm)
            self.db.commit()

            logger.info('Successfully deleted VM %s', log_safe(vm_id))
            return True

        except Exception as e:
            logger.error(f"Failed to delete VM: {e}")
            return False

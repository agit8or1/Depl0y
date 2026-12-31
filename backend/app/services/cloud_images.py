"""Cloud Image Download Service"""
import logging
import os
import threading
from typing import Set

from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.errors import PublicError
from app.core.identifiers import check_file_name
from app.core.logsafe import log_safe
from app.models import CloudImage
from app.core.config import settings
from app.services.downloads import fetch

logger = logging.getLogger(__name__)

# Directory to store downloaded cloud images
# Created when a download needs it, not at import: importing this module must not touch the disk.
CLOUD_IMAGES_DIR = os.path.join(settings.UPLOAD_DIR, "cloud-images")


MAX_IMAGE_SIZE = 50 << 30
_downloading: Set[int] = set()
_guard = threading.Lock()


def download_cloud_image(image: CloudImage, db: Session) -> str:
    """The image's local path; downloads it first if needed (blocking). Raises if that fails."""
    if image.is_downloaded and image.storage_path and os.path.exists(image.storage_path):
        return image.storage_path
    with _guard:
        if image.id in _downloading:
            raise PublicError("This cloud image is already being downloaded", 409)
        _downloading.add(image.id)

    def progress(percent: int) -> None:
        if percent >= image.download_progress + 5:
            image.download_progress = percent
            db.commit()
    try:
        image.is_downloaded, image.download_status, image.download_progress = False, "downloading", 0
        db.commit()
        os.makedirs(CLOUD_IMAGES_DIR, exist_ok=True)
        path = os.path.join(CLOUD_IMAGES_DIR, check_file_name(image.filename))
        result = fetch(image.download_url, path, max_bytes=MAX_IMAGE_SIZE, sha256=image.checksum or None, progress=progress)
        image.storage_path, image.file_size = path, result.size
        image.is_downloaded, image.download_status, image.download_progress = True, "completed", 100
        db.commit()
        return path
    except Exception:
        db.rollback()
        image.download_status, image.download_progress = "error", 0
        db.commit()
        raise
    finally:
        with _guard:
            _downloading.discard(image.id)


def download_cloud_image_task(image_id: int) -> None:
    """Background task: download a cloud image and record the outcome."""
    with SessionLocal() as db:
        image = db.query(CloudImage).filter(CloudImage.id == image_id).first()
        if not image:
            logger.error(f"Cloud image {image_id} not found")
            return
        try:
            download_cloud_image(image, db)
        except Exception as e:
            logger.error("Failed to download cloud image %s: %s", log_safe(image.name), log_safe(e))


def get_cloud_image_path(image_id: int, db: Session) -> str | None:
    """Get the local path of a downloaded cloud image"""
    try:
        image = db.query(CloudImage).filter(CloudImage.id == image_id).first()
        if not image:
            return None

        if not image.is_downloaded or not image.storage_path:
            return None

        if not os.path.exists(image.storage_path):
            logger.warning(f"Cloud image file not found at {image.storage_path}")
            image.is_downloaded = False
            db.commit()
            return None

        return image.storage_path
    except Exception as e:
        logger.error(f"Error getting cloud image path: {e}")
        return None


def create_template_on_node(image_id: int, node_id: int, template_vmid: int, db: Session):
    """Create a cloud image template on a Proxmox node"""
    try:
        from app.models import CloudImage, ProxmoxNode, ProxmoxHost
        from app.services.proxmox import ProxmoxService
        import time

        image = db.query(CloudImage).filter(CloudImage.id == image_id).first()
        if not image:
            logger.error(f"Cloud image {image_id} not found")
            return

        node = db.query(ProxmoxNode).filter(ProxmoxNode.id == node_id).first()
        if not node:
            logger.error(f"Node {node_id} not found")
            return

        host = db.query(ProxmoxHost).filter(ProxmoxHost.id == node.host_id).first()
        if not host:
            logger.error(f"Proxmox host not found for node {node_id}")
            return

        proxmox = ProxmoxService(host)

        logger.info(f"Creating template {template_vmid} for {image.name} on node {node.node_name}")

        # Check if template already exists
        try:
            proxmox.proxmox.nodes(node.node_name).qemu(template_vmid).status.current.get()
            logger.info(f"Template {template_vmid} already exists on {node.node_name}")
            return
        except:
            pass  # Template doesn't exist, create it

        # Step 1: Download cloud image if not already downloaded
        download_cloud_image(image, db)

        # Step 2: Upload cloud image to Proxmox
        logger.info(f"Uploading cloud image to {node.node_name}")

        # Use Proxmox API to upload to ISO storage
        image_filename = image.filename
        with open(image.storage_path, 'rb') as f:
            # Upload via Proxmox API
            proxmox.proxmox.nodes(node.node_name).storage('local').upload.post(
                content='iso',
                filename=f
            )

        logger.info(f"Cloud image uploaded to {node.node_name}:local/iso/{image_filename}")

        # Step 3: Create VM shell
        logger.info(f"Creating VM shell {template_vmid}")
        proxmox.proxmox.nodes(node.node_name).qemu.create(
            vmid=template_vmid,
            name=f"cloud-{image.os_type}-{image.version or 'latest'}",
            memory=2048,
            cores=2,
            sockets=1,
            net0='virtio,bridge=vmbr0',
            scsihw='virtio-scsi-pci',
            ostype='l26' if image.os_type != 'windows' else 'win10',
            agent=1
        )

        time.sleep(2)

        # Step 4: Import disk using qm importdisk (requires SSH/exec)
        # For now, we'll add a note that manual import is needed
        logger.warning(f"Template {template_vmid} created but requires manual disk import")
        logger.warning(f"Run on Proxmox node: qm importdisk {template_vmid} /var/lib/vz/template/iso/{image_filename} local-lvm")

        # Step 5: Configure disk and cloud-init
        proxmox.proxmox.nodes(node.node_name).qemu(template_vmid).config.put(
            scsi0='local-lvm:0,import-from=/var/lib/vz/template/iso/' + image_filename,
            ide2='local-lvm:cloudinit',
            boot='order=scsi0',
            serial0='socket',
            vga='serial0'
        )

        # Step 6: Convert to template
        proxmox.proxmox.nodes(node.node_name).qemu(template_vmid).template.post()

        logger.info(f"Successfully created template {template_vmid} on {node.node_name}")

    except Exception as e:
        logger.error(f"Failed to create template: {e}", exc_info=True)

"""Cloud Images API endpoints"""
from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks
from sqlalchemy.orm import Session
from typing import List
from pydantic import BaseModel, field_validator, ConfigDict
from app.core.database import get_db
from app.core.identifiers import check_file_name
from app.core.logsafe import log_safe
from app.core.errors import api_error, error_message, error_brief
from app.models import CloudImage
from app.api.auth import ensure_host_access, get_current_user, require_admin, require_operator, scope_to_hosts
import logging
from app.services.execution import run_ssh, shell
from app.services.host_ssh import ssh_address
from app.services.ssh_trust import HostKeyError
import os
import re
import shlex
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

router = APIRouter()


def _validate_filename(v: str) -> str:
    return check_file_name(v)


def _validate_checksum(v: str | None) -> str | None:
    if v and not re.fullmatch(r"[0-9a-fA-F]{64}", v):
        raise ValueError("checksum must be a SHA-256 value (64 hexadecimal characters)")
    return v.lower() if v else None


def _validate_download_url(v: str) -> str:
    p = urlparse(v)
    if p.scheme not in ("http", "https") or not p.netloc:
        raise ValueError("download_url must be a http(s) URL")
    return v


class CloudImageResponse(BaseModel):
    id: int
    name: str
    filename: str
    os_type: str
    version: str | None
    architecture: str
    file_size: int | None
    download_url: str
    is_downloaded: bool
    download_progress: int
    download_status: str
    is_available: bool

    model_config = ConfigDict(from_attributes=True)


@router.get("/", response_model=List[CloudImageResponse])
def list_cloud_images(
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user)
):
    """List all available cloud images"""
    try:
        images = db.query(CloudImage).filter(CloudImage.is_available == True).all()
        return images
    except Exception as e:
        logger.error(f"Failed to list cloud images: {e}")
        raise api_error(500, 'Could not list cloud images', e)


def _img(name, filename, os_type, version, url):
    return {"name": name, "filename": filename, "os_type": os_type, "version": version,
            "architecture": "amd64", "download_url": url}


# The built-in catalogue.  Must match the presets in frontend/src/views/Images.vue,
# CloudImages.vue and Templates.vue (same name/filename/os_type/url); every os_type must
# resolve to a deployable family in app.services.cloudinit
# (tests/test_cloud_image_os_families.py).  Only releases still supported upstream.
CLOUD_IMAGE_CATALOGUE = [
    _img("Ubuntu 26.04 LTS (Resolute)", "resolute-server-cloudimg-amd64.img", "ubuntu", "26.04",
         "https://cloud-images.ubuntu.com/resolute/current/resolute-server-cloudimg-amd64.img"),
    _img("Ubuntu 24.04 LTS (Noble)", "noble-server-cloudimg-amd64.img", "ubuntu", "24.04",
         "https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img"),
    _img("Ubuntu 22.04 LTS (Jammy)", "jammy-server-cloudimg-amd64.img", "ubuntu", "22.04",
         "https://cloud-images.ubuntu.com/jammy/current/jammy-server-cloudimg-amd64.img"),
    _img("Debian 13 (Trixie)", "debian-13-generic-amd64.qcow2", "debian", "13",
         "https://cloud.debian.org/images/cloud/trixie/latest/debian-13-generic-amd64.qcow2"),
    _img("Debian 12 (Bookworm)", "debian-12-generic-amd64.qcow2", "debian", "12",
         "https://cloud.debian.org/images/cloud/bookworm/latest/debian-12-generic-amd64.qcow2"),
    # Rocky Linux 10 and CentOS Stream 10 need an x86-64-v3 CPU type (see
    # app.services.cloudinit.required_x86_level); deploys check it.
    _img("Rocky Linux 10", "Rocky-10-GenericCloud-Base.latest.x86_64.qcow2", "rocky", "10",
         "https://download.rockylinux.org/pub/rocky/10/images/x86_64/Rocky-10-GenericCloud-Base.latest.x86_64.qcow2"),
    _img("Rocky Linux 9", "Rocky-9-GenericCloud-Base.latest.x86_64.qcow2", "rocky", "9",
         "https://download.rockylinux.org/pub/rocky/9/images/x86_64/Rocky-9-GenericCloud-Base.latest.x86_64.qcow2"),
    _img("Rocky Linux 8", "Rocky-8-GenericCloud-Base.latest.x86_64.qcow2", "rocky", "8",
         "https://download.rockylinux.org/pub/rocky/8/images/x86_64/Rocky-8-GenericCloud-Base.latest.x86_64.qcow2"),
    # AlmaLinux's x86_64_v2 build of 10, so it also runs on CPU types below x86-64-v3.
    _img("AlmaLinux 10 (x86-64-v2)", "AlmaLinux-10-GenericCloud-latest.x86_64_v2.qcow2", "alma", "10",
         "https://repo.almalinux.org/almalinux/10/cloud/x86_64_v2/images/AlmaLinux-10-GenericCloud-latest.x86_64_v2.qcow2"),
    _img("AlmaLinux 9", "AlmaLinux-9-GenericCloud-latest.x86_64.qcow2", "alma", "9",
         "https://repo.almalinux.org/almalinux/9/cloud/x86_64/images/AlmaLinux-9-GenericCloud-latest.x86_64.qcow2"),
    _img("AlmaLinux 8", "AlmaLinux-8-GenericCloud-latest.x86_64.qcow2", "alma", "8",
         "https://repo.almalinux.org/almalinux/8/cloud/x86_64/images/AlmaLinux-8-GenericCloud-latest.x86_64.qcow2"),
    _img("Fedora Cloud 45", "Fedora-Cloud-Base-45.qcow2", "fedora", "45",
         "https://download.fedoraproject.org/pub/fedora/linux/releases/45/Cloud/x86_64/images/Fedora-Cloud-Base-Generic-45-1.4.x86_64.qcow2"),
    _img("Fedora Cloud 44", "Fedora-Cloud-Base-44.qcow2", "fedora", "44",
         "https://download.fedoraproject.org/pub/fedora/linux/releases/44/Cloud/x86_64/images/Fedora-Cloud-Base-Generic-44-1.7.x86_64.qcow2"),
    _img("CentOS Stream 10", "CentOS-Stream-GenericCloud-10.qcow2", "centos", "10",
         "https://cloud.centos.org/centos/10-stream/x86_64/images/CentOS-Stream-GenericCloud-10-latest.x86_64.qcow2"),
    _img("CentOS Stream 9", "CentOS-Stream-GenericCloud-9.qcow2", "centos", "9",
         "https://cloud.centos.org/centos/9-stream/x86_64/images/CentOS-Stream-GenericCloud-9-latest.x86_64.qcow2"),
    _img("openSUSE Leap 16.0", "openSUSE-Leap-16.0-Minimal-VM.qcow2", "opensuse", "16.0",
         "https://download.opensuse.org/distribution/leap/16.0/appliances/Leap-16.0-Minimal-VM.x86_64-Cloud.qcow2"),
    _img("Arch Linux", "Arch-Linux-x86_64-cloudimg.qcow2", "arch", "latest",
         "https://geo.mirror.pkgbuild.com/images/latest/Arch-Linux-x86_64-cloudimg.qcow2"),
    _img("Alpine Linux 3.25", "alpine-3.25.0-x86_64-cloudinit-r0.qcow2", "alpine", "3.25",
         "https://dl-cdn.alpinelinux.org/alpine/v3.25/releases/cloud/alpine-3.25.0-x86_64-cloudinit-r0.qcow2"),
    # Flatcar: the Proxmox VE build, which reads Ignition from the cloud-init drive.
    _img("Flatcar Container Linux", "flatcar_production_proxmoxve_image.img", "flatcar", "stable",
         "https://stable.release.flatcar-linux.net/amd64-usr/current/flatcar_production_proxmoxve_image.img"),
]

# Catalogue entries of earlier releases that are now end of life upstream.  The sync
# removes them only while they are not downloaded and no VM references them.
RETIRED_CLOUD_IMAGES = {
    "focal-server-cloudimg-amd64.img",        # Ubuntu 20.04: standard support ended 2025-05-31
    "debian-11-generic-amd64.qcow2",          # Debian 11: LTS ended 2026-08-31
    "openSUSE-Leap-15.6-Minimal-VM.qcow2",    # openSUSE Leap 15.6: EOL 2026-04-30
    "alpine-virt-3.21.0-x86_64.qcow2",        # Alpine 3.21: EOL 2026-11-01
}

_CATALOGUE_FIELDS = ("name", "os_type", "version", "architecture", "download_url")

# Filenames earlier releases shipped as catalogue images that the current catalogue no
# longer uses (taken from the git history of the catalogue and the frontend presets).
# Such a row is a Depl0y image, not one a user added, but it may share its name with
# the current entry (e.g. two "Flatcar Container Linux"). The sync labels it so the
# two cannot be confused; it never deletes it or changes its file or URL.
LEGACY_LABEL = "(legacy)"
LEGACY_CLOUD_IMAGES = {
    "CentOS-Stream-GenericCloud-9-latest.x86_64.qcow2",
    "Fedora-Cloud-Base-39.qcow2",
    "Fedora-Cloud-Base-40.qcow2",
    "Fedora-Cloud-Base-41.qcow2",
    "Fedora-Cloud-Base-Generic.x86_64-39.qcow2",
    "Fedora-Cloud-Base-Generic.x86_64-40.qcow2",
    "FreeBSD-14.1-RELEASE-amd64.qcow2",
    "OL8U10_x86_64-kvm-b245.qcow2",
    "OL8U10_x86_64-kvm-b253.qcow2",
    "OL9U5_x86_64-kvm-b264.qcow2",
    "OL9U5_x86_64-kvm-b272.qcow2",
    "Rocky-9-GenericCloud.latest.x86_64.qcow2",
    "alpine-3.19-cloudimg.qcow2",
    "gentoo-amd64-cloud-systemd.qcow2",
    "gentoo-openstack-amd64.qcow2",
    "kali-linux-cloud.qcow2",
    "openSUSE-Leap-15.6-OpenStack.x86_64.qcow2",
}
# Legacy files that Depl0y also refuses to deploy say so in their label.
LEGACY_NOT_DEPLOYABLE = {
    # Reads Ignition over fw_cfg, not from the Proxmox cloud-init drive (see cloudinit.py).
    "flatcar_production_qemu_image.img":
        "(legacy QEMU build, not deployable — use the Proxmox VE image)",
}
EOL_LABEL = "(end of life)"

# Download URLs earlier releases shipped for catalogue filenames (2.2.127 catalogue).
# The sync only changes or removes a row whose URL is one Depl0y shipped: an admin can
# edit a catalogue row (PUT /cloud-images/{id}), e.g. to point it at a local mirror,
# and such an edit must survive restarts and upgrades.
_PREVIOUSLY_SHIPPED_URLS = (
    ("noble-server-cloudimg-amd64.img",
     "https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img"),
    ("jammy-server-cloudimg-amd64.img",
     "https://cloud-images.ubuntu.com/jammy/current/jammy-server-cloudimg-amd64.img"),
    ("focal-server-cloudimg-amd64.img",
     "https://cloud-images.ubuntu.com/focal/current/focal-server-cloudimg-amd64.img"),
    ("debian-12-generic-amd64.qcow2",
     "https://cloud.debian.org/images/cloud/bookworm/latest/debian-12-generic-amd64.qcow2"),
    ("debian-11-generic-amd64.qcow2",
     "https://cloud.debian.org/images/cloud/bullseye/latest/debian-11-generic-amd64.qcow2"),
    ("Rocky-9-GenericCloud-Base.latest.x86_64.qcow2",
     "https://download.rockylinux.org/pub/rocky/9/images/x86_64/Rocky-9-GenericCloud-Base.latest.x86_64.qcow2"),
    ("Rocky-8-GenericCloud-Base.latest.x86_64.qcow2",
     "https://download.rockylinux.org/pub/rocky/8/images/x86_64/Rocky-8-GenericCloud-Base.latest.x86_64.qcow2"),
    ("AlmaLinux-9-GenericCloud-latest.x86_64.qcow2",
     "https://repo.almalinux.org/almalinux/9/cloud/x86_64/images/AlmaLinux-9-GenericCloud-latest.x86_64.qcow2"),
    ("AlmaLinux-8-GenericCloud-latest.x86_64.qcow2",
     "https://repo.almalinux.org/almalinux/8/cloud/x86_64/images/AlmaLinux-8-GenericCloud-latest.x86_64.qcow2"),
    ("Fedora-Cloud-Base-45.qcow2",
     "https://download.fedoraproject.org/pub/fedora/linux/releases/45/Cloud/x86_64/images/Fedora-Cloud-Base-Generic-45-1.4.x86_64.qcow2"),
    ("CentOS-Stream-GenericCloud-9.qcow2",
     "https://cloud.centos.org/centos/9-stream/x86_64/images/CentOS-Stream-GenericCloud-9-latest.x86_64.qcow2"),
    ("openSUSE-Leap-15.6-Minimal-VM.qcow2",
     "https://download.opensuse.org/distribution/leap/15.6/appliances/openSUSE-Leap-15.6-Minimal-VM.x86_64-Cloud.qcow2"),
    ("Arch-Linux-x86_64-cloudimg.qcow2",
     "https://geo.mirror.pkgbuild.com/images/latest/Arch-Linux-x86_64-cloudimg.qcow2"),
    ("alpine-virt-3.21.0-x86_64.qcow2",
     "https://dl-cdn.alpinelinux.org/alpine/v3.21/releases/cloud/nocloud_alpine-3.21.0-x86_64-bios-cloudinit-r0.qcow2"),
    ("flatcar_production_proxmoxve_image.img",
     "https://stable.release.flatcar-linux.net/amd64-usr/current/flatcar_production_proxmoxve_image.img"),
)


def _shipped_urls(filename: str) -> set:
    urls = {u for f, u in _PREVIOUSLY_SHIPPED_URLS if f == filename}
    urls |= {i["download_url"] for i in CLOUD_IMAGE_CATALOGUE if i["filename"] == filename}
    return urls


def _user_modified(row) -> bool:
    """A catalogue row whose URL Depl0y never shipped was edited by an admin."""
    return bool(row.download_url) and row.download_url not in _shipped_urls(row.filename)


def _image_in_use(db: Session, image: CloudImage) -> bool:
    """Downloaded, downloading, or referenced by a VM: never changed by the sync."""
    from app.models import VirtualMachine
    if image.is_downloaded or (image.download_status or "pending") not in ("pending", "error"):
        return True
    return db.query(VirtualMachine).filter(VirtualMachine.cloud_image_id == image.id).count() > 0


def _label(row, label: str) -> bool:
    """Append `label` to the row's name once; True if the name changed."""
    marker = label.split(",")[0].rstrip(")")      # "(legacy", "(end of life"
    if marker in (row.name or ""):
        return False
    row.name = f"{row.name} {label}".strip()
    return True


def sync_cloud_image_catalogue(db: Session) -> dict:
    """Bring the cloud_images table in line with CLOUD_IMAGE_CATALOGUE.  Idempotent.

    - adds catalogue entries that are missing (matched by filename);
    - updates name/os_type/version/url of catalogue rows that are not in use;
    - deletes RETIRED_CLOUD_IMAGES rows that are not in use;
    - never touches rows that are in use, or rows the catalogue does not know
      (images users added themselves).
    """
    result = {"added": [], "updated": [], "removed": [], "kept_in_use": []}
    by_name = {i["filename"]: i for i in CLOUD_IMAGE_CATALOGUE}
    rows = {r.filename: r for r in db.query(CloudImage).filter(
        CloudImage.filename.in_(list(by_name) + list(RETIRED_CLOUD_IMAGES))).all()}
    for filename, entry in by_name.items():
        row = rows.get(filename)
        if row is None:
            db.add(CloudImage(**{k: entry[k] for k in _CATALOGUE_FIELDS}, filename=filename,
                              download_status="pending", is_downloaded=False, is_available=True))
            result["added"].append(entry["name"])
            continue
        changed = [k for k in _CATALOGUE_FIELDS if getattr(row, k) != entry[k]]
        if not changed:
            continue
        if _image_in_use(db, row):
            result["kept_in_use"].append(row.name)
            continue
        if _user_modified(row):
            result.setdefault("kept_user_modified", []).append(row.name)
            continue
        for k in changed:
            setattr(row, k, entry[k])
        result["updated"].append(entry["name"])
    for filename in RETIRED_CLOUD_IMAGES:
        row = rows.get(filename)
        if row is None:
            continue
        if _image_in_use(db, row):
            result["kept_in_use"].append(row.name)
            if _label(row, EOL_LABEL):
                result.setdefault("relabelled", []).append(row.name)
            continue
        if _user_modified(row):
            result.setdefault("kept_user_modified", []).append(row.name)
            continue
        db.delete(row)
        result["removed"].append(row.name)
    legacy = set(LEGACY_CLOUD_IMAGES) | set(LEGACY_NOT_DEPLOYABLE)
    for row in db.query(CloudImage).filter(CloudImage.filename.in_(list(legacy))).all():
        label = LEGACY_NOT_DEPLOYABLE.get(row.filename, LEGACY_LABEL)
        if _label(row, label):
            result.setdefault("relabelled", []).append(row.name)
    if result["added"] or result["updated"] or result["removed"] or result.get("relabelled"):
        db.commit()
        logger.info("Cloud image catalogue sync: added=%s updated=%s removed=%s relabelled=%s",
                    result["added"], result["updated"], result["removed"], result.get("relabelled", []))
    return result


def _validate_os_type(v: str) -> str:
    """Refuse OS types the cloud-image deploy cannot provision (e.g. FreeBSD)."""
    from app.services.cloudinit import UNSUPPORTED_OS_TYPES
    key = (v or "").strip().lower()
    if key in UNSUPPORTED_OS_TYPES:
        raise ValueError(UNSUPPORTED_OS_TYPES[key])
    return v


def populate_default_cloud_images(db: Session):
    """Add the built-in catalogue to the database (see sync_cloud_image_catalogue)."""
    try:
        result = sync_cloud_image_catalogue(db)
        return {"added": result["added"], "errors": []}
    except Exception as e:
        db.rollback()
        logger.error(f"populate_default_cloud_images failed: {e}", exc_info=True)
        return {"added": [], "errors": [error_message('Request failed: populate default cloud images', e)]}


@router.post("/fetch-latest")
def fetch_latest_cloud_images(
    db: Session = Depends(get_db),
    current_user=Depends(require_operator)
):
    """Fetch the latest cloud image information from upstream sources and update existing images"""
    try:
        import requests
        import re

        updated_images = []
        errors = []

        # Catalogue changes (new releases, retired ones, moved URLs) first.
        sync = sync_cloud_image_catalogue(db)
        for name in sync["added"]:
            updated_images.append({"name": name, "status": "added"})
        for name in sync["updated"]:
            updated_images.append({"name": name, "status": "updated"})
        for name in sync["removed"]:
            updated_images.append({"name": name, "status": "removed (end of life)"})

        # Get all existing cloud images
        images = db.query(CloudImage).filter(CloudImage.is_available == True).all()

        for image in images:
            try:
                updated = False
                old_version = image.version
                old_url = image.download_url

                # Ubuntu cloud images
                if image.os_type == 'ubuntu' and 'ubuntu' in image.download_url.lower():
                    # Extract version from existing URL or use stored version
                    version_match = re.search(r'(\d+\.\d+)', image.download_url)
                    if version_match:
                        version = version_match.group(1)

                        # Check for new URL format
                        base_url = f"https://cloud-images.ubuntu.com/releases/{version}/release/"
                        try:
                            response = requests.head(base_url + image.filename, timeout=10)
                            if response.status_code == 200:
                                new_url = base_url + image.filename
                                if new_url != image.download_url:
                                    image.download_url = new_url
                                    updated = True
                        except:
                            pass

                # Debian cloud images
                elif image.os_type == 'debian' and 'debian' in image.download_url.lower():
                    # Try to get latest release URL
                    try:
                        # Debian uses a "latest" symlink for current release
                        if 'latest' in image.download_url:
                            # URL is already using latest, just verify it's accessible
                            response = requests.head(image.download_url, timeout=10, allow_redirects=True)
                            if response.status_code == 200:
                                # Update version if we can determine it from redirect
                                if 'debian-' in response.url:
                                    version_match = re.search(r'debian-(\d+)', response.url)
                                    if version_match and version_match.group(1) != image.version:
                                        image.version = version_match.group(1)
                                        updated = True
                    except:
                        pass

                # Rocky Linux cloud images
                elif image.os_type == 'rocky' and 'rocky' in image.download_url.lower():
                    # Rocky Linux has versioned releases
                    version_match = re.search(r'rocky[/-](\d+)', image.download_url, re.IGNORECASE)
                    if version_match:
                        version = version_match.group(1)
                        # Check if URL is still valid
                        try:
                            response = requests.head(image.download_url, timeout=10)
                            if response.status_code != 200:
                                # Try to construct new URL
                                base_url = f"https://download.rockylinux.org/pub/rocky/{version}/images/x86_64/"
                                response = requests.head(base_url + image.filename, timeout=10)
                                if response.status_code == 200:
                                    image.download_url = base_url + image.filename
                                    updated = True
                        except:
                            pass

                if updated:
                    db.commit()
                    updated_images.append({
                        "name": image.name,
                        "old_version": old_version,
                        "new_version": image.version,
                        "old_url": old_url,
                        "new_url": image.download_url
                    })
                    logger.info('Updated cloud image: %s', log_safe(image.name))

            except Exception as e:
                error_msg = f"Failed to update {image.name}: {error_brief(e)}"
                logger.error(error_msg)
                errors.append(error_msg)
                continue

        return {
            "message": f"Checked {len(images)} cloud images",
            "updated_count": len(updated_images),
            "updated_images": updated_images,
            "errors": errors if errors else None
        }

    except Exception as e:
        logger.error(f"Failed to fetch latest cloud images: {e}")
        raise api_error(500, 'Could not fetch latest cloud images', e)

@router.post("/{image_id}/download")
def download_cloud_image(
    image_id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user=Depends(require_operator)
):
    """Trigger download of a cloud image"""
    try:
        image = db.query(CloudImage).filter(CloudImage.id == image_id).first()
        if not image:
            raise HTTPException(status_code=404, detail="Cloud image not found")

        if image.is_downloaded:
            return {"message": "Cloud image already downloaded", "image": image}

        # Import here to avoid circular dependency
        from app.services.cloud_images import download_cloud_image_task

        # Start download in background
        background_tasks.add_task(download_cloud_image_task, image_id)

        return {"message": "Download started", "image_id": image_id}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to start download: {e}")
        raise api_error(500, 'Could not download cloud image', e)


@router.get("/{image_id}/progress")
def get_download_progress(
    image_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user)
):
    """Get download progress for a cloud image"""
    try:
        image = db.query(CloudImage).filter(CloudImage.id == image_id).first()
        if not image:
            raise HTTPException(status_code=404, detail="Cloud image not found")

        return {
            "id": image.id,
            "name": image.name,
            "download_progress": image.download_progress,
            "download_status": image.download_status,
            "is_downloaded": image.is_downloaded
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to get download progress: {e}")
        raise api_error(500, 'Could not get download progress', e)


class CloudImageCreate(BaseModel):
    name: str
    filename: str
    os_type: str
    version: str | None = None
    architecture: str = "amd64"
    checksum: str | None = None
    download_url: str

    @field_validator("checksum")
    @classmethod
    def _v_checksum(cls, v):
        return _validate_checksum(v)

    @field_validator("filename")
    @classmethod
    def _v_filename(cls, v):
        return _validate_filename(v)

    @field_validator("download_url")
    @classmethod
    def _v_url(cls, v):
        return _validate_download_url(v)

    @field_validator("os_type")
    @classmethod
    def _v_os_type(cls, v):
        return _validate_os_type(v)


class CloudImageUpdate(BaseModel):
    name: str | None = None
    filename: str | None = None
    os_type: str | None = None
    version: str | None = None
    architecture: str | None = None
    checksum: str | None = None
    download_url: str | None = None
    is_available: bool | None = None

    @field_validator("checksum")
    @classmethod
    def _v_checksum(cls, v):
        return _validate_checksum(v)

    @field_validator("filename")
    @classmethod
    def _v_filename(cls, v):
        if v is None:
            return v
        return _validate_filename(v)

    @field_validator("os_type")
    @classmethod
    def _v_os_type(cls, v):
        if v is None:
            return v
        return _validate_os_type(v)

    @field_validator("download_url")
    @classmethod
    def _v_url(cls, v):
        if v is None:
            return v
        return _validate_download_url(v)


@router.post("/", response_model=CloudImageResponse)
def create_cloud_image(
    image_data: CloudImageCreate,
    db: Session = Depends(get_db),
    current_user=Depends(require_admin)
):
    """Create a new cloud image entry"""
    try:
        # Check if filename already exists
        existing = db.query(CloudImage).filter(CloudImage.filename == image_data.filename).first()
        if existing:
            raise HTTPException(status_code=400, detail="Cloud image with this filename already exists")

        new_image = CloudImage(
            name=image_data.name,
            filename=image_data.filename,
            os_type=image_data.os_type,
            version=image_data.version,
            architecture=image_data.architecture,
            checksum=image_data.checksum,
            download_url=image_data.download_url,
            download_status="pending",
            is_downloaded=False
        )

        db.add(new_image)
        db.commit()
        db.refresh(new_image)

        logger.info(f"Created new cloud image: {new_image.name}")
        return new_image
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to create cloud image: {e}")
        db.rollback()
        raise api_error(500, 'Could not create cloud image', e)


@router.put("/{image_id}", response_model=CloudImageResponse)
def update_cloud_image(
    image_id: int,
    image_data: CloudImageUpdate,
    db: Session = Depends(get_db),
    current_user=Depends(require_admin)
):
    """Update a cloud image entry"""
    try:
        image = db.query(CloudImage).filter(CloudImage.id == image_id).first()
        if not image:
            raise HTTPException(status_code=404, detail="Cloud image not found")

        # A different source or checksum: the file on disk is no longer this image
        if ((image_data.download_url or image.download_url) != image.download_url
                or (image_data.checksum or image.checksum) != image.checksum):
            image.is_downloaded, image.download_status, image.download_progress = False, "pending", 0

        # Update fields if provided
        if image_data.name is not None:
            image.name = image_data.name
        if image_data.filename is not None:
            image.filename = image_data.filename
        if image_data.os_type is not None:
            image.os_type = image_data.os_type
        if image_data.version is not None:
            image.version = image_data.version
        if image_data.architecture is not None:
            image.architecture = image_data.architecture
        if image_data.checksum is not None:
            image.checksum = image_data.checksum
        if image_data.download_url is not None:
            image.download_url = image_data.download_url
        if image_data.is_available is not None:
            image.is_available = image_data.is_available

        db.commit()
        db.refresh(image)

        logger.info('Updated cloud image: %s', log_safe(image.name))
        return image
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to update cloud image: {e}")
        db.rollback()
        raise api_error(500, 'Could not update cloud image', e)


@router.delete("/{image_id}")
def delete_cloud_image(
    image_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(require_admin)
):
    """Delete a cloud image"""
    try:
        image = db.query(CloudImage).filter(CloudImage.id == image_id).first()
        if not image:
            raise HTTPException(status_code=404, detail="Cloud image not found")

        # Delete the file if it exists
        if image.storage_path and os.path.exists(image.storage_path):
            try:
                os.remove(image.storage_path)
                logger.info(f"Deleted cloud image file: {image.storage_path}")
            except Exception as e:
                logger.warning(f"Failed to delete cloud image file: {e}")

        db.delete(image)
        db.commit()

        logger.info(f"Deleted cloud image: {image.name}")
        return {"message": "Cloud image deleted successfully"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to delete cloud image: {e}")
        db.rollback()
        raise api_error(500, 'Could not delete cloud image', e)


@router.get("/setup-script")
def get_template_setup_script(
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user)
):
    """Get the shell script to setup cloud image templates on Proxmox"""
    # Get first 3 cloud images for the script
    images = db.query(CloudImage).filter(CloudImage.is_available == True).limit(3).all()

    script_lines = [
        "#!/bin/bash",
        "# Cloud Image Template Setup Script for Proxmox",
        "# Run this script on your Proxmox node as root",
        "",
        "set -e",
        "",
        "echo '============================================'",
        "echo 'Setting up cloud image templates...'",
        "echo '============================================'",
        "",
    ]

    for idx, image in enumerate(images):
        template_id = 9000 + idx
        name = shlex.quote(re.sub(r"[^a-z0-9.-]+", "-", image.name.lower()).strip("-.") or "cloud-image")
        file, url = shlex.quote(check_file_name(image.filename)), shlex.quote(image.download_url)
        script_lines.extend([
            f"if ! qm status {template_id} &>/dev/null; then",
            f"  echo 'Creating template {template_id}: '{name}",
            f"  wget -q -O /var/lib/vz/template/iso/{file} -- {url}",
            f"  qm create {template_id} --name {name} --memory 2048 --cores 2 --net0 virtio,bridge=vmbr0",
            f"  qm importdisk {template_id} /var/lib/vz/template/iso/{file} local-lvm",
            f"  qm set {template_id} --scsihw virtio-scsi-pci --scsi0 local-lvm:vm-{template_id}-disk-0",
            f"  qm set {template_id} --ide2 local-lvm:cloudinit",
            f"  qm set {template_id} --boot order=scsi0",
            f"  qm set {template_id} --serial0 socket --vga serial0",
            f"  qm set {template_id} --agent enabled=1",
            f"  qm template {template_id}",
            f"  echo '✓ Template {template_id} created'",
            "else",
            f"  echo 'Template {template_id} already exists'",
            "fi",
            "",
        ])

    script_lines.extend([
        "echo '============================================'",
        "echo 'Template setup complete!'",
        "echo 'You can now use cloud images in Depl0y'",
        "echo '============================================'",
    ])

    return {
        "script": "\n".join(script_lines)
    }


@router.get("/templates/status/{node_id}")
def check_templates_on_node(
    node_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user)
):
    """Check which cloud image templates exist on a Proxmox node"""
    try:
        from app.models import ProxmoxNode, ProxmoxHost
        from app.services.proxmox import ProxmoxService

        node = db.query(ProxmoxNode).filter(ProxmoxNode.id == node_id).first()
        if not node:
            raise HTTPException(status_code=404, detail="Node not found")

        host = db.query(ProxmoxHost).filter(ProxmoxHost.id == node.host_id).first()
        if not host:
            raise HTTPException(status_code=404, detail="Proxmox host not found")

        proxmox = ProxmoxService(host)

        # Check templates 9000-9010
        template_status = {}
        for i in range(9000, 9011):
            try:
                proxmox.proxmox.nodes(node.node_name).qemu(i).status.current.get()
                template_status[i] = True
            except:
                template_status[i] = False

        return {
            "node_id": node_id,
            "node_name": node.node_name,
            "templates": template_status
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to check templates: {e}")
        raise api_error(500, 'Could not check templates on node', e)


class SetupTemplatesRequest(BaseModel):
    node_id: int
    cloud_image_ids: List[int]


@router.post("/setup-templates")
def setup_templates_automated(
    request: SetupTemplatesRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user=Depends(require_operator)
):
    """Automatically setup cloud image templates on a Proxmox node"""
    try:
        from app.models import ProxmoxNode, ProxmoxHost
        from app.services.cloud_images import create_template_on_node

        node = db.query(ProxmoxNode).filter(ProxmoxNode.id == request.node_id).first()
        if node is not None:
            ensure_host_access(current_user, node.host_id, db)
        if not node:
            raise HTTPException(status_code=404, detail="Node not found")

        host = db.query(ProxmoxHost).filter(ProxmoxHost.id == node.host_id).first()
        if not host:
            raise HTTPException(status_code=404, detail="Proxmox host not found")

        # Validate all cloud images exist
        for image_id in request.cloud_image_ids:
            image = db.query(CloudImage).filter(CloudImage.id == image_id).first()
            if not image:
                raise HTTPException(status_code=404, detail=f"Cloud image {image_id} not found")

        # Start template creation in background
        for image_id in request.cloud_image_ids:
            template_vmid = 9000 + (image_id - 1)
            background_tasks.add_task(
                create_template_on_node,
                image_id,
                request.node_id,
                template_vmid,
                db
            )

        return {
            "message": f"Template setup started for {len(request.cloud_image_ids)} cloud images on node {node.node_name}",
            "node_id": request.node_id,
            "node_name": node.node_name,
            "cloud_image_ids": request.cloud_image_ids
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to start template setup: {e}")
        raise api_error(500, 'Request failed: setup templates automated', e)


@router.get("/ssh-status")
def check_ssh_status(
    db: Session = Depends(get_db),
    current_user=Depends(require_operator)
):
    """Check if SSH access is configured for Proxmox hosts"""
    try:
        import subprocess
        from app.models import ProxmoxHost

        # Get the first Proxmox host
        host = scope_to_hosts(db.query(ProxmoxHost), ProxmoxHost.id, current_user, db).first()
        if not host:
            return {
                "configured": False,
                "message": "No Proxmox host configured"
            }

        # Test SSH connection
        try:
            result = run_ssh(ssh_address(host), shell("echo SSH_KEY_CONFIGURED"), timeout=15)
            if result.ok and 'SSH_KEY_CONFIGURED' in result.stdout:
                return {
                    "configured": True,
                    "message": "SSH access is configured",
                    "host": host.hostname
                }
            else:
                return {
                    "configured": False,
                    "message": "SSH access not configured. Please run the setup script.",
                    "host": host.hostname
                }
        except subprocess.TimeoutExpired:
            return {
                "configured": False,
                "message": "SSH connection timed out",
                "host": host.hostname
            }
        except HostKeyError as key_error:
            return {
                "configured": False,
                "message": error_message('Could not check ssh status', key_error),
                "host": host.hostname
            }
        except Exception as ssh_error:
            logger.warning(f"SSH check failed: {ssh_error}")
            return {
                "configured": False,
                "message": "SSH access not configured",
                "host": host.hostname
            }
    except Exception as e:
        logger.error(f"Failed to check SSH status: {e}")
        raise api_error(500, 'Could not check ssh status', e)



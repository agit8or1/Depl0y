"""VM Import API - Import VMs from VMware, VirtualBox, Hyper-V and other platforms"""
import json
import logging
import os
import re
import shutil
import subprocess
import zipfile

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Request, UploadFile, status
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import AfterValidator, BaseModel, Field
from typing import Annotated, List, Literal, Optional

from app.api.auth import ensure_host_access, require_operator, user_has_host_access
from app.core.config import settings
from app.core.errors import PublicError, api_error, error_brief
from app.core.database import SessionLocal, get_db
from app.services.vmid_reservations import release_vmid, reserve_vmid
from app.models.database import UserRole
from app.services import disk_convert
from app.services import vm_import_service as svc
from app.services.disk_convert import ConvertDiskRequest, NodeName, StorageId
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

router = APIRouter()


def _own_job(job_id: str, user) -> dict:
    """The import job, for the user who started it and for admins; 404 for anyone else."""
    job = svc.get_import_job(job_id)
    if not job or (user.role != UserRole.ADMIN and job.get("owner_id") != user.id):
        raise HTTPException(status_code=404, detail="Import job not found")
    return job


# ---------------------------------------------------------------------------
# VMware connection models
# ---------------------------------------------------------------------------

class VMwareConnectRequest(BaseModel):
    hostname: str
    username: str
    password: str
    port: int = 443
    verify_ssl: bool = False


class VMwarePrepareRequest(BaseModel):
    hostname: str
    username: str
    password: str
    port: int = 443
    verify_ssl: bool = False
    moref: str  # VM managed object reference ID


# ---------------------------------------------------------------------------
# VMware endpoints
# ---------------------------------------------------------------------------

@router.post("/vmware/test")
def vmware_test_connection(
    req: VMwareConnectRequest,
    current_user=Depends(require_operator),
):
    """Test connection to an ESXi host or vCenter server."""
    try:
        from app.services import vmware_service
        info = vmware_service.test_connection(
            req.hostname, req.username, req.password, req.port, req.verify_ssl
        )
        return {"success": True, **info}
    except Exception as e:
        raise api_error(400, 'Connection failed', e)


@router.post("/vmware/vms")
def vmware_list_vms(
    req: VMwareConnectRequest,
    current_user=Depends(require_operator),
):
    """List all VMs on a VMware ESXi host or vCenter."""
    try:
        from app.services import vmware_service
        vms = vmware_service.list_vms(
            req.hostname, req.username, req.password, req.port, req.verify_ssl
        )
        return {"vms": vms}
    except Exception as e:
        raise api_error(400, 'Failed to list VMs', e)


@router.post("/vmware/prepare", status_code=status.HTTP_201_CREATED)
async def vmware_prepare_import(
    req: VMwarePrepareRequest,
    background_tasks: BackgroundTasks,
    current_user=Depends(require_operator),
):
    """
    Start downloading a VM from VMware for import.
    Creates an import job and begins downloading VMDKs in the background.
    Poll /{job_id}/progress until status == 'parsed', then call /{job_id}/deploy.
    """
    job_id = svc.create_import_job(current_user.id)
    import_dir = svc.new_import_dir(job_id)

    job = svc.get_import_job(job_id)
    job["import_dir"] = import_dir
    job["status"] = "downloading"
    job["status_message"] = "Connecting to VMware..."
    job["source_type"] = "vmware"

    background_tasks.add_task(
        _run_vmware_download,
        job_id,
        req.hostname,
        req.username,
        req.password,
        req.port,
        req.verify_ssl,
        req.moref,
        import_dir,
    )

    return {"job_id": job_id, "message": "VMware download started"}


async def _run_vmware_download(
    job_id: str,
    hostname: str,
    username: str,
    password: str,
    port: int,
    verify_ssl: bool,
    moref: str,
    import_dir: str,
):
    """Background task: download VMDK files from VMware."""
    from app.services import vmware_service

    job = svc.get_import_job(job_id)
    if not job:
        return

    try:
        vmware_service.download_vm_disks(
            job_id=job_id,
            hostname=hostname,
            username=username,
            password=password,
            port=port,
            verify_ssl=verify_ssl,
            moref=moref,
            import_dir=import_dir,
            job=job,
        )
        # Download complete — mark as parsed so the UI can advance to Review step
        job["status"] = "parsed"
        job["filename"] = f"vmware-import-{moref}"

    except Exception as e:
        logger.error(f"VMware download job {job_id} failed: {e}", exc_info=True)
        job["status"] = "error"
        job["error"] = error_brief(e)
        job["status_message"] = f"Download failed: {error_brief(e)}"
        try:
            shutil.rmtree(import_dir, ignore_errors=True)
        except Exception:
            pass

SUPPORTED_EXTENSIONS = {
    ".ova", ".ovf", ".vmdk", ".vhd", ".vhdx", ".qcow2", ".img", ".raw", ".zip"
}
MAX_FILE_SIZE_BYTES = 200 * 1024 * 1024 * 1024  # 200 GB


class ImportDeployRequest(BaseModel):
    proxmox_host_id: int
    node_id: int
    storage: StorageId
    vm_name: Optional[str] = None
    cpu_cores: Optional[int] = None
    memory_mb: Optional[int] = None
    network_bridge: Optional[str] = "vmbr0"
    os_type: Optional[str] = None
    username: Optional[str] = "administrator"
    password: Optional[str] = ""


@router.get("/")
def list_imports(current_user=Depends(require_operator)):
    """List all active import jobs."""
    return [
        {
            "job_id": j["id"],
            "status": j["status"],
            "progress": j["progress"],
            "status_message": j["status_message"],
            "filename": j.get("filename", ""),
            "file_size_mb": j.get("file_size_mb", 0),
            "specs": j.get("specs"),
            "error": j.get("error"),
        }
        for j in svc.list_import_jobs()
        if current_user.role == UserRole.ADMIN or j.get("owner_id") == current_user.id
    ]


@router.post("/upload", status_code=status.HTTP_201_CREATED)
async def upload_import_file(
    file: UploadFile = File(...),
    current_user=Depends(require_operator),
):
    """
    Upload a VM image file for import.

    Supported formats:
    - OVA (VMware/VirtualBox archive)
    - OVF + VMDK (separate or zipped)
    - VMDK (VMware disk)
    - VHD / VHDX (Hyper-V)
    - QCOW2 / RAW / IMG (QEMU/KVM)
    """
    filename = file.filename or "upload"
    _, ext = os.path.splitext(filename.lower())

    if ext not in SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{ext}'. Supported: {', '.join(sorted(SUPPORTED_EXTENSIONS))}",
        )

    job_id = svc.create_import_job(current_user.id)
    import_dir = svc.new_import_dir(job_id)

    job = svc.get_import_job(job_id)
    job["import_dir"] = import_dir

    try:
        safe_filename = os.path.basename(filename)
        file_path = os.path.join(import_dir, safe_filename)

        total_written = 0
        with open(file_path, "wb") as f:
            while True:
                chunk = await file.read(1024 * 1024)  # 1 MB chunks
                if not chunk:
                    break
                f.write(chunk)
                total_written += len(chunk)
                if total_written > MAX_FILE_SIZE_BYTES:
                    raise HTTPException(
                        status_code=413, detail="File too large (max 200 GB)"
                    )

        job["status"] = "parsing"
        job["status_message"] = "Parsing VM specifications..."

        # Parse specs based on file type
        specs: dict = {
            "name": "imported-vm",
            "cpu_cores": 1,
            "memory_mb": 512,
            "disks": [],
            "os_type": "other",
            "description": "",
        }

        if ext == ".ova":
            ovf_path = svc.extract_ova(file_path, import_dir)
            if ovf_path:
                specs = svc.parse_ovf(ovf_path)

        elif ext == ".ovf":
            specs = svc.parse_ovf(file_path)

        elif ext == ".zip":
            try:
                with zipfile.ZipFile(file_path, "r") as zf:
                    zf.extractall(import_dir)
                os.remove(file_path)
                for fname in os.listdir(import_dir):
                    if fname.lower().endswith(".ovf"):
                        specs = svc.parse_ovf(os.path.join(import_dir, fname))
                        break
            except Exception as e:
                logger.warning(f"ZIP extraction failed: {e}")

        elif ext in (".vmdk", ".vhd", ".vhdx", ".qcow2", ".img", ".raw"):
            # Probe with qemu-img for disk size
            try:
                result = subprocess.run(
                    ["qemu-img", "info", "--output=json", file_path],
                    capture_output=True, text=True, timeout=30,
                )
                if result.returncode == 0:
                    info = json.loads(result.stdout)
                    vsz = info.get("virtual-size", 0)
                    disk_gb = max(1, int(vsz // (1024 ** 3)))
                    specs["disks"] = [{
                        "id": "disk0",
                        "capacity_gb": disk_gb,
                        "file_ref": "disk0",
                        "filename": safe_filename,
                    }]
            except Exception as e:
                logger.warning(f"qemu-img info failed: {e}")

        disk_files = svc.find_disk_files(import_dir)

        job["specs"] = specs
        job["disk_files"] = [os.path.basename(d) for d in disk_files]
        job["status"] = "parsed"
        job["status_message"] = "File parsed successfully. Ready to deploy."
        job["progress"] = 0
        job["filename"] = safe_filename
        job["file_size_mb"] = round(total_written / (1024 * 1024), 1)

        return {
            "job_id": job_id,
            "filename": safe_filename,
            "file_size_mb": job["file_size_mb"],
            "specs": specs,
            "disk_files": job["disk_files"],
        }

    except HTTPException:
        shutil.rmtree(import_dir, ignore_errors=True)
        svc.delete_import_job(job_id)
        raise
    except Exception as e:
        logger.error(f"Upload failed: {e}", exc_info=True)
        shutil.rmtree(import_dir, ignore_errors=True)
        svc.delete_import_job(job_id)
        raise api_error(500, 'Upload failed', e)


@router.post("/{job_id}/deploy")
async def deploy_import(
    job_id: str,
    request: ImportDeployRequest,
    background_tasks: BackgroundTasks,
    current_user=Depends(require_operator),
    db: Session = Depends(get_db),
):
    """Start deploying an uploaded VM image to Proxmox."""
    ensure_host_access(current_user, request.proxmox_host_id, db)
    from app.models import ProxmoxNode
    _node = db.query(ProxmoxNode).filter(ProxmoxNode.id == request.node_id).first()
    if _node is None or _node.host_id != request.proxmox_host_id:
        raise HTTPException(status_code=400, detail="node_id does not belong to proxmox_host_id")
    job = _own_job(job_id, current_user)

    if job["status"] != "parsed":
        raise HTTPException(
            status_code=400,
            detail=f"Import job is in state '{job['status']}', expected 'parsed'",
        )

    job["status"] = "queued"
    job["status_message"] = "Queued for deployment..."

    background_tasks.add_task(
        svc.run_import_job, job_id, request.model_dump(), SessionLocal
    )

    return {"message": "Import deployment started", "job_id": job_id}


@router.get("/{job_id}/progress")
def get_import_progress(job_id: str, current_user=Depends(require_operator)):
    """Get progress of an import job."""
    job = _own_job(job_id, current_user)

    return {
        "job_id": job_id,
        "status": job["status"],
        "progress": job["progress"],
        "status_message": job["status_message"],
        "error": job.get("error"),
        "vm_id": job.get("vm_id"),
        "vmid": job.get("vmid"),
        "manual_import_cmd": job.get("manual_import_cmd"),
    }


@router.delete("/{job_id}")
def cancel_import(job_id: str, current_user=Depends(require_operator)):
    """Cancel or clean up an import job."""
    job = _own_job(job_id, current_user)

    if job["status"] in ("converting", "deploying", "queued"):
        raise HTTPException(
            status_code=400,
            detail="Cannot delete an in-progress import job. Wait for it to complete or fail.",
        )

    svc.delete_import_job(job_id)
    return {"message": "Import job deleted"}


# ---------------------------------------------------------------------------
# New import endpoints
# ---------------------------------------------------------------------------

# Format detection map: extension → (format, recommendations)
_FORMAT_MAP = {
    ".qcow2":  ("qcow2",  ["Ready to import directly via Disk Image tab",
                            "Most efficient format for KVM/QEMU VMs"]),
    ".vmdk":   ("vmdk",   ["Import via Disk Image tab",
                            "Consider converting to qcow2 for better performance",
                            "Use convert-disk endpoint to convert on the Proxmox node"]),
    ".vhd":    ("vhd",    ["Hyper-V disk image",
                            "Convert to qcow2 before importing for best compatibility"]),
    ".vhdx":   ("vhdx",   ["Hyper-V VHDX disk image",
                            "Convert to qcow2 before importing for best compatibility"]),
    ".raw":    ("raw",    ["Raw disk image",
                            "Can be imported directly; qcow2 is preferred for snapshots"]),
    ".img":    ("raw",    ["Raw disk image (IMG)",
                            "Importable directly; rename or convert to qcow2 if needed"]),
    ".ova":    ("ova",    ["VMware/VirtualBox archive containing OVF + VMDK",
                            "Upload via OVA/OVF tab for automatic spec extraction",
                            "The VMDK disk inside will be converted to qcow2 during import"]),
    ".ovf":    ("ovf",    ["OVF descriptor file",
                            "Upload together with its VMDK disk via OVA/OVF tab"]),
    ".iso":    ("iso",    ["CD/DVD ISO image — not a disk image for VM import",
                            "Upload to Proxmox ISO storage and attach to a VM instead"]),
    ".zip":    ("zip",    ["ZIP archive — may contain OVF+VMDK",
                            "Upload via OVA/OVF tab; the server will extract and detect contents"]),
}


class DetectFormatRequest(BaseModel):
    filename: Optional[str] = None
    url: Optional[str] = None


@router.get("/detect-format")
def detect_format(
    filename: Optional[str] = None,
    url: Optional[str] = None,
    current_user=Depends(require_operator),
):
    """
    Detect disk/VM image format from a filename or URL.
    Returns the detected format and import recommendations.
    """
    name = filename or url or ""
    # Strip query strings from URL paths
    name = name.split("?")[0].split("#")[0]
    _, ext = os.path.splitext(name.lower())

    fmt, recommendations = _FORMAT_MAP.get(ext, (
        "unknown",
        [f"Unrecognised extension '{ext}'",
         "Supported: qcow2, vmdk, vhd, vhdx, raw, img, ova, ovf, zip"],
    ))

    return {
        "filename": os.path.basename(name),
        "extension": ext,
        "format": fmt,
        "recommendations": recommendations,
        "supported": fmt != "unknown",
        "direct_import": fmt in ("qcow2", "raw"),
        "needs_conversion": fmt in ("vmdk", "vhd", "vhdx"),
        "is_archive": fmt in ("ova", "zip", "ovf"),
    }


# ---------------------------------------------------------------------------
# From-URL import (downloads directly to Proxmox storage, then creates VM)
# ---------------------------------------------------------------------------

class FromUrlRequest(BaseModel):
    url: str
    proxmox_host_id: int
    node: NodeName     # node name, e.g. "pve"
    storage: StorageId # Proxmox storage ID, e.g. "local-lvm"
    filename: Optional[str] = None      # override filename on Proxmox side
    checksum: Optional[str] = None
    checksum_algorithm: Optional[str] = None
    # VM creation params
    vm_name: Optional[str] = "imported-vm"
    vmid: Optional[int] = None
    cores: Optional[int] = 2
    memory: Optional[int] = 2048       # MB
    os_type: Optional[str] = "l26"
    network_bridge: Optional[str] = "vmbr0"
    disk_bus: Optional[Literal["scsi", "virtio", "sata", "ide"]] = "scsi"


@router.post("/from-url", status_code=status.HTTP_202_ACCEPTED)
async def import_from_url(
    req: FromUrlRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user=Depends(require_operator),
):
    """
    Download a VM image/OVA from a URL directly to Proxmox storage, then
    create a VM using the downloaded disk.

    Steps:
      1. POST /nodes/{node}/storage/{storage}/download-url  (Proxmox API)
      2. Poll the returned UPID until the task finishes
      3. POST /nodes/{node}/qemu  to create the VM with import-from

    Returns: { job_id, upid, status }
    """
    ensure_host_access(current_user, req.proxmox_host_id, db)
    from app.models import ProxmoxHost

    host = db.query(ProxmoxHost).filter(
        ProxmoxHost.id == req.proxmox_host_id,
        ProxmoxHost.is_active == True,
    ).first()
    if not host:
        raise HTTPException(status_code=404, detail="Proxmox host not found")

    job_id = svc.create_import_job(current_user.id)
    job = svc.get_import_job(job_id)
    job["source_type"] = "url"
    job["status"] = "downloading"
    job["status_message"] = f"Queued: downloading from {req.url}"

    background_tasks.add_task(
        _run_from_url_import,
        job_id,
        req.model_dump(),
        host.id,
    )

    return {"job_id": job_id, "status": "downloading",
            "message": "URL import started — poll /{job_id}/progress for updates"}


async def _run_from_url_import(job_id: str, req: dict, host_id: int):
    """Background: download URL → Proxmox storage → create VM."""
    import asyncio
    from app.core.database import SessionLocal
    from app.models import ProxmoxHost
    from app.services.proxmox import ProxmoxService

    reserved_vmid = None   # released in the finally below
    job = svc.get_import_job(job_id)
    if not job:
        return

    db = SessionLocal()
    try:
        host = db.query(ProxmoxHost).filter(ProxmoxHost.id == host_id).first()
        if not host:
            job["status"] = "error"
            job["error"] = "Proxmox host not found"
            return

        pve = ProxmoxService(host).proxmox
        node = req["node"]
        storage = req["storage"]

        # 1. Determine filename from URL if not provided
        raw_url = req["url"]
        filename = req.get("filename") or ""
        if not filename:
            url_path = raw_url.split("?")[0].split("#")[0]
            filename = os.path.basename(url_path) or "imported-disk.img"
        # Sanitize
        filename = re.sub(r"[^a-zA-Z0-9._-]", "_", filename)

        # 2. Trigger Proxmox download-url
        job["status_message"] = f"Requesting Proxmox to download: {filename}"
        download_params = {
            "url": raw_url,
            "content": "import",
            "filename": filename,
        }
        if req.get("checksum"):
            download_params["checksum"] = req["checksum"]
        if req.get("checksum_algorithm"):
            download_params["checksum-algorithm"] = req["checksum_algorithm"]

        try:
            dl_result = pve.nodes(node).storage(storage).post(
                "download-url", **download_params
            )
        except Exception as e:
            # Some Proxmox versions expose as a sub-resource path
            try:
                dl_result = pve.nodes(node).storage(storage).__getattr__("download-url").post(
                    **download_params
                )
            except Exception:
                raise e

        download_upid = dl_result if isinstance(dl_result, str) else str(dl_result)
        job["status_message"] = f"Downloading via Proxmox (UPID: {download_upid[:30]}...)"
        job["download_upid"] = download_upid

        # 3. Poll download task
        max_wait = 7200  # 2 hours
        waited = 0
        poll_interval = 5
        while waited < max_wait:
            await asyncio.sleep(poll_interval)
            waited += poll_interval
            try:
                task_status = pve.nodes(node).tasks(download_upid).status.get()
                pct = int(task_status.get("upid_extra", {}).get("progress", 0) or 0)
                job["progress"] = min(50, pct // 2)
                if task_status.get("status") == "stopped":
                    exit_status = task_status.get("exitstatus", "")
                    if exit_status == "OK":
                        break
                    else:
                        raise RuntimeError(f"Download task failed: {exit_status}")
            except RuntimeError:
                raise
            except Exception:
                pass  # ignore transient poll errors

        job["progress"] = 50
        job["status_message"] = f"Download complete. Creating VM from {filename}..."

        # 4. Get next VMID if not provided
        vmid = req.get("vmid") or None
        if not vmid:
            vmid = reserve_vmid(pve)
            reserved_vmid = vmid

        vm_name = re.sub(r"[^a-zA-Z0-9_-]", "-", req.get("vm_name") or "imported-vm")[:63] or "imported-vm"
        cores = max(1, int(req.get("cores") or 2))
        memory = max(256, int(req.get("memory") or 2048))
        os_type = req.get("os_type") or "l26"
        bridge = req.get("network_bridge") or "vmbr0"
        bus = req.get("disk_bus") or "scsi"
        _, ext = os.path.splitext(filename.lower())
        fmt_hint = ""
        if ext in (".qcow2",):
            fmt_hint = ",format=qcow2"
        elif ext in (".vmdk",):
            fmt_hint = ",format=vmdk"
        elif ext in (".raw", ".img"):
            fmt_hint = ",format=raw"

        disk_key = f"{bus}0"
        import_volid = f"{storage}:0,import-from={storage}:{filename}{fmt_hint}"

        # 5. Create VM
        job["status"] = "deploying"
        job["status_message"] = f"Creating VM {vm_name} (VMID {vmid})..."
        create_params = {
            "vmid": vmid,
            "name": vm_name,
            "cores": cores,
            "memory": memory,
            "scsihw": "virtio-scsi-pci",
            "ostype": os_type,
            "net0": f"virtio,bridge={bridge}",
            "agent": "1",
            "onboot": 1,
            disk_key: import_volid,
        }
        create_upid = pve.nodes(node).qemu.post(**create_params)

        job["vmid"] = vmid
        job["vm_create_upid"] = str(create_upid)
        job["status"] = "completed"
        job["progress"] = 100
        job["status_message"] = f"VM {vm_name} (VMID {vmid}) created successfully"

    except Exception as e:
        logger.error(f"from-url import job {job_id} failed: {e}", exc_info=True)
        job["status"] = "error"
        job["error"] = error_brief(e)
        job["status_message"] = f"Import failed: {error_brief(e)}"
    finally:
        release_vmid(reserved_vmid)
        db.close()


# ---------------------------------------------------------------------------
# From-OVF import (client parses OVF XML, sends config, we create the VM)
# ---------------------------------------------------------------------------

def _check_volume_name(value: str) -> str:
    """A volume name or ID goes into a comma-separated Proxmox disk option, where a comma
    would start another option."""
    if value and (not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._+=:/-]*", value) or ".." in value):
        raise ValueError("not a valid Proxmox volume name")
    return value


VolumeName = Annotated[str, Field(max_length=310), AfterValidator(_check_volume_name)]


class OvfDisk(BaseModel):
    id: str = ""
    capacity_gb: int = 20
    file_ref: str = ""
    filename: VolumeName = ""
    volid: Optional[VolumeName] = None   # already-uploaded Proxmox volume ID


class OvfNic(BaseModel):
    name: str = ""
    bridge: str = "vmbr0"


class FromOvfRequest(BaseModel):
    # OVF-extracted config
    vm_name: str = "imported-vm"
    cpu_cores: int = 2
    memory_mb: int = 2048
    os_type: str = "l26"
    disks: List[OvfDisk] = []
    nics: List[OvfNic] = []
    description: str = ""
    # Proxmox target
    proxmox_host_id: int
    node: NodeName
    storage: StorageId
    vmid: Optional[int] = None
    network_bridge: str = "vmbr0"


@router.post("/from-ovf", status_code=status.HTTP_201_CREATED)
def import_from_ovf(
    req: FromOvfRequest,
    db: Session = Depends(get_db),
    current_user=Depends(require_operator),
):
    """
    Create a Proxmox VM from an OVF specification parsed on the client side.
    Assumes disk files have already been uploaded to the target Proxmox storage.

    Returns: { vmid, upid }
    """
    ensure_host_access(current_user, req.proxmox_host_id, db)
    from app.models import ProxmoxHost
    from app.services.proxmox import ProxmoxService

    host = db.query(ProxmoxHost).filter(
        ProxmoxHost.id == req.proxmox_host_id,
        ProxmoxHost.is_active == True,
    ).first()
    if not host:
        raise HTTPException(status_code=404, detail="Proxmox host not found")

    pve = ProxmoxService(host).proxmox

    # Resolve VMID
    vmid = req.vmid or None
    reserved_vmid = None
    if not vmid:
        vmid = reserved_vmid = reserve_vmid(pve)

    vm_name = re.sub(r"[^a-zA-Z0-9_-]", "-", req.vm_name)[:63] or "imported-vm"
    cores = max(1, req.cpu_cores)
    memory = max(256, req.memory_mb)
    os_type = req.os_type or "l26"

    # Build create params
    create_params: dict = {
        "vmid": vmid,
        "name": vm_name,
        "cores": cores,
        "sockets": 1,
        "memory": memory,
        "ostype": os_type,
        "scsihw": "virtio-scsi-pci",
        "agent": "1",
        "onboot": 1,
    }
    if req.description:
        create_params["description"] = req.description[:512]

    # Network interfaces — first NIC uses OVF mapping, rest use bridge from nics list
    if req.nics:
        for i, nic in enumerate(req.nics[:4]):
            bridge = nic.bridge or req.network_bridge or "vmbr0"
            create_params[f"net{i}"] = f"virtio,bridge={bridge}"
    else:
        create_params["net0"] = f"virtio,bridge={req.network_bridge or 'vmbr0'}"

    # Disks — attach by volid if provided
    for i, disk in enumerate(req.disks[:8]):
        if disk.volid:
            bus_key = f"scsi{i}"
            create_params[bus_key] = disk.volid
        elif disk.filename:
            # import-from syntax
            bus_key = f"scsi{i}"
            create_params[bus_key] = (
                f"{req.storage}:{disk.capacity_gb},"
                f"import-from={req.storage}:{disk.filename}"
            )
    if i == 0 and req.disks:
        create_params["boot"] = "order=scsi0"

    try:
        upid = pve.nodes(req.node).qemu.post(**create_params)
        return {"vmid": vmid, "upid": str(upid), "vm_name": vm_name}
    except Exception as e:
        raise api_error(500, 'VM creation failed', e)
    finally:
        release_vmid(reserved_vmid)   # the VM config exists once qemu.post returns


# ---------------------------------------------------------------------------
# Convert-disk: see app/services/disk_convert.py
# ---------------------------------------------------------------------------

def _audit_context(request: Request) -> dict:
    auth = request.scope.get("depl0y_auth") or {}
    return {"auth": auth.get("method"), "api_key_id": auth.get("api_key_id"),
            "ip_address": request.client.host if request.client else None}


def _audit_rejection(request: Request, user_id: Optional[int], host_id: Optional[int], details: dict) -> None:
    context = _audit_context(request)
    disk_convert.audit("disk_convert_rejected", user_id=user_id, host_id=host_id, success=False,
                       ip_address=context.pop("ip_address"), details={**context, **details})


class _AuditedRoute(APIRoute):
    """Record requests that fail validation: which fields and why, never the values."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def audited(request: Request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                user_id = (request.scope.get("depl0y_auth") or {}).get("user_id")
                if user_id is not None:
                    names = {"body", "path", "query", *ConvertDiskRequest.model_fields}
                    invalid = [{"field": ".".join(str(p) for p in e["loc"] if p in names), "type": e["type"]}
                               for e in exc.errors()[:10]]
                    _audit_rejection(request, user_id, None, {"reason": "invalid_request", "invalid": invalid})
                raise
        return audited


convert_router = APIRouter(route_class=_AuditedRoute)


@convert_router.post("/convert-disk", status_code=status.HTTP_202_ACCEPTED)
def convert_disk(
    req: ConvertDiskRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user=Depends(require_operator),
):
    """
    Convert a disk image (VMDK, VHD, VHDX, qcow2, raw) to qcow2 or raw on a Proxmox node.
    The result is a new file in target_storage, which must be a file storage; the source
    is not changed and an existing file is never replaced.

    Runs in the background. Returns the job; poll GET /convert-disk/{job_id} until its
    status is completed, error or cancelled.
    """
    from app.models import ProxmoxHost
    from app.services.proxmox import ProxmoxService
    try:
        ensure_host_access(current_user, req.proxmox_host_id, db)
        host = db.query(ProxmoxHost).filter(
            ProxmoxHost.id == req.proxmox_host_id,
            ProxmoxHost.is_active == True,
        ).first()
        if not host:
            raise PublicError("Proxmox host not found", 404)
        if not settings.DISK_CONVERSION_ENABLED:
            raise PublicError("Disk conversion is switched off on this server.", 503)
        disk_convert.check_start_rate(current_user.id)
        try:
            pve = ProxmoxService(host).proxmox
        except Exception as exc:
            raise api_error(502, "Could not connect to Proxmox", exc) from exc
        plan = disk_convert.plan_conversion(pve, host, req)
        return disk_convert.start_job(plan, current_user.id, _audit_context(request)).public()
    except HTTPException as exc:
        _audit_rejection(request, current_user.id, req.proxmox_host_id, {
            "reason": exc.detail, "node": req.node, "source_volid": req.source_volid,
            "target_storage": req.target_storage, "format": req.target_format})
        raise


def _own_conversion(job_id: str, user, db: Session) -> disk_convert.ConversionJob:
    """The conversion, for admins and for the user who started it while they still have the host."""
    job = disk_convert.get_job(job_id)
    if job is None or (user.role != UserRole.ADMIN and (
            job.user_id != user.id or not user_has_host_access(user, job.plan.host_id, db))):
        raise HTTPException(status_code=404, detail="Conversion job not found")
    return job


@convert_router.get("/convert-disk/{job_id}")
def get_conversion(job_id: str, db: Session = Depends(get_db), current_user=Depends(require_operator)):
    """Status and progress of a disk conversion."""
    return _own_conversion(job_id, current_user, db).public()


@convert_router.delete("/convert-disk/{job_id}", status_code=status.HTTP_202_ACCEPTED)
def cancel_conversion(job_id: str, db: Session = Depends(get_db), current_user=Depends(require_operator)):
    """Stop a running conversion. The node removes the unfinished file; the source is untouched."""
    job = _own_conversion(job_id, current_user, db)
    if not job.active:
        raise HTTPException(status_code=409, detail="The conversion has already finished")
    disk_convert.cancel_job(job)
    return {"job_id": job.id, "message": "Cancelling the conversion"}


router.include_router(convert_router)

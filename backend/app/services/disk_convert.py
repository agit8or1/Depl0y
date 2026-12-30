"""Convert a disk image on a Proxmox node (VMDK, VHD, VHDX, qcow2 or raw to qcow2 or raw).

The request names volumes, never paths or commands:

1. `ConvertDiskRequest` accepts only well-formed Proxmox identifiers.
2. `plan_conversion()` checks them against what Proxmox itself reports: the node is in the
   cluster and online, both storages are enabled and active on that node, the source volume
   exists, and Depl0y's Proxmox account may write to the destination.
3. `start_job()` runs disk_convert_remote.py on that node in a background thread. The remote
   command is a fixed program plus separately quoted arguments (`remote_command()`).

Raw command output goes to the server log only. Callers get fixed messages (`ERRORS`).
"""
import ipaddress
import json
import logging
import posixpath
import re
import shlex
import subprocess  # nosec B404 - ssh as an argument list; see remote_command for the remote side
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Dict, List, Literal, Optional

from pydantic import AfterValidator, BaseModel, Field, model_validator

from app.core.errors import PublicError, api_error, clean_text
from app.core.logsafe import log_safe

logger = logging.getLogger(__name__)

CONVERT_TIMEOUT = 4 * 3600        # seconds, enforced on the node and here
MAX_ACTIVE_PER_HOST = 2
STARTS_PER_WINDOW, START_WINDOW = 10, 600     # per user
MAX_FINISHED_JOBS = 200

FILE_STORAGE_TYPES = {"dir", "nfs", "cifs", "cephfs", "glusterfs", "btrfs"}
# extension -> qemu-img format name
SOURCE_FORMATS = {"qcow2": "qcow2", "raw": "raw", "img": "raw", "vmdk": "vmdk", "vhd": "vpc", "vhdx": "vhdx"}
# Proxmox does not list these files, so they are looked up by content folder instead.
_UNLISTED = {"vhd", "vhdx"}
_CONTENT_DIRS = {"images": "images", "import": "import", "iso": "template/iso"}

_SCRIPT = Path(__file__).with_name("disk_convert_remote.py")

ERRORS = {
    "source_missing": "The source disk was not found on the node.",
    "source_not_file": "The source is not a regular disk image file.",
    "source_outside_storage": "The source is outside its storage.",
    "source_invalid": "The source is not a valid disk image of the type its name says.",
    "source_external": "The source depends on other files (a backing file, a linked clone, a split or "
                       "encrypted disk) and cannot be converted. Export it as one standalone file first.",
    "source_in_use": "The source disk is in use. Shut down the VM that uses it and try again.",
    "storage_unavailable": "Proxmox could not resolve the storage on this node.",
    "target_unavailable": "The destination storage is not writable.",
    "target_outside_storage": "The destination folder is outside its storage.",
    "target_exists": "A file with that name already exists in the destination storage.",
    "no_space": "There is not enough free space in the destination storage.",
    "tool_missing": "The node lacks the tools for this conversion.",
    "convert_failed": "The conversion failed on the node. The server log has the details.",
    "timeout": "The conversion took too long and was stopped.",
    "cancelled": "The conversion was cancelled.",
    "ssh_failed": "Could not reach the node over SSH.",
}


# ── Identifiers ─────────────────────────────────────────────────────────────────

_STORAGE_ID = re.compile(r"[A-Za-z][A-Za-z0-9._-]{0,98}[A-Za-z0-9]")
_NODE_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
_FILE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+=-]{0,199}")
_VMID = re.compile(r"[1-9][0-9]{2,8}")
# Proxmox would treat these as a guest's own disks; the others are device names on SMB shares.
_RESERVED_NAME = re.compile(r"(?:vm|base|subvol|basevol)-\d+-.*|(?:con|prn|aux|nul|com\d|lpt\d)(?:\..*)?", re.IGNORECASE)


def check_storage_id(value: str) -> str:
    if not _STORAGE_ID.fullmatch(value) or ".." in value:
        raise ValueError("not a valid Proxmox storage name")
    return value


def check_node_name(value: str) -> str:
    if not _NODE_NAME.fullmatch(value):
        raise ValueError("not a valid Proxmox node name")
    return value


def check_file_name(value: str) -> str:
    """One plain file name: no folders, spaces, options or hidden files."""
    if not _FILE_NAME.fullmatch(value) or ".." in value:
        raise ValueError("not a valid file name (letters, digits and . _ + = - only)")
    return value


StorageId = Annotated[str, Field(max_length=100), AfterValidator(check_storage_id)]
NodeName = Annotated[str, Field(max_length=63), AfterValidator(check_node_name)]
FileName = Annotated[str, Field(max_length=200), AfterValidator(check_file_name)]


@dataclass(frozen=True)
class SourceVolume:
    """A disk image volume: storage:<vmid>/<file>, storage:import/<file> or storage:iso/<file>."""
    storage: str
    content: str               # images | import | iso
    folder: str                # the VMID for images, else ""
    name: str

    @classmethod
    def parse(cls, volid: str) -> "SourceVolume":
        storage, colon, rest = volid.partition(":")
        folder, slash, name = rest.partition("/")
        if not colon or not slash:
            raise ValueError("must look like storage:import/file, storage:iso/file or storage:<vmid>/file")
        check_storage_id(storage)
        check_file_name(name)
        if name.rpartition(".")[2].lower() not in SOURCE_FORMATS or "." not in name:
            raise ValueError("unsupported disk format; use " + ", ".join(SOURCE_FORMATS))
        if folder in ("import", "iso"):
            return cls(storage, folder, "", name)
        if _VMID.fullmatch(folder):
            return cls(storage, "images", folder, name)
        raise ValueError("must be a disk image in import, iso or a VM's folder")

    @property
    def volid(self) -> str:
        return f"{self.storage}:{self.folder or self.content}/{self.name}"

    @property
    def extension(self) -> str:
        return self.name.rpartition(".")[2].lower()

    @property
    def format(self) -> str:
        return SOURCE_FORMATS[self.extension]


def check_volid(value: str) -> str:
    SourceVolume.parse(value)
    return value


class ConvertDiskRequest(BaseModel):
    proxmox_host_id: int = Field(gt=0)
    node: NodeName
    source_volid: Annotated[str, Field(max_length=310), AfterValidator(check_volid)]
    target_storage: StorageId
    target_format: Literal["qcow2", "raw"] = "qcow2"
    target_filename: Optional[FileName] = None

    @model_validator(mode="after")
    def _filename_matches_format(self):
        name = self.target_filename
        if name is not None:
            if not name.endswith("." + self.target_format) or name == "." + self.target_format:
                raise ValueError(f"target_filename must end in .{self.target_format}")
            if _RESERVED_NAME.fullmatch(name):
                raise ValueError("target_filename is a reserved name")
        return self

    @property
    def filename(self) -> str:
        """The requested name, or one made from the source's name."""
        if self.target_filename:
            return self.target_filename
        stem = SourceVolume.parse(self.source_volid).name.rpartition(".")[0]
        name = f"{stem}.{self.target_format}"
        return f"converted-{name}" if _RESERVED_NAME.fullmatch(name) else name


# ── Planning: check the request against Proxmox ─────────────────────────────────

@dataclass(frozen=True)
class ConversionPlan:
    host_id: int
    node: str
    address: str
    jump: Optional[str]
    source: SourceVolume
    source_root: str
    source_file: Optional[str]     # path under source_root, only for files Proxmox does not list
    target_storage: str
    target_root: str
    target_dir: Optional[str]      # path under target_root, or None when target_volid is set
    target_volid: Optional[str]
    target_name: str
    target_format: str


def _contents(storage: dict) -> set:
    return {c.strip() for c in str(storage.get("content") or "").split(",")}


def node_storage(pve, node: str, storage_id: str) -> dict:
    """The storage as `node` sees it; refuses one that is missing, disabled or offline."""
    found = next((s for s in pve.nodes(node).storage.get() or [] if s.get("storage") == storage_id), None)
    if found is None:
        raise PublicError(f"Storage {storage_id} is not available on node {node}.")
    if not int(found.get("enabled", 1)) or not int(found.get("active", 1)):
        raise PublicError(f"Storage {storage_id} is disabled or offline on node {node}.", 409)
    return found


def _file_storage(pve, node: str, storage_id: str) -> tuple:
    """(contents, root path, content folder overrides) of a file-backed storage."""
    status = node_storage(pve, node, storage_id)
    if status.get("type") not in FILE_STORAGE_TYPES:
        raise PublicError(
            f"Storage {storage_id} holds block volumes, not files. Choose a file storage (directory, NFS, SMB, "
            "CephFS) here. To put a disk on block storage, create the VM on it: Proxmox converts it on the way.")
    config = pve.storage(storage_id).get() or {}
    root = str(config.get("path") or "")
    if not posixpath.isabs(root) or posixpath.normpath(root) == "/":
        raise PublicError(f"Proxmox did not report a folder for storage {storage_id}.", 502)
    overrides = config.get("content-dirs") or {}
    if isinstance(overrides, str):
        overrides = dict(p.split("=", 1) for p in overrides.split(",") if "=" in p)
    return _contents(status), root, overrides


def _content_dir(overrides: dict, content: str) -> str:
    folder = str(overrides.get(content) or _CONTENT_DIRS[content]).strip("/")
    if not folder or ".." in folder.split("/"):
        raise PublicError("The storage has an unsupported folder layout.", 502)
    return folder


def _node_address(pve, host, node: str) -> tuple:
    """(address, jump host) for SSH to `node`; refuses nodes outside this host's cluster."""
    from app.services.host_ssh import ssh_address
    entry = next((n for n in pve.nodes.get() or [] if n.get("node") == node), None)
    if entry is None:
        raise PublicError(f"Node {node} does not belong to this Proxmox host.")
    if entry.get("status", "online") != "online":
        raise PublicError(f"Node {node} is offline.", 409)
    api_node = ssh_address(host)
    member = next((x for x in pve.cluster.status.get() or []
                   if x.get("type") == "node" and x.get("name") == node), {})
    if member.get("ip"):
        try:
            address = str(ipaddress.ip_address(member["ip"]))
        except ValueError:
            raise PublicError(f"Proxmox reported no usable address for node {node}.", 502) from None
    elif member.get("local"):
        address = api_node
    else:
        raise PublicError(f"Proxmox reported no address for node {node}.", 502)
    return address, (api_node if api_node != address else None)


def _require_write_permission(pve, storage_id: str, privilege: str) -> None:
    """SSH as root bypasses Proxmox's permissions, so apply them here: the account Depl0y
    uses for this host must be allowed to create this kind of content in the storage."""
    path = f"/storage/{storage_id}"
    granted = pve.access.permissions.get(path=path) or {}
    if not (granted.get(path) or {}).get(privilege):
        raise PublicError(f"Depl0y's Proxmox account may not write to storage {storage_id} "
                          f"(it needs {privilege}).", 403)


def _plan(pve, host, req: ConvertDiskRequest) -> ConversionPlan:
    source = SourceVolume.parse(req.source_volid)
    name = req.filename
    address, jump = _node_address(pve, host, req.node)
    source_contents, source_root, source_dirs = _file_storage(pve, req.node, source.storage)
    target_contents, target_root, target_dirs = _file_storage(pve, req.node, req.target_storage)

    source_file = None
    if source.content not in source_contents:
        raise PublicError(f"Storage {source.storage} does not hold {source.content} content.")
    if source.extension in _UNLISTED:
        source_file = posixpath.join(_content_dir(source_dirs, source.content), source.folder, source.name)
    else:
        listed = pve.nodes(req.node).storage(source.storage).content.get(content=source.content) or []
        if source.volid not in {v.get("volid") for v in listed}:
            raise PublicError("The source disk was not found in that storage.", 404)

    target_volid = target_dir = None
    if "import" in target_contents:
        target_volid = f"{req.target_storage}:import/{name}"
        _require_write_permission(pve, req.target_storage, "Datastore.AllocateTemplate")
        existing = pve.nodes(req.node).storage(req.target_storage).content.get(content="import") or []
        if target_volid in {v.get("volid") for v in existing}:
            raise PublicError(ERRORS["target_exists"], 409)
    elif "images" in target_contents:
        target_dir = _content_dir(target_dirs, "images")
        _require_write_permission(pve, req.target_storage, "Datastore.AllocateSpace")
    else:
        raise PublicError(f"Storage {req.target_storage} must allow Import or Disk image content.")

    return ConversionPlan(host.id, req.node, address, jump, source, source_root, source_file,
                          req.target_storage, target_root, target_dir, target_volid, name, req.target_format)


def plan_conversion(pve, host, req: ConvertDiskRequest) -> ConversionPlan:
    try:
        return _plan(pve, host, req)
    except PublicError:
        raise
    except Exception as exc:
        raise api_error(502, "Could not check the storage in Proxmox", exc) from exc


# ── Execution ───────────────────────────────────────────────────────────────────

def remote_command(plan: ConversionPlan, job_id: str, timeout: int = CONVERT_TIMEOUT) -> str:
    """The command line for the node's shell: a fixed program and separately quoted arguments."""
    args = ["/usr/bin/python3", "-I", "-c", _SCRIPT.read_text(encoding="utf-8"),
            f"--job={job_id}", f"--timeout={int(timeout)}",
            f"--source-root={plan.source_root}",
            f"--source-file={plan.source_file}" if plan.source_file else f"--source-volid={plan.source.volid}",
            f"--source-format={plan.source.format}",
            f"--target-root={plan.target_root}",
            f"--target-volid={plan.target_volid}" if plan.target_volid else f"--target-dir={plan.target_dir}",
            f"--target-name={plan.target_name}", f"--target-format={plan.target_format}"]
    return shlex.join(args)


def _ssh_argv(address: str, jump: Optional[str]) -> List[str]:
    """ssh to the node with its host key verified; through `jump` if port 22 does not answer."""
    from app.services.hazfs import _ssh_port_open
    from app.services.ssh_trust import openssh_options, proxy_command_options
    argv = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
            "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4",
            *openssh_options(address, scan_via=jump)]
    if jump and not _ssh_port_open(address):
        argv += proxy_command_options(jump)
    return [*argv, f"root@{address}"]


@dataclass
class ConversionJob:
    plan: ConversionPlan
    user_id: Optional[int]
    audit: Dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    status: str = "queued"         # queued | converting | completed | error | cancelled
    progress: int = 0
    error_code: Optional[str] = None
    started: float = field(default_factory=time.monotonic)
    cancel: threading.Event = field(default_factory=threading.Event)
    process: Optional[subprocess.Popen] = None

    @property
    def active(self) -> bool:
        return self.status in ("queued", "converting")

    def public(self) -> dict:
        plan = self.plan
        if self.status == "completed":
            message = "Conversion complete."
        elif self.error_code:
            message = ERRORS[self.error_code]
        else:
            message = f"Converting to {plan.target_format} on {plan.node}..."
        note = message
        if self.status == "completed":
            note += (f" The new disk is {plan.target_volid}." if plan.target_volid else
                     f" {plan.target_name} is in the disk image folder of {plan.target_storage}. Turn on Import "
                     "content for that storage in Proxmox to use converted disks from Depl0y.")
        return {
            "job_id": self.id, "status": self.status, "progress": self.progress, "status_message": message,
            "error": ERRORS[self.error_code] if self.error_code else None, "success": self.error_code is None,
            "note": note, "node": plan.node, "source_volid": plan.source.volid,
            "target_storage": plan.target_storage, "target_format": plan.target_format,
            "target_filename": plan.target_name, "target_volid": plan.target_volid,
        }


_lock = threading.Lock()
_jobs: Dict[str, ConversionJob] = {}
_starts: Dict[int, List[float]] = {}


def check_start_rate(user_id: int) -> None:
    now = time.monotonic()
    with _lock:
        recent = [t for t in _starts.get(user_id, []) if now - t < START_WINDOW]
        if len(recent) >= STARTS_PER_WINDOW:
            raise PublicError("Too many conversion requests. Try again in a few minutes.", 429)
        _starts[user_id] = [*recent, now]


def get_job(job_id: str) -> Optional[ConversionJob]:
    with _lock:
        return _jobs.get(job_id)


def _register(job: ConversionJob) -> None:
    plan = job.plan
    with _lock:
        active = [j for j in _jobs.values() if j.active and j.plan.host_id == plan.host_id]
        for other in active:
            if (other.plan.target_storage, other.plan.target_name) == (plan.target_storage, plan.target_name):
                raise PublicError("That conversion is already running.", 409)
        if len(active) >= MAX_ACTIVE_PER_HOST:
            raise PublicError("This host is already running the maximum number of conversions.", 429)
        finished = [i for i, j in _jobs.items() if not j.active]
        for old in finished[:max(0, len(finished) - MAX_FINISHED_JOBS + 1)]:
            del _jobs[old]
        _jobs[job.id] = job


def audit(action: str, *, user_id: Optional[int], host_id: Optional[int], success: bool, details: dict,
          ip_address: Optional[str] = None, duration_ms: Optional[int] = None) -> None:
    from app.api.audit import log_audit_event
    from app.core.database import SessionLocal
    db = SessionLocal()
    try:
        log_audit_event(db, action, user_id=user_id, resource_type="storage", resource_id=host_id,
                        details=details, ip_address=ip_address, success=success, duration_ms=duration_ms)
    finally:
        db.close()


def _audit_job(job: ConversionJob, action: str) -> None:
    plan = job.plan
    audit(action, user_id=job.user_id, host_id=plan.host_id, success=job.error_code is None,
          ip_address=job.audit.get("ip_address"),
          duration_ms=None if job.active else int((time.monotonic() - job.started) * 1000),
          details={"job_id": job.id, "auth": job.audit.get("auth"), "api_key_id": job.audit.get("api_key_id"),
                   "node": plan.node, "source_volid": plan.source.volid, "target_storage": plan.target_storage,
                   "target_filename": plan.target_name, "format": plan.target_format, "status": job.status,
                   "reason": job.error_code})


def start_job(plan: ConversionPlan, user_id: Optional[int], audit_context: Optional[dict] = None) -> ConversionJob:
    job = ConversionJob(plan, user_id, audit_context or {})
    _register(job)
    _audit_job(job, "disk_convert_start")
    threading.Thread(target=_run_job, args=(job,), daemon=True, name=f"disk-convert-{job.id[:8]}").start()
    return job


def cancel_job(job: ConversionJob) -> None:
    """Close the node's lifeline (its stdin): it stops, removes its temporary file and exits."""
    job.cancel.set()
    process = job.process
    if process is not None:
        _close(process.stdin)
        _kill_later(process, 60)


def _close(stream) -> None:
    try:
        stream.close()
    except OSError:
        pass


def _kill_later(process: subprocess.Popen, seconds: float) -> threading.Timer:
    timer = threading.Timer(seconds, process.kill)
    timer.daemon = True
    timer.start()
    return timer


def _run_job(job: ConversionJob) -> None:
    try:
        code = _execute(job)
    except Exception:
        logger.exception("Disk conversion %s could not run", job.id)
        code = "ssh_failed"
    if code and job.cancel.is_set():
        code = "cancelled"
    with _lock:
        job.error_code = code
        job.process = None
        job.progress = job.progress if code else 100
        job.status = "completed" if code is None else "cancelled" if code == "cancelled" else "error"
    logger.info("Disk conversion %s on %s: %s", job.id, log_safe(job.plan.node), code or "completed")
    _audit_job(job, "disk_convert_finish")


def _execute(job: ConversionJob) -> Optional[str]:
    """Run the conversion on the node; return an ERRORS key, or None on success."""
    argv = [*_ssh_argv(job.plan.address, job.plan.jump), remote_command(job.plan, job.id)]
    if job.cancel.is_set():
        return "cancelled"
    with tempfile.TemporaryFile() as stderr:
        # Reviewed (B603): ssh with verified host keys; the one remote argument is remote_command()
        with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,  # noqa: S603  # nosec B603
                              stderr=stderr, text=True, errors="replace") as process:
            job.process, job.status = process, "converting"
            if job.cancel.is_set():        # cancelled between the check above and here
                _close(process.stdin)
            # The node stops itself at CONVERT_TIMEOUT; this covers one that hangs.
            watchdog = _kill_later(process, CONVERT_TIMEOUT + 120)
            try:
                code = _follow(job, process.stdout)
                process.wait(timeout=60)
            finally:
                watchdog.cancel()
                process.kill()             # no effect once it has exited
        if code is not None:
            stderr.seek(0)
            logger.warning("Disk conversion %s failed (%s, exit %s): %s", job.id, code, process.returncode,
                           log_safe(clean_text(stderr.read(4000).decode("utf-8", "replace"), 1000)))
    return code


def _follow(job: ConversionJob, stdout) -> Optional[str]:
    """Read the node's JSON events up to the final one."""
    while line := stdout.readline(4096):
        try:
            event = json.loads(line)
            kind = event["event"]
            if kind == "progress":
                job.progress = max(job.progress, min(99, int(event["percent"])))
            elif kind == "done":
                return None
            elif kind == "error":
                return event["code"] if event["code"] in ERRORS else "convert_failed"
        except (ValueError, KeyError, TypeError):
            continue                       # login banners and other noise
    return "ssh_failed"

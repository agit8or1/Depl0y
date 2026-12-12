"""Install pending package updates on Proxmox VE nodes and PBS servers over SSH.

Neither Proxmox VE nor PBS has an API call that installs updates: their
``/nodes/{node}/apt`` trees only list, refresh and show changelogs (a POST to
``.../apt/upgrade`` answers 501). The web GUI opens a shell and runs
``apt-get dist-upgrade``. Depl0y does the same over SSH:

* PVE nodes: as root with depl0y's SSH key through ``hazfs.run_on_node``
  (host keys pinned, falls back to the API node as a jump host).
* PBS servers: with the stored username + password through
  ``ssh_hw.get_ssh_client`` (host keys pinned); root only.

An upgrade can take many minutes, so it runs in a background thread as an
in-memory job. The job id is returned in the ``upid`` field the frontend
already polls, with the prefix ``depl0y-apt:`` so status routes can tell it
from a Proxmox UPID and answer it from here (``job_task_status`` /
``job_task_log`` give a Proxmox-like shape). The upgrade never reboots.
"""
from __future__ import annotations

import logging
import re
import shlex
import threading
import time
import uuid
from collections import deque
from typing import Any, Callable, Dict, List, Optional

from app.services.hazfs import run_on_node
from app.core.errors import PublicError
from app.services.host_ssh import ssh_address

logger = logging.getLogger(__name__)

JOB_PREFIX = "depl0y-apt:"
UPGRADE_TIMEOUT = 3600          # seconds; a large dist-upgrade with a new kernel can take a while
MAX_LOG_LINES = 500
MAX_LINE_LEN = 1000
MAX_FINISHED_JOBS = 100
MAX_PACKAGES = 500
EXIT_MARKER = "depl0y-apt-exit:"

# Debian policy: lowercase letters, digits, '+', '-', '.'; at least two characters,
# starting with an alphanumeric. An optional ':arch' qualifier is allowed.
_PKG_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]{1,127}(:[a-z0-9][a-z0-9-]{0,31})?$")
_EXIT_RE = re.compile(r"^" + re.escape(EXIT_MARKER) + r"(\d+)\s*$")

_APT_OPTS = ("-y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold "
             "-o DPkg::Lock::Timeout=120")
_ENV = "export DEBIAN_FRONTEND=noninteractive APT_LISTCHANGES_FRONTEND=none; "


class UpgradeError(PublicError):
    """A refusal the caller should report to the user; `status_code` is the HTTP status."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message, status_code)


# ── Command building ─────────────────────────────────────────────────────────

def normalize_packages(raw: Any) -> Optional[List[str]]:
    """Return a validated package list, or None for "upgrade everything".

    Anything that is not a non-empty list means "all"; a list containing an
    invalid name is refused (UpgradeError 400) rather than silently dropped.
    """
    if not isinstance(raw, list) or not raw:
        return None
    if len(raw) > MAX_PACKAGES:
        raise UpgradeError(f"Too many packages ({len(raw)}); at most {MAX_PACKAGES} per apply.")
    out: List[str] = []
    for item in raw:
        name = item.strip() if isinstance(item, str) else ""
        if not _PKG_RE.fullmatch(name):
            raise UpgradeError(f"Invalid package name: {str(item)[:80]!r}")
        if name not in out:
            out.append(name)
    return out


def build_command(packages: Optional[List[str]] = None) -> str:
    """The shell command run on the host. It always exits 0 and prints the apt exit code last."""
    if packages:
        for p in packages:  # defence in depth: never trust the caller validated
            if not _PKG_RE.fullmatch(p):
                raise UpgradeError(f"Invalid package name: {p[:80]!r}")
        action = "install --only-upgrade " + " ".join(shlex.quote(p) for p in packages)
    else:
        action = "dist-upgrade"
    return (f"{_ENV}{{ apt-get update && apt-get {_APT_OPTS} {action}; }} 2>&1; "
            f"echo \"{EXIT_MARKER}$?\"")


# ── Job store ────────────────────────────────────────────────────────────────

ALREADY_RUNNING_MSG = "Updates are already being installed on this host; wait for that run to finish."

_lock = threading.Lock()
_jobs: Dict[str, Dict[str, Any]] = {}
_active: Dict[str, str] = {}             # target key -> running job id
_done: Dict[str, threading.Event] = {}


def pve_key(host_id: int, node: str) -> str:
    return f"pve:{host_id}:{node}"


def pbs_key(server_id: int) -> str:
    return f"pbs:{server_id}"


def check_not_running(key: str) -> None:
    """Raise UpgradeError 409 if an upgrade already runs for `key`."""
    with _lock:
        running = _active.get(key)
        if running and _jobs.get(running, {}).get("status") == "running":
            raise UpgradeError(ALREADY_RUNNING_MSG, status_code=409)


def is_job_id(upid: Optional[str]) -> bool:
    return bool(upid) and str(upid).startswith(JOB_PREFIX)


def _public(job: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in job.items() if k != "lines"}
    out["output"] = list(job["lines"])
    return out


def get_job(job_id: str) -> Optional[Dict[str, Any]]:
    with _lock:
        job = _jobs.get(job_id)
        return _public(job) if job else None


def wait(job_id: str, timeout: float = 10.0) -> bool:
    """Block until the job finishes (used by tests)."""
    ev = _done.get(job_id)
    return ev.wait(timeout) if ev else True


def _append(job_id: str, text: str) -> None:
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return
        for line in text.splitlines():
            job["lines"].append(line.rstrip("\r")[:MAX_LINE_LEN])


def _prune_locked() -> None:
    finished = [j for j in _jobs.values() if j["status"] != "running"]
    if len(finished) <= MAX_FINISHED_JOBS:
        return
    finished.sort(key=lambda j: j["finished"] or 0)
    for j in finished[: len(finished) - MAX_FINISHED_JOBS]:
        _jobs.pop(j["id"], None)
        _done.pop(j["id"], None)


def _start(key: str, meta: Dict[str, Any], packages: Optional[List[str]],
           runner: Callable[[str, Callable[[str], None]], None],
           tracker: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Create the job (409 if one already runs for `key`) and start its thread."""
    command = build_command(packages)
    job_id = JOB_PREFIX + uuid.uuid4().hex
    with _lock:
        running = _active.get(key)
        if running and _jobs.get(running, {}).get("status") == "running":
            raise UpgradeError(ALREADY_RUNNING_MSG, status_code=409)
        job = {"id": job_id, "key": key, "packages": packages, "status": "running",
               "started": time.time(), "finished": None, "exit_code": None, "error": None,
               "lines": deque(maxlen=MAX_LOG_LINES), **meta}
        _jobs[job_id] = job
        _active[key] = job_id
        _done[job_id] = threading.Event()
        snapshot = _public(job)
    if tracker:
        try:
            from app.services.task_tracker import task_tracker
            task_tracker.register(job_id, tracker["host_id"], tracker["node"], tracker["description"],
                                  user_id=tracker.get("user_id"), task_type="aptupgrade")
        except Exception as exc:  # noqa: BLE001 - the running-tasks bar is cosmetic
            logger.debug("task_tracker register failed for %s (non-fatal): %s", job_id, exc)
    threading.Thread(target=_run, args=(job_id, command, runner), daemon=True,
                     name=f"apt-upgrade-{key}").start()
    return snapshot


def _run(job_id: str, command: str, runner) -> None:
    status, exit_code, error = "failed", None, None
    try:
        runner(command, lambda text: _append(job_id, text))
        with _lock:
            lines = list(_jobs[job_id]["lines"])
        for line in reversed(lines):
            m = _EXIT_RE.match(line.strip())
            if m:
                exit_code = int(m.group(1))
                break
        if exit_code == 0:
            status = "ok"
        elif exit_code is None:
            error = "the command ended without reporting an exit status (connection lost?)"
        else:
            error = f"apt-get exited with code {exit_code}"
    except Exception as exc:  # noqa: BLE001 - every failure ends up in the job
        error = f"SSH command failed: {str(exc)[-500:]}"
        _append(job_id, error)
    with _lock:
        job = _jobs[job_id]
        job.update(status=status, exit_code=exit_code, error=error, finished=time.time())
        if _active.get(job["key"]) == job_id:
            _active.pop(job["key"], None)
        _prune_locked()
        ev = _done.get(job_id)
    logger.info("apt upgrade %s on %s finished: %s%s", job_id, job["key"], status,
                f" ({error})" if error else "")
    try:
        from app.services.task_tracker import task_tracker
        task_tracker.update_status(job_id, "stopped", "OK" if status == "ok" else error)
    except Exception as exc:  # noqa: BLE001
        logger.debug("task_tracker update failed for %s: %s", job_id, exc)
    if ev:
        ev.set()


# ── Proxmox-like status/log views ────────────────────────────────────────────

def job_task_status(job: Dict[str, Any]) -> Dict[str, Any]:
    running = job["status"] == "running"
    out = {
        "upid": job["id"],
        "type": "aptupgrade",
        "node": job.get("node"),
        "status": "running" if running else "stopped",
        "starttime": int(job["started"]),
        "log": job["output"][-50:],
    }
    if not running:
        out["exitstatus"] = "OK" if job["status"] == "ok" else (job["error"] or "failed")
        out["endtime"] = int(job["finished"] or time.time())
    return out


def job_task_log(job: Dict[str, Any], start: int = 0, limit: int = 500) -> List[Dict[str, Any]]:
    lines = job["output"]
    return [{"n": i + 1, "t": t} for i, t in enumerate(lines)][max(start, 0):max(start, 0) + max(limit, 0)]


def find_job(job_id: str, *, host_id: Optional[int] = None, node: Optional[str] = None,
             server_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """Return the job only if it belongs to the given PVE node / PBS server."""
    job = get_job(job_id)
    if not job:
        return None
    if server_id is not None:
        return job if job.get("kind") == "pbs" and job.get("server_id") == server_id else None
    if job.get("kind") != "pve" or job.get("host_id") != host_id:
        return None
    if node is not None and job.get("node") != node:
        return None
    return job


# ── PVE ──────────────────────────────────────────────────────────────────────

def _describe(packages: Optional[List[str]], where: str) -> str:
    return (f"APT upgrade {len(packages)} package(s) on {where}" if packages
            else f"APT upgrade all packages on {where}")


def start_pve_upgrade(pve, host, node: str, packages: Optional[List[str]] = None,
                      user_id: Optional[int] = None) -> Dict[str, Any]:
    """Start an upgrade on PVE node `node` of `host`. `pve` is the proxmoxer client.

    Raises UpgradeError (404 unknown node, 409 offline / already running) or the
    proxmoxer exception when the cluster status cannot be read.
    """
    entries = pve.cluster.status.get() or []
    nodes = [x for x in entries if x.get("type") == "node"]
    entry = next((x for x in nodes if x.get("name") == node), None)
    if entry is None:
        raise UpgradeError(f"Node {node} is not part of this Proxmox host's cluster", status_code=404)
    if "online" in entry and not entry.get("online"):
        raise UpgradeError(f"Node {node} is offline", status_code=409)
    jump = ssh_address(host)
    ip = entry.get("ip") or (jump if entry.get("local") or len(nodes) == 1 else None)
    if not ip:
        raise UpgradeError(f"Cannot find the address of node {node}", status_code=502)

    def runner(command: str, emit: Callable[[str], None]) -> None:
        emit(f"Running apt-get on {node} ({ip}) over SSH; output appears when it finishes.")
        emit(run_on_node(ip, command, timeout=UPGRADE_TIMEOUT, jump=jump, once=True))

    return _start(pve_key(host.id, node),
                  {"kind": "pve", "host_id": host.id, "node": node, "address": ip},
                  packages, runner,
                  {"host_id": host.id, "node": node, "description": _describe(packages, node),
                   "user_id": user_id})


# ── PBS ──────────────────────────────────────────────────────────────────────

PBS_NO_API_MSG = ("Proxmox Backup Server has no API to install updates. Depl0y installs them over SSH "
                  "as root, which needs the server's root username and password saved in depl0y; "
                  "otherwise run 'apt-get dist-upgrade' on the server itself.")


def pbs_ssh_credentials(server):
    """(user, password) for SSH to a PBS server, or raise UpgradeError 400."""
    if not server.username or not server.password:
        raise UpgradeError(PBS_NO_API_MSG)
    user = server.username.split("@", 1)[0]
    if user != "root":
        raise UpgradeError(f"Installing updates needs root over SSH, but this PBS server's saved user is "
                           f"'{server.username}'. Save root credentials for it, or run "
                           f"'apt-get dist-upgrade' on the server itself.")
    from app.core.security import decrypt_data
    try:
        password = decrypt_data(server.password)
    except Exception:  # noqa: BLE001 - same fallback as time_sync: a value stored before encryption
        password = server.password
    return user, password


def start_pbs_upgrade(server, packages: Optional[List[str]] = None,
                      user_id: Optional[int] = None) -> Dict[str, Any]:
    user, password = pbs_ssh_credentials(server)
    hostname = server.hostname

    def runner(command: str, emit: Callable[[str], None]) -> None:
        from app.services.ssh_hw import get_ssh_client
        client = get_ssh_client(hostname, user, password)
        try:
            _, stdout, _ = client.exec_command(command, timeout=UPGRADE_TIMEOUT)
            deadline = time.time() + UPGRADE_TIMEOUT
            for line in iter(stdout.readline, ""):
                emit(line)
                if time.time() > deadline:
                    raise TimeoutError(f"apt-get still running after {UPGRADE_TIMEOUT}s")
            stdout.channel.recv_exit_status()
        finally:
            client.close()

    return _start(pbs_key(server.id),
                  {"kind": "pbs", "server_id": server.id, "node": f"pbs:{server.name}", "address": hostname},
                  packages, runner,
                  {"host_id": -server.id, "node": f"pbs:{server.name}",
                   "description": "PBS " + _describe(packages, server.name), "user_id": user_id})

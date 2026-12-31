"""Ceph lifecycle helpers: input validation and the safety checks that run
before Depl0y asks Proxmox to create or destroy a Ceph daemon or disk.

Everything here is pure (no I/O) so it can be tested without a cluster. The
API layer (app.api.node) fetches the current state from Proxmox and passes it
in; each ``*_problem`` function returns ``None`` when the action is safe, or a
sentence explaining why it was refused.

Data shapes are those of the Proxmox VE API:
  GET nodes/{node}/ceph/osd    {"root": {"children": [host, ...]}, "flags": ...}
                               host = {"type": "host", "name", "children": [osd, ...]}
                               osd  = {"type": "osd", "id", "name": "osd.N", "status": "up"|"down", "in": 0|1, "host"}
  GET nodes/{node}/ceph/mon    [{"name", "host", "addr", "rank", "quorum": 0|1, ...}]
  GET nodes/{node}/ceph/mgr    [{"name", "host", "state": "active"|"standby"|"unknown"}]
  GET nodes/{node}/ceph/mds    [{"name", "host", "state": "up:active"|"up:standby"|...}]
  GET nodes/{node}/ceph/fs     [{"name", "metadata_pool", "data_pool"}]
  GET nodes/{node}/disks/list  [{"devpath", "size", "type", "used"?, "osdid": -1|N, "osdid-list"?, ...}]
"""
import ipaddress
import re
from typing import Optional

# Ceph daemon ids, CephFS names (PVE "pve-configid"-like).
NAME_RE = re.compile(r"^[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?\Z")
DEVPATH_RE = re.compile(r"^/dev/[A-Za-z0-9][A-Za-z0-9/_\-.:]*\Z")
DEVICE_CLASS_RE = re.compile(r"^[A-Za-z0-9_\-]{1,32}\Z")

# `pveceph install` is a CLI-only command (see FEATURES.md / CephManager.vue).
CEPH_RELEASES = ("squid", "reef")
CEPH_REPOSITORIES = ("no-subscription", "enterprise", "test")


def install_command(version: str = "squid", repository: str = "no-subscription") -> str:
    if version not in CEPH_RELEASES:
        raise ValueError(f"version must be one of {', '.join(CEPH_RELEASES)}")
    if repository not in CEPH_REPOSITORIES:
        raise ValueError(f"repository must be one of {', '.join(CEPH_REPOSITORIES)}")
    return f"pveceph install --repository {repository} --version {version}"


def valid_name(value) -> bool:
    return isinstance(value, str) and bool(NAME_RE.match(value))


def valid_network(value) -> bool:
    try:
        ipaddress.ip_network(str(value), strict=False)
    except ValueError:
        return False
    return "/" in str(value)


# ── Setup state ─────────────────────────────────────────────────────────────

def classify_status_error(message: str) -> str:
    """Map the error Proxmox returns from GET ceph/status to a setup state."""
    m = (message or "").lower()
    if "not installed" in m:
        return "not_installed"
    if "not initialized" in m or "not initialised" in m or "not fully configured" in m:
        return "not_initialised"
    if "rados_connect" in m or "got timeout" in m or "no monitor" in m:
        return "no_monitor"
    return "unknown"


# ── OSD tree ────────────────────────────────────────────────────────────────

def flatten_osd_tree(tree) -> list:
    """Every OSD in a ceph/osd answer, with its host filled in."""
    out = []

    def walk(node, host=None):
        if not isinstance(node, dict):
            return
        if node.get("type") == "host":
            host = node.get("name") or host
        if node.get("type") == "osd":
            osd = dict(node)
            osd.setdefault("host", host)
            out.append(osd)
        for child in node.get("children") or []:
            walk(child, host)

    if isinstance(tree, dict):
        walk(tree.get("root") or tree)
    elif isinstance(tree, list):
        for n in tree:
            walk(n)
    return out


def _osd_id(osd) -> Optional[int]:
    if osd.get("id") is not None:
        try:
            return int(osd["id"])
        except (TypeError, ValueError):
            return None
    name = str(osd.get("name") or "")
    if name.startswith("osd."):
        try:
            return int(name[4:])
        except ValueError:
            return None
    return None


def find_osd(tree, osdid: int) -> Optional[dict]:
    return next((o for o in flatten_osd_tree(tree) if _osd_id(o) == osdid), None)


def _truthy(v) -> bool:
    return v in (1, True, "1", "true", "yes")


def osd_is_up(osd) -> bool:
    return osd.get("status") == "up" or _truthy(osd.get("up"))


def osd_is_in(osd) -> bool:
    return _truthy(osd.get("in"))


def osd_destroy_problem(tree, osdid: int, node: str) -> Optional[str]:
    osd = find_osd(tree, osdid)
    if osd is None:
        return f"osd.{osdid} is not in the OSD tree."
    host = osd.get("host")
    if host and host != node:
        return (f"osd.{osdid} lives on node {host}, not {node}. Destroying an OSD wipes its local disk, "
                f"so it must be run on {host}: select that node and try again.")
    if osd_is_in(osd):
        return (f"osd.{osdid} is still IN. Mark it OUT first and wait until Ceph has moved its data "
                f"elsewhere (all placement groups active+clean), then stop it and destroy it.")
    if osd_is_up(osd):
        return (f"osd.{osdid} is still UP (its daemon is running). Stop the OSD once its data has been "
                f"migrated off, then destroy it.")
    return None


def osd_stop_problem(tree, osdid: int, node: str) -> Optional[str]:
    osd = find_osd(tree, osdid)
    if osd is None:
        return f"osd.{osdid} is not in the OSD tree."
    host = osd.get("host")
    if host and host != node:
        return f"osd.{osdid} runs on node {host}, not {node}: select that node to start or stop it."
    return None


# ── Disks ───────────────────────────────────────────────────────────────────

_OS_DISK_MARKERS = ("bios boot", "efi", "mounted", "partitions")


def classify_disk(disk: dict) -> dict:
    """The disk with `eligible` (may become a new OSD) and, if not, `reason`."""
    d = dict(disk)
    used = str(d.get("used") or "").strip()
    osd_ids = []
    for i in d.get("osdid-list") or []:
        try:
            if int(i) >= 0 and int(i) not in osd_ids:
                osd_ids.append(int(i))
        except (TypeError, ValueError):
            continue
    try:
        osdid = int(d.get("osdid", -1))
    except (TypeError, ValueError):
        osdid = -1
    if osdid >= 0 and osdid not in osd_ids:
        osd_ids.append(osdid)
    d["os_disk"] = any(m in used.lower() for m in _OS_DISK_MARKERS)
    d["ceph_osds"] = osd_ids
    if osd_ids:
        d["eligible"], d["reason"] = False, "Already used by " + ", ".join(f"osd.{i}" for i in osd_ids)
    elif d["os_disk"]:
        d["eligible"], d["reason"] = False, f"Holds the operating system or a mounted filesystem ({used})"
    elif used:
        d["eligible"], d["reason"] = False, f"In use ({used})"
    elif not DEVPATH_RE.match(str(d.get("devpath") or "")):
        d["eligible"], d["reason"] = False, "Unrecognised device path"
    else:
        d["eligible"], d["reason"] = True, None
    return d


def classify_disks(disks) -> list:
    return [classify_disk(x) for x in (disks or []) if isinstance(x, dict)]


def osd_create_problem(disks, dev: str, db_dev: Optional[str] = None,
                       wal_dev: Optional[str] = None) -> Optional[str]:
    by_path = {d.get("devpath"): d for d in classify_disks(disks)}
    target = by_path.get(dev)
    if target is None:
        return f"{dev} is not a disk on this node."
    if not target["eligible"]:
        return f"{dev} cannot become an OSD: {target['reason']}. Only unused disks are allowed."
    for label, extra in (("DB", db_dev), ("WAL", wal_dev)):
        if not extra:
            continue
        if extra == dev:
            return f"The {label} device must be a different disk from the OSD disk."
        d = by_path.get(extra)
        if d is None:
            return f"{label} device {extra} is not a disk on this node."
        # A DB/WAL disk may be shared by several OSDs (Proxmox adds a new LV
        # to it), so it may already hold Ceph volumes, but never the OS.
        if not d["eligible"] and not d["ceph_osds"]:
            return f"{label} device {extra} cannot be used: {d['reason']}."
    return None


# ── Monitors / managers / metadata servers ──────────────────────────────────

def mon_removal_problem(mons, monid: str, node: str) -> Optional[str]:
    mons = [m for m in (mons or []) if isinstance(m, dict)]
    target = next((m for m in mons if m.get("name") == monid), None)
    if target is None:
        return f"Monitor {monid} does not exist."
    if len(mons) <= 1:
        return ("This is the last Ceph monitor. Without a monitor the cluster has no map and every "
                "pool becomes unreachable; add another monitor first.")
    host = target.get("host")
    if host and host != node:
        return f"Monitor {monid} runs on node {host}, not {node}: select that node to remove it."
    remaining = len(mons) - 1
    needed = remaining // 2 + 1
    in_quorum = sum(1 for m in mons if m is not target and _truthy(m.get("quorum")))
    if in_quorum < needed:
        return (f"Removing monitor {monid} would break quorum: {in_quorum} of the remaining {remaining} "
                f"monitors are in quorum and {needed} are required. Bring the other monitors back into "
                f"quorum first.")
    return None


def mgr_removal_problem(mgrs, mgrid: str, node: str) -> Optional[str]:
    mgrs = [m for m in (mgrs or []) if isinstance(m, dict)]
    target = next((m for m in mgrs if m.get("name") == mgrid), None)
    if target is None:
        return f"Manager {mgrid} does not exist."
    host = target.get("host")
    if host and host != node:
        return f"Manager {mgrid} runs on node {host}, not {node}: select that node to remove it."
    if len(mgrs) <= 1:
        return ("This is the last Ceph manager. Without one, cluster status, usage statistics and the "
                "PG autoscaler stop working; add another manager first.")
    return None


def mds_removal_problem(mdss, filesystems, name: str, node: str) -> Optional[str]:
    mdss = [m for m in (mdss or []) if isinstance(m, dict)]
    target = next((m for m in mdss if m.get("name") == name), None)
    if target is None:
        return f"Metadata server {name} does not exist."
    host = target.get("host")
    if host and host != node:
        return f"Metadata server {name} runs on node {host}, not {node}: select that node to remove it."
    if filesystems and len(mdss) <= 1:
        fs_names = ", ".join(str(f.get("name")) for f in filesystems if isinstance(f, dict))
        return (f"This is the last metadata server and CephFS ({fs_names}) still exists: removing it would "
                f"make the filesystem unavailable. Add another MDS first, or destroy the filesystem.")
    return None


def fs_create_problem(mdss, filesystems, name: str) -> Optional[str]:
    if any(isinstance(f, dict) and f.get("name") == name for f in (filesystems or [])):
        return f"A CephFS named {name} already exists."
    if not [m for m in (mdss or []) if isinstance(m, dict)]:
        return "CephFS needs a metadata server (MDS). Create one first."
    return None

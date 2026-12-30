"""Which Proxmox options an operator may pass through Depl0y's free-form routes.

Depl0y signs in to Proxmox with one powerful account, so Proxmox cannot tell an operator from
an administrator and its own restrictions (some options are for root only) do not protect the
node. These lists do. Operators manage guests; options that reach the node itself are for
administrators: extra QEMU arguments, hook scripts, host devices, host folders, backup
scripts and backup retention.

Lists name what is allowed. An option Proxmox adds later is refused for operators until it is
reviewed here; administrators can use it at once.
"""
import re
from typing import Any, Callable, Dict, Mapping, Optional

from app.core.errors import PublicError
from app.core.identifiers import check_storage_id
from app.models import UserRole

Check = Callable[[str, str], None]


def _refuse(option: str) -> None:
    raise PublicError(f"Only an administrator can set '{option}'", 403)


def _invalid(option: str, why: str) -> None:
    raise PublicError(f"'{option}': {why}", 422)


# ── value checks ────────────────────────────────────────────────────────────

_DRIVE_OPTIONS = frozenset("""
    aio backup bps bps_rd bps_wr cache detect_zeroes discard efitype file format import-from iops iops_max iops_rd
    iops_wr iothread mbps mbps_max mbps_rd mbps_wr media model ms-cert pre-enrolled-keys product queues replicate
    rerror ro serial size snapshot ssd vendor version werror wwn""".split())
_MOUNT_OPTIONS = frozenset("acl backup mountoptions mp quota replicate ro size volume".split())
_RNG_SOURCES = {"/dev/urandom", "/dev/random", "/dev/hwrng"}


def _parts(value: str) -> list:
    """[(name or None, value)] of a comma-separated option string."""
    result = []
    for part in value.split(","):
        name, equals, rest = part.partition("=")
        result.append((name, rest) if equals else (None, part))
    return result


def _check_volume(option: str, value: str) -> None:
    """A volume on a Proxmox storage; never a path or a device of the node."""
    if value == "none":
        return
    storage, colon, rest = value.partition(":")
    try:
        check_storage_id(storage)
    except ValueError:
        colon = ""
    if not colon or not rest or rest.startswith("/") or ".." in rest.split("/") or not rest.isprintable():
        _refuse(f"{option} to a path or device of the node")


def _volume_option(options: frozenset, volume_names: tuple) -> Check:
    def check(option: str, value: str) -> None:
        for index, (name, rest) in enumerate(_parts(value)):
            if name is None and index == 0:
                _check_volume(option, rest)
            elif name in volume_names:
                _check_volume(option, rest)
            elif name not in options:
                _refuse(f"{option} with {name or rest}")
    return check


_drive = _volume_option(_DRIVE_OPTIONS, ("file", "import-from"))
_mount = _volume_option(_MOUNT_OPTIONS, ("volume",))


def _only(*values: str) -> Check:
    def check(option: str, value: str) -> None:
        if value not in values:
            _refuse(f"{option}={value[:40]}")
    return check


def _usb(option: str, value: str) -> None:
    if not re.fullmatch(r"(?:host=)?spice(?:,usb3=[01])?", value):
        _refuse(f"{option} to a device of the node")


def _rng(option: str, value: str) -> None:
    for index, (name, rest) in enumerate(_parts(value)):
        if (name == "source" or (name is None and index == 0)) and rest not in _RNG_SOURCES:
            _refuse(f"{option} to another device")


def _snippets(option: str, value: str) -> None:
    for name, rest in _parts(value):
        if name not in ("user", "network", "meta", "vendor") or ":snippets/" not in rest:
            _invalid(option, "must look like user=storage:snippets/file.yml")
        _check_volume(option, rest)


def _features(option: str, value: str) -> None:
    for name, rest in _parts(value):
        if name not in ("nesting", "keyctl") or rest not in ("0", "1"):
            _refuse(f"the container feature {name or rest}")


def _archive(option: str, value: str) -> None:
    _check_volume(option, value)


def _url(option: str, value: str) -> None:
    if not re.fullmatch(r"https?://[^\s\\]+", value, re.IGNORECASE):
        _invalid(option, "must be an http or https address")


# ── option lists ────────────────────────────────────────────────────────────

def _allow(names: str, **checks: Check) -> Dict[str, Optional[Check]]:
    allowed: Dict[str, Optional[Check]] = dict.fromkeys(names.split())
    allowed.update(checks)
    return allowed


# "scsi#" stands for scsi0, scsi1, …
VM = _allow("""
    name description tags affinity cores sockets vcpus memory balloon shares numa cpu cpulimit cpuunits boot bootdisk bios
    machine ostype vga audio0 scsihw onboot autostart protection acpi kvm tablet freeze reboot agent hotplug startup
    smbios1 spice-enhancements localtime startdate keyboard watchdog vmgenid citype ciuser cipassword ciupgrade sshkeys
    ipconfig# nameserver searchdomain net# numa# migrate_downtime migrate_speed allow-ksm digest delete""",
            **{"scsi#": _drive, "virtio#": _drive, "ide#": _drive, "sata#": _drive, "efidisk0": _drive,
               "tpmstate0": _drive, "serial#": _only("socket"), "usb#": _usb, "rng0": _rng, "cicustom": _snippets})
VM_CREATE = {**VM, **_allow("vmid storage pool start unique force bwlimit live-restore", archive=_archive)}

CONTAINER = _allow("""
    hostname description tags cores cpulimit cpuunits memory swap onboot startup protection nameserver searchdomain
    console tty cmode timezone arch ostype unprivileged net# digest delete""",
                   **{"rootfs": _mount, "mp#": _mount, "features": _features})
CONTAINER_CREATE = {**CONTAINER, **_allow(
    "vmid storage pool start unique force restore bwlimit password ssh-public-keys ignore-unpack-errors",
    ostemplate=_archive)}
CONTAINER_CLONE = _allow("newid hostname description full pool snapname storage target bwlimit")
CONTAINER_RESIZE = _allow("disk size digest")
CONTAINER_SNAPSHOT = _allow("snapname description")

BACKUP = _allow("""
    node vmid all exclude pool storage mode compress zstd pigz protected notes-template mailto mailnotification
    notification-mode bwlimit ionice quiet""")
REPLICATION = _allow("id type target guest schedule rate comment compress disable digest delete")
FIREWALL_RULE = _allow("""
    type action enable source dest proto sport dport comment iface log macro icmp-type pos moveto digest delete""")
FIREWALL_OPTIONS = _allow("""
    enable dhcp ndp radv macfilter ipfilter policy_in policy_out log_level_in log_level_out digest delete""")
DOWNLOAD = _allow("""
    content filename checksum checksum-algorithm verify-certificates compression""", url=_url)

_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}(?:\[[0-9]{1,3}\])?")


def is_admin(user) -> bool:
    return getattr(user, "role", None) == UserRole.ADMIN


def check_options(options: Mapping[str, Any], allowed: Mapping[str, Optional[Check]], user) -> Dict[str, Any]:
    """`options` as keyword arguments for proxmoxer, or PublicError 403/422.

    Everyone's options must be simple values under plausible names. Operators are held to
    `allowed`; its value checks are about what an option reaches, and Proxmox still judges
    whether the value makes sense.
    """
    result = {}
    for name, value in options.items():
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise PublicError("Invalid option name", 422)
        if value is None:
            continue                    # proxmoxer drops these too
        if not isinstance(value, (str, int, float, bool)):
            raise PublicError(f"'{name}' must be a single value", 422)
        result[name] = value
    if is_admin(user):
        return result
    for name, value in result.items():
        check = _lookup(allowed, name)
        if check is not None:
            check(name, str(value))
        if name == "delete":
            for removed in re.split(r"[,; ]+", str(value).strip()):
                if not re.fullmatch(r"unused\d+", removed):
                    _lookup(allowed, removed)
    return result


def _lookup(allowed: Mapping[str, Optional[Check]], name: str) -> Optional[Check]:
    family = name if name in allowed else re.sub(r"\d+$", "#", name)
    if family not in allowed:
        _refuse(name)
    return allowed[family]

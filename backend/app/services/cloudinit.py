"""Cloud-init configuration service"""
import json
from app.core.errors import PublicError
import re
import yaml
from typing import Optional, List, Dict, Any
from urllib.parse import quote
import logging

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# SSH password-authentication enablement
#
# Ubuntu 22.04/24.04 (and Debian 12) cloud images ship
# /etc/ssh/sshd_config.d/60-cloudimg-settings.conf containing
# "PasswordAuthentication no".  /etc/ssh/sshd_config has its
# "Include /etc/ssh/sshd_config.d/*.conf" line at the TOP of the file and sshd
# uses first-directive-wins, so the drop-in always beats anything written into
# the main config.  Editing /etc/ssh/sshd_config alone (what depl0y used to do)
# therefore has no effect on Ubuntu 24.04 and password logins stay disabled.
#
# Fix: strip the auth directives from every drop-in, then write our own drop-in
# that sorts first (00-), and only then touch the main config as a belt-and-
# braces fallback for images without an Include line.
#
# Keep these strings free of "{" / "}" - deployment.py interpolates them into an
# f-string.
# ---------------------------------------------------------------------------
SSH_AUTH_DROPIN = "/etc/ssh/sshd_config.d/00-depl0y-ssh.conf"

SSH_PASSWORD_AUTH_RUNCMD = [
    # 1. Remove conflicting directives from every shipped drop-in
    #    (60-cloudimg-settings.conf, 50-cloud-init.conf, vendor files, ...).
    "sed -ri '/^[[:space:]]*#?[[:space:]]*(PasswordAuthentication|PermitRootLogin|KbdInteractiveAuthentication|ChallengeResponseAuthentication)[[:space:]]/d' /etc/ssh/sshd_config.d/*.conf 2>/dev/null || true",
    # 2. Our own drop-in, sorted first so it wins under first-match-wins.
    "mkdir -p /etc/ssh/sshd_config.d",
    "printf 'PasswordAuthentication yes\\nPubkeyAuthentication yes\\nPermitRootLogin yes\\nKbdInteractiveAuthentication no\\n' > " + SSH_AUTH_DROPIN,
    "chmod 644 " + SSH_AUTH_DROPIN,
    # 3. Fallback for images whose sshd_config has no Include line.
    "sed -ri 's/^[[:space:]]*#?[[:space:]]*PasswordAuthentication[[:space:]].*/PasswordAuthentication yes/' /etc/ssh/sshd_config",
    "sed -ri 's/^[[:space:]]*#?[[:space:]]*PubkeyAuthentication[[:space:]].*/PubkeyAuthentication yes/' /etc/ssh/sshd_config",
    "sed -ri 's/^[[:space:]]*#?[[:space:]]*PermitRootLogin[[:space:]].*/PermitRootLogin yes/' /etc/ssh/sshd_config",
    "grep -q '^PasswordAuthentication yes' /etc/ssh/sshd_config || echo 'PasswordAuthentication yes' >> /etc/ssh/sshd_config",
    # 4. Reload, never restart.  Ubuntu 24.04 is socket-activated: the first connection
    #    starts ssh.service, whose sshd then holds port 22.  Restarting ssh.socket/ssh
    #    while that listener runs orphans it, the socket cannot bind again, and every
    #    later login is reset ("Missing privilege separation directory").  A reload
    #    (SIGHUP) re-reads the config safely in both socket and classic mode; if no
    #    listener runs yet, the next connection reads the new config anyway.
    #    Validate first so a bad edit cannot take SSH down.
    "sshd -t && (systemctl reload ssh 2>/dev/null || systemctl reload sshd 2>/dev/null) || true",
]

# Start SSH only when nothing serves it yet (the socket on Ubuntu 24.04, the service
# elsewhere). Starting ssh.service next to an active ssh.socket fights over port 22.
SSH_ENSURE_RUNNING = (
    "systemctl is-active --quiet ssh.socket || systemctl is-active --quiet ssh || "
    "systemctl is-active --quiet sshd || systemctl enable --now ssh 2>/dev/null || "
    "systemctl enable --now sshd 2>/dev/null || true"
)


SSH_AUTH_DROPIN_CONTENT = (
    "PasswordAuthentication yes\n"
    "PubkeyAuthentication yes\n"
    "PermitRootLogin yes\n"
    "KbdInteractiveAuthentication no\n"
)

# Full upgrade, run as the last base runcmd step (after SSH and the guest agent are up).
# --force-confold keeps our edited sshd_config when openssh-server is upgraded.
UPGRADE_CMD = (
    "if command -v apt-get >/dev/null 2>&1; then DEBIAN_FRONTEND=noninteractive apt-get -y "
    "-o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold dist-upgrade; "
    "elif command -v dnf >/dev/null 2>&1; then dnf -y upgrade; "
    "elif command -v yum >/dev/null 2>&1; then yum -y update; fi || true"
)


# ---------------------------------------------------------------------------
# Per-OS-family provisioning
#
# Every image in the cloud-image catalogue maps to one family.  A family decides
# the provisioning format (cloud-init "#cloud-config" or Flatcar Ignition JSON),
# the package names, how services are enabled (systemd vs OpenRC), and the full-
# upgrade command.  cloud-init's own `packages` module already picks the right
# package manager (apt/dnf/zypper/pacman/apk); what differs is the package names
# and everything depl0y runs itself from `runcmd`.
#
# "debian" (Ubuntu + Debian) and "generic" (custom images of unknown OS) produce
# exactly the user-data depl0y has always produced; Ubuntu 24.04 is the image
# verified in production, and tests/fixtures pins that output byte for byte.
# ---------------------------------------------------------------------------


class UnsupportedOSError(ValueError):
    """The image's OS cannot be provisioned by depl0y's cloud-image deploy."""


class CPUBaselineError(PublicError, UnsupportedOSError):
    """The image needs a newer x86-64 microarchitecture level than the VM's CPU type."""


IGNITION_SPEC_VERSION = "3.3.0"


def _ssh_password_auth_portable(reload_cmd: str) -> List[str]:
    """SSH_PASSWORD_AUTH_RUNCMD for the non-Debian cloud-init families.

    Same drop-in handling, but the main-config edits only run when
    /etc/ssh/sshd_config exists (openSUSE may ship the vendor file under
    /usr/etc only, and creating a one-line /etc/ssh/sshd_config there would
    shadow it), and the reload uses the family's service manager.
    """
    return SSH_PASSWORD_AUTH_RUNCMD[:4] + [
        "if [ -f /etc/ssh/sshd_config ]; then "
        "sed -ri 's/^[[:space:]]*#?[[:space:]]*PasswordAuthentication[[:space:]].*/PasswordAuthentication yes/' /etc/ssh/sshd_config; "
        "sed -ri 's/^[[:space:]]*#?[[:space:]]*PubkeyAuthentication[[:space:]].*/PubkeyAuthentication yes/' /etc/ssh/sshd_config; "
        "sed -ri 's/^[[:space:]]*#?[[:space:]]*PermitRootLogin[[:space:]].*/PermitRootLogin yes/' /etc/ssh/sshd_config; "
        "grep -q '^PasswordAuthentication yes' /etc/ssh/sshd_config || echo 'PasswordAuthentication yes' >> /etc/ssh/sshd_config; "
        "fi",
        # Reload, never restart (see SSH_PASSWORD_AUTH_RUNCMD); validate first.
        f"sshd -t && ({reload_cmd}) || true",
    ]


_SYSTEMD_SSHD_ENSURE = "systemctl is-active --quiet sshd || systemctl enable --now sshd 2>/dev/null || true"
_SYSTEMD_SSHD_RELOAD = "systemctl reload sshd 2>/dev/null"

# Alpine's qemu-guest-agent init script defaults GA_PATH to
# /dev/virtio-ports/org.qemu.guest_agent.0, a symlink mdev does not always
# create.  Point it at the raw vportNpM device when the symlink is missing.
_ALPINE_GA_PATH_FIX = (
    "p=''; for d in /sys/class/virtio-ports/*; do "
    "[ \"$(cat \"$d/name\" 2>/dev/null)\" = org.qemu.guest_agent.0 ] && p=\"/dev/${d##*/}\"; done; "
    "if [ -n \"$p\" ] && [ ! -e /dev/virtio-ports/org.qemu.guest_agent.0 ]; then "
    "sed -i '/^GA_PATH=/d' /etc/conf.d/qemu-guest-agent 2>/dev/null; "
    "echo \"GA_PATH=$p\" >> /etc/conf.d/qemu-guest-agent; fi"
)

OS_FAMILIES: Dict[str, Dict[str, Any]] = {
    # Ubuntu, Debian.  The historical (production) output: do not change.
    "debian": {
        "label": "Debian / Ubuntu (apt, systemd)",
        "format": "cloud-config",
        "init": "systemd",
        "package_manager": "apt",
        "packages": ["qemu-guest-agent", "openssh-server"],
        "groups": "users, admin, sudo",
        "shell": "/bin/bash",
        "agent_runcmd": ["systemctl enable --now qemu-guest-agent"],
        "ssh_ensure": SSH_ENSURE_RUNNING,
        "ssh_auth_runcmd": SSH_PASSWORD_AUTH_RUNCMD,
        "upgrade": UPGRADE_CMD,
    },
    # Rocky, AlmaLinux, CentOS Stream, Fedora (dnf; yum as a fallback).
    "rhel": {
        "label": "RHEL family (dnf, systemd)",
        "format": "cloud-config",
        "init": "systemd",
        "package_manager": "dnf",
        "packages": ["qemu-guest-agent", "openssh-server"],
        "groups": "users, wheel",
        "shell": "/bin/bash",
        "agent_runcmd": ["systemctl enable --now qemu-guest-agent"],
        "ssh_ensure": _SYSTEMD_SSHD_ENSURE,
        "ssh_auth_runcmd": _ssh_password_auth_portable(_SYSTEMD_SSHD_RELOAD),
        "upgrade": "if command -v dnf >/dev/null 2>&1; then dnf -y upgrade; else yum -y update; fi || true",
    },
    # openSUSE Leap / SLES.
    "suse": {
        "label": "openSUSE / SUSE (zypper, systemd)",
        "format": "cloud-config",
        "init": "systemd",
        "package_manager": "zypper",
        "packages": ["qemu-guest-agent", "openssh"],
        "groups": "users, wheel",
        "shell": "/bin/bash",
        "agent_runcmd": ["systemctl enable --now qemu-guest-agent"],
        "ssh_ensure": _SYSTEMD_SSHD_ENSURE,
        "ssh_auth_runcmd": _ssh_password_auth_portable(_SYSTEMD_SSHD_RELOAD),
        "upgrade": "zypper --non-interactive --gpg-auto-import-keys update || true",
    },
    # Arch Linux (official cloud image: cloud-init, sshd enabled, no guest agent).
    "arch": {
        "label": "Arch Linux (pacman, systemd)",
        "format": "cloud-config",
        "init": "systemd",
        "package_manager": "pacman",
        "packages": ["qemu-guest-agent", "openssh", "sudo"],
        "groups": "users, wheel",
        "shell": "/bin/bash",
        # The image can be older than the repos' signing keys; refresh the keyring
        # once, before the packages module runs, or signature checks fail.
        "bootcmd": [["cloud-init-per", "once", "depl0y-arch-keyring", "sh", "-c",
                     "pacman -Sy --noconfirm --needed archlinux-keyring || true"]],
        "agent_runcmd": ["systemctl enable --now qemu-guest-agent"],
        "ssh_ensure": _SYSTEMD_SSHD_ENSURE,
        "ssh_auth_runcmd": _ssh_password_auth_portable(_SYSTEMD_SSHD_RELOAD),
        "upgrade": "pacman -Syu --noconfirm || true",
    },
    # Alpine (the nocloud "-cloudinit-" image: cloud-init, OpenRC, busybox, no bash).
    "alpine": {
        "label": "Alpine Linux (apk, OpenRC)",
        "format": "cloud-config",
        "init": "openrc",
        "package_manager": "apk",
        "packages": ["qemu-guest-agent", "openssh", "sudo"],
        "groups": "users, wheel",
        "shell": "/bin/sh",
        "agent_runcmd": [
            _ALPINE_GA_PATH_FIX,
            "rc-update add qemu-guest-agent default",
            "rc-service qemu-guest-agent restart || rc-service qemu-guest-agent start || true",
        ],
        "ssh_ensure": "rc-update add sshd default; rc-service sshd status >/dev/null 2>&1 || rc-service sshd start || true",
        "ssh_auth_runcmd": _ssh_password_auth_portable("rc-service sshd reload"),
        "upgrade": "(apk update && apk upgrade) || true",
    },
    # Flatcar Container Linux: Ignition, not cloud-init.  See build_flatcar_ignition().
    "flatcar": {
        "label": "Flatcar Container Linux (Ignition)",
        "format": "ignition",
        "init": "systemd",
        "package_manager": None,
    },
}
# Custom images whose OS depl0y cannot identify keep the historical generic output.
OS_FAMILIES["generic"] = dict(OS_FAMILIES["debian"], label="Unknown Linux (generic cloud-init)")

# CloudImage.os_type -> family.  The catalogue in frontend/src/views/Images.vue and
# CloudImages.vue must only use these values (tests/test_cloud_image_os_families.py).
OS_TYPE_FAMILY: Dict[str, str] = {
    "ubuntu": "debian",
    "debian": "debian",
    "rocky": "rhel",
    "alma": "rhel",
    "almalinux": "rhel",
    "centos": "rhel",
    "fedora": "rhel",
    "rhel": "rhel",
    "oracle": "rhel",
    "opensuse": "suse",
    "suse": "suse",
    "sles": "suse",
    "arch": "arch",
    "archlinux": "arch",
    "alpine": "alpine",
    "flatcar": "flatcar",
}

UNSUPPORTED_OS_TYPES: Dict[str, str] = {
    "freebsd": (
        "FreeBSD cloud images are not supported by the cloud-image deploy (it relies on "
        "Linux cloud-init). Deploy FreeBSD from its ISO instead."
    ),
}

# Used when os_type is "other"/unknown (rows created before the catalogue carried
# precise os_type values, or custom images): match the image name and filename.
_OS_NAME_HINTS = [
    (re.compile(r"flatcar"), "flatcar"),
    (re.compile(r"alpine"), "alpine"),
    (re.compile(r"\barch[\s_-]*linux|archlinux"), "arch"),
    (re.compile(r"opensuse|\bsles\b|\bsuse\b"), "opensuse"),
    (re.compile(r"fedora"), "fedora"),
    (re.compile(r"centos"), "centos"),
    (re.compile(r"rocky"), "rocky"),
    (re.compile(r"alma"), "alma"),
    (re.compile(r"debian"), "debian"),
    (re.compile(r"ubuntu|resolute|noble|jammy|focal"), "ubuntu"),
    (re.compile(r"freebsd"), "freebsd"),
]


def resolve_os_family(os_type: Optional[str], name: str = "", filename: str = "") -> str:
    """Map a cloud image (its os_type, name and filename) to a key of OS_FAMILIES.

    Raises UnsupportedOSError for images depl0y cannot provision: FreeBSD, and a
    Flatcar image other than the Proxmox VE build (checked when a filename is given).
    """
    key = (os_type or "").strip().lower()
    if key not in OS_TYPE_FAMILY and key not in UNSUPPORTED_OS_TYPES:
        hay = f"{name or ''} {filename or ''}".lower()
        key = next((t for rx, t in _OS_NAME_HINTS if rx.search(hay)), key)
    if key in UNSUPPORTED_OS_TYPES:
        raise UnsupportedOSError(UNSUPPORTED_OS_TYPES[key])
    family = OS_TYPE_FAMILY.get(key, "generic")
    if family == "flatcar" and filename and "proxmoxve" not in filename.lower():
        # Only the proxmoxve build reads Ignition from the Proxmox cloud-init drive;
        # the generic qemu image expects it over fw_cfg.
        raise UnsupportedOSError(
            "Flatcar must use the Proxmox VE image (flatcar_production_proxmoxve_image.img); "
            f"'{filename}' does not read Ignition from the Proxmox cloud-init drive."
        )
    return family


# x86-64 microarchitecture levels.  The RHEL 10 family (Rocky Linux 10, CentOS Stream
# 10, AlmaLinux 10's standard x86_64 build) is built for x86-64-v3 and does not boot on
# a lower CPU model (Rocky Linux 10.0 release notes: "makes the x86-64-v3
# microarchitecture level the baseline").  AlmaLinux also publishes an x86_64_v2 build.
_EL_FAMILY_TYPES = {"rocky", "alma", "almalinux", "centos", "rhel", "oracle"}
_EL10 = re.compile(r"(?<![\d.])10(?![\d])")
_V2_BUILD = re.compile(r"x86[_-]64[_-]v2")

# Proxmox CPU models below x86-64-v3 (no AVX2/BMI/FMA).  Unknown and newer named models
# (Haswell and later, EPYC, ...) are allowed rather than refused on a guess.
_CPU_BELOW_V3 = {
    "kvm32", "kvm64", "qemu32", "qemu64", "486", "pentium", "pentium2", "pentium3",
    "coreduo", "core2duo", "athlon", "phenom", "conroe", "penryn",
    "nehalem", "nehalem-ibrs", "westmere", "westmere-ibrs",
    "sandybridge", "sandybridge-ibrs", "ivybridge", "ivybridge-ibrs",
    "opteron_g1", "opteron_g2", "opteron_g3", "opteron_g4", "opteron_g5",
}


def required_x86_level(os_type: Optional[str], name: str = "", filename: str = "") -> int:
    """Minimum x86-64 level the image needs from the VM's CPU type (0 = no requirement checked)."""
    key = (os_type or "").strip().lower()
    hay = f"{name or ''} {filename or ''}".lower()
    if key not in _EL_FAMILY_TYPES:
        hint = next((t for rx, t in _OS_NAME_HINTS if rx.search(hay)), "")
        if hint not in _EL_FAMILY_TYPES:
            return 0
    if _EL10.search(hay.replace("x86_64", " ").replace("x86-64", " ")) and not _V2_BUILD.search(hay):
        return 3
    return 0


def cpu_type_level_ok(cpu_type: Optional[str], level: int) -> bool:
    """Whether a Proxmox `cpu` value provides x86-64 `level` (``host``/``max`` always do)."""
    if level <= 1:
        return True
    model = (cpu_type or "host").split(",", 1)[0].strip().lower()
    if model in ("host", "max"):
        return True
    m = re.fullmatch(r"x86-64-v(\d)(?:-aes)?", model)
    if m:
        return int(m.group(1)) >= level
    if level >= 3:
        return model not in _CPU_BELOW_V3
    return True


def check_cpu_baseline(os_type: Optional[str], name: str, filename: str, cpu_type: Optional[str]) -> int:
    """Raise CPUBaselineError if the image cannot boot on `cpu_type`; return the required level."""
    level = required_x86_level(os_type, name, filename)
    if level and not cpu_type_level_ok(cpu_type, level):
        raise CPUBaselineError(
            f"{name or filename} needs an x86-64-v{level} CPU, but the VM's CPU type is "
            f"'{(cpu_type or 'host').split(',', 1)[0]}'. Choose CPU type 'host' or "
            f"'x86-64-v{level}-AES' (or newer), or use an image built for older CPUs."
        )
    return level


def deploy_snippet_extension(os_family: str) -> str:
    """File extension of the cicustom user-data snippet for this family."""
    return ".ign" if OS_FAMILIES[os_family]["format"] == "ignition" else ".yml"


def _sha512_crypt(password: str) -> str:
    from passlib.hash import sha512_crypt
    return sha512_crypt.using(rounds=5000).hash(password)


def _data_url(content: str) -> str:
    return "data:," + quote(content, safe="")


def build_flatcar_ignition(hostname: str, username: str, password: Optional[str],
                           ssh_keys: Optional[str] = None, extra: Optional[Dict[str, Any]] = None) -> str:
    """Ignition config (spec 3.3.0) for the Flatcar Proxmox VE image.

    Delivered exactly like the cloud-init snippet (`cicustom user=local:snippets/...`).
    Flatcar's Ignition proxmoxve provider reads user-data from the Proxmox cloud-init
    drive (label "cidata") and treats anything not starting with "#cloud-config" as
    Ignition. Afterburn still applies Proxmox's ipconfig/nameserver from the drive's
    network-config, but takes hostname and SSH keys only from a #cloud-config
    user-data, so both are set here. Proxmox's ciuser/cipassword have no effect.
    qemu-guest-agent ships with Flatcar and starts when its virtio port exists.
    """
    extra = extra if isinstance(extra, dict) else {}
    if extra.get("extra_packages"):
        raise UnsupportedOSError(
            "Flatcar Container Linux has no package manager; extra packages "
            f"({', '.join(extra['extra_packages'])}) cannot be installed. Use containers or systemd-sysext."
        )
    user: Dict[str, Any] = {"name": username, "groups": ["sudo", "docker"]}
    keys = [k.strip() for k in (ssh_keys or "").splitlines() if k.strip()]
    if keys:
        user["sshAuthorizedKeys"] = keys
    if password:
        user["passwordHash"] = _sha512_crypt(password)

    files: List[Dict[str, Any]] = [{
        "path": "/etc/hostname", "mode": 0o644, "overwrite": True,
        "contents": {"source": _data_url(hostname + "\n")},
    }]
    if password:
        # Flatcar's sshd_config includes sshd_config.d first and sshd is
        # socket-activated, so the drop-in applies to every new connection.
        files.append({
            "path": SSH_AUTH_DROPIN, "mode": 0o644, "overwrite": True,
            "contents": {"source": _data_url("PasswordAuthentication yes\nPubkeyAuthentication yes\n")},
        })
    for wf in extra.get("write_files", []):
        content = wf.get("content", "")
        if wf.get("encoding") in ("b64", "base64"):
            source = "data:;base64," + content
        else:
            source = _data_url(content)
        files.append({
            "path": wf["path"], "mode": int(str(wf.get("permissions", "0644")), 8),
            "overwrite": True, "contents": {"source": source},
        })

    config: Dict[str, Any] = {
        "ignition": {"version": IGNITION_SPEC_VERSION},
        "passwd": {"users": [user]},
        "storage": {"files": files},
    }
    commands = list(extra.get("extra_runcmd", []))
    if commands:
        files.append({
            "path": "/opt/depl0y/firstboot.sh", "mode": 0o755, "overwrite": True,
            "contents": {"source": _data_url("#!/bin/bash\n" + "\n".join(commands) + "\n")},
        })
        config["systemd"] = {"units": [{
            "name": "depl0y-firstboot.service",
            "enabled": True,
            "contents": (
                "[Unit]\nDescription=depl0y first-boot commands\n"
                "Wants=network-online.target\nAfter=network-online.target\n"
                "ConditionPathExists=!/var/lib/depl0y-firstboot.done\n\n"
                "[Service]\nType=oneshot\nRemainAfterExit=yes\n"
                "ExecStart=/bin/bash /opt/depl0y/firstboot.sh\n"
                "ExecStartPost=/usr/bin/touch /var/lib/depl0y-firstboot.done\n\n"
                "[Install]\nWantedBy=multi-user.target\n"
            ),
        }]}
    return json.dumps(config, indent=2) + "\n"


def build_deploy_user_data(hostname: str, username: str, password: Optional[str],
                           ssh_keys: Optional[str] = None, extra: Optional[Dict[str, Any]] = None,
                           os_family: str = "debian") -> str:
    """User-data for a VM deployed from a cloud image (uploaded as the cicustom snippet).

    The snippet replaces Proxmox's generated user-data, so it has to carry everything:
    hostname, user, password, SSH keys. Order matters for how fast the VM is usable:
    cloud-init runs `runcmd` only after the package module, so the package module only
    installs the guest agent and SSH server (seconds), and the slow full upgrade runs
    later from runcmd, once SSH works and the agent reports the VM's IP.

    `os_family` is a key of OS_FAMILIES (see resolve_os_family). For "flatcar" the
    result is an Ignition JSON document instead of #cloud-config.

    `extra` may also carry "searchdomain" (the FQDN becomes hostname.searchdomain instead
    of hostname.local) and "upgrade_packages" (False skips the first-boot full upgrade;
    absent or True keeps it).
    """
    fam = OS_FAMILIES[os_family]
    if fam["format"] == "ignition":
        return build_flatcar_ignition(hostname, username, password, ssh_keys, extra)

    extra = extra if isinstance(extra, dict) else {}
    user = {
        "name": username,
        "gecos": username,
        "sudo": "ALL=(ALL) NOPASSWD:ALL",
        "groups": fam["groups"],
        "shell": fam["shell"],
        "lock_passwd": not password,
    }
    keys = [k.strip() for k in (ssh_keys or "").splitlines() if k.strip()]
    if keys:
        user["ssh_authorized_keys"] = keys

    packages = list(fam["packages"])
    packages += [p for p in extra.get("extra_packages", []) if p not in packages]

    domain = (extra.get("searchdomain") or "").strip().strip(".")
    config: Dict[str, Any] = {
        "hostname": hostname,
        "fqdn": f"{hostname}.{domain or 'local'}",
        "manage_etc_hosts": True,
        "users": [user],
    }
    if password and os_family in ("debian", "generic"):
        # Legacy form, kept for the pinned output (Debian 11 ships cloud-init 20.4).
        config["chpasswd"] = {"list": f"{username}:{password}\n", "expire": False}
    elif password:
        # "list" is deprecated since cloud-init 22.3; every other family ships >= 22.3.
        config["chpasswd"] = {"expire": False, "users": [{"name": username, "password": password, "type": "text"}]}
    config.update({
        "disable_root": False,
        "ssh_pwauth": bool(password),
        # Written early in boot, so password logins work as soon as sshd answers.
        "write_files": [{"path": SSH_AUTH_DROPIN, "permissions": "0644", "content": SSH_AUTH_DROPIN_CONTENT}]
                       + list(extra.get("write_files", [])),
    })
    if fam.get("bootcmd"):
        config["bootcmd"] = list(fam["bootcmd"])
    config.update({
        "package_update": True,
        "package_upgrade": False,
        "packages": packages,
        "runcmd": [
            *fam["agent_runcmd"],
            fam["ssh_ensure"],
            *fam["ssh_auth_runcmd"],
            *([fam["upgrade"]] if extra.get("upgrade_packages", True) is not False else []),
            *extra.get("extra_runcmd", []),
        ],
    })
    return "#cloud-config\n" + yaml.safe_dump(config, default_flow_style=False, sort_keys=False, width=10000)


class CloudInitService:
    """Service for generating cloud-init configurations"""

    @staticmethod
    def generate_user_data(
        hostname: str,
        username: str,
        password: Optional[str] = None,
        ssh_keys: Optional[List[str]] = None,
        packages: Optional[List[str]] = None,
        install_qemu_agent: bool = True,
        timezone: str = "UTC",
        additional_commands: Optional[List[str]] = None,
        os_family: str = "debian",
    ) -> str:
        """
        Generate cloud-init user-data configuration

        `os_family` (a cloud-init key of OS_FAMILIES) picks the package names and the
        systemd/OpenRC service commands; the default keeps the historical output.

        Args:
            hostname: VM hostname
            username: Default user username
            password: User password (will be hashed by cloud-init)
            ssh_keys: List of SSH public keys
            packages: Additional packages to install
            install_qemu_agent: Install QEMU guest agent
            timezone: System timezone
            additional_commands: Additional commands to run

        Returns:
            YAML formatted user-data string
        """
        fam = OS_FAMILIES[os_family]
        if fam["format"] != "cloud-config":
            raise UnsupportedOSError(f"{fam['label']} does not use cloud-init user-data")
        legacy = os_family in ("debian", "generic")
        config = {
            "hostname": hostname,
            "fqdn": f"{hostname}.local",
            "manage_etc_hosts": True,
            "timezone": timezone,
            "users": [],
            "ssh_pwauth": True if password else False,
            "disable_root": False if password else True,
            "package_update": True,
            "package_upgrade": True,
            "packages": packages or [],
            "runcmd": additional_commands or [],
        }

        # Configure default user
        user_config = {
            "name": username,
            "groups": ["sudo", "users", "admin"] if legacy else [g.strip() for g in fam["groups"].split(",")],
            "shell": fam["shell"],
            "sudo": ["ALL=(ALL) NOPASSWD:ALL"],
        }
        if fam.get("bootcmd"):
            config["bootcmd"] = list(fam["bootcmd"])

        if password:
            # Use chpasswd for plain text password
            config["chpasswd"] = {
                "expire": False,
                "list": [f"{username}:{password}"]
            }
            user_config["lock_passwd"] = False
        else:
            user_config["lock_passwd"] = True

        if ssh_keys:
            user_config["ssh_authorized_keys"] = ssh_keys

        config["users"].append(user_config)

        # Add QEMU guest agent installation
        if install_qemu_agent:
            if "qemu-guest-agent" not in config["packages"]:
                config["packages"].append("qemu-guest-agent")

            # Ensure agent starts on boot
            if legacy:
                config["runcmd"].extend([
                    "systemctl enable qemu-guest-agent",
                    "systemctl start qemu-guest-agent",
                ])
            else:
                config["runcmd"].extend(fam["agent_runcmd"])

        # Add the SSH server (and, where the image may lack it, sudo) if not present
        for pkg in fam["packages"]:
            if pkg != "qemu-guest-agent" and pkg not in config["packages"]:
                config["packages"].append(pkg)

        # Ensure SSH is enabled
        config["runcmd"].append(fam["ssh_ensure"])

        # Make password logins actually work on Ubuntu 22.04/24.04 cloud images
        if password:
            config["runcmd"].extend(fam["ssh_auth_runcmd"])

        # Generate YAML with cloud-config header
        user_data = "#cloud-config\n" + yaml.dump(
            config, default_flow_style=False, sort_keys=False
        )

        return user_data

    @staticmethod
    def generate_network_config(
        use_dhcp: bool = True,
        ip_address: Optional[str] = None,
        netmask: Optional[str] = None,
        gateway: Optional[str] = None,
        nameservers: Optional[List[str]] = None,
        interface: str = "eth0",
    ) -> str:
        """
        Generate cloud-init network configuration

        Args:
            use_dhcp: Use DHCP for network configuration
            ip_address: Static IP address
            netmask: Network mask
            gateway: Default gateway
            nameservers: DNS nameservers
            interface: Network interface name

        Returns:
            YAML formatted network config string
        """
        if use_dhcp:
            config = {
                "version": 2,
                "ethernets": {
                    interface: {
                        "dhcp4": True,
                        "dhcp6": False,
                    }
                },
            }
        else:
            if not all([ip_address, netmask, gateway]):
                raise ValueError(
                    "Static IP configuration requires ip_address, netmask, and gateway"
                )

            config = {
                "version": 2,
                "ethernets": {
                    interface: {
                        "dhcp4": False,
                        "dhcp6": False,
                        "addresses": [f"{ip_address}/{netmask}"],
                        "gateway4": gateway,
                    }
                },
            }

            if nameservers:
                config["ethernets"][interface]["nameservers"] = {
                    "addresses": nameservers
                }

        return yaml.dump(config, default_flow_style=False, sort_keys=False)

    @staticmethod
    def generate_meta_data(
        instance_id: str,
        hostname: str,
    ) -> str:
        """
        Generate cloud-init meta-data

        Args:
            instance_id: Unique instance identifier
            hostname: VM hostname

        Returns:
            YAML formatted meta-data string
        """
        config = {
            "instance-id": instance_id,
            "local-hostname": hostname,
        }

        return yaml.dump(config, default_flow_style=False, sort_keys=False)

    @staticmethod
    def generate_partition_config(
        disk_device: str = "/dev/sda",
        scheme: str = "single",
    ) -> Dict[str, Any]:
        """
        Generate disk partition configuration for cloud-init

        Args:
            disk_device: Disk device path
            scheme: Partitioning scheme (single or custom)

        Returns:
            Partition configuration dictionary
        """
        if scheme == "single":
            # Single large partition with necessary boot partitions
            return {
                "layout": {
                    "name": "direct",
                    "match": {
                        "serial": "*",
                    },
                },
                "partitions": [
                    {
                        "id": "boot-partition",
                        "type": "partition",
                        "device": disk_device,
                        "size": "512M",
                        "flag": "boot",
                        "grub_device": True,
                    },
                    {
                        "id": "root-partition",
                        "type": "partition",
                        "device": disk_device,
                        "size": "-1",  # Use remaining space
                    },
                ],
                "filesystems": [
                    {
                        "id": "boot-fs",
                        "type": "ext4",
                        "partition": "boot-partition",
                    },
                    {
                        "id": "root-fs",
                        "type": "ext4",
                        "partition": "root-partition",
                    },
                ],
                "mounts": [
                    ["boot-fs", "/boot"],
                    ["root-fs", "/"],
                ],
            }
        else:
            # Custom scheme - can be extended based on requirements
            return {
                "layout": "lvm",
                "partitions": [],
            }

    @staticmethod
    def create_complete_config(
        hostname: str,
        username: str,
        password: Optional[str] = None,
        ssh_keys: Optional[List[str]] = None,
        use_dhcp: bool = True,
        ip_address: Optional[str] = None,
        netmask: Optional[str] = None,
        gateway: Optional[str] = None,
        nameservers: Optional[List[str]] = None,
        packages: Optional[List[str]] = None,
        install_qemu_agent: bool = True,
        partition_scheme: str = "single",
    ) -> Dict[str, str]:
        """
        Create complete cloud-init configuration with user-data, meta-data, and network-config

        Returns:
            Dictionary with 'user_data', 'meta_data', and 'network_config' keys
        """
        instance_id = f"depl0y-{hostname}"

        user_data = CloudInitService.generate_user_data(
            hostname=hostname,
            username=username,
            password=password,
            ssh_keys=ssh_keys,
            packages=packages,
            install_qemu_agent=install_qemu_agent,
        )

        meta_data = CloudInitService.generate_meta_data(
            instance_id=instance_id,
            hostname=hostname,
        )

        network_config = CloudInitService.generate_network_config(
            use_dhcp=use_dhcp,
            ip_address=ip_address,
            netmask=netmask,
            gateway=gateway,
            nameservers=nameservers,
        )

        return {
            "user_data": user_data,
            "meta_data": meta_data,
            "network_config": network_config,
        }

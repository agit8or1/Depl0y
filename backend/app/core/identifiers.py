"""Validated identifiers shared by the API models and the services.

Each `check_*` function returns its argument unchanged or raises ValueError with a message
that is safe to show; none of them rewrites a value into something else. The `Annotated`
types are the same checks for Pydantic models:

    class Request(BaseModel):
        node: NodeName
        storage: StorageId

Patterns are used with fullmatch(): `$` with match() also accepts a trailing newline.
"""
import ipaddress
import re
from typing import Annotated

from pydantic import AfterValidator, Field

_STORAGE_ID = re.compile(r"[A-Za-z][A-Za-z0-9._-]{0,98}[A-Za-z0-9]")
_NODE_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
_FILE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+=-]{0,199}")
_HOST_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,251}[A-Za-z0-9])?")
_BRIDGE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,14}")
_OPTION_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}")
_CPU_FLAGS = re.compile(r"(?:flags=)?[+-][A-Za-z0-9_.-]+(?:;[+-][A-Za-z0-9_.-]+)*")
_BOOT_ORDER = re.compile(r"[acdn]{1,4}|(?:order=)?[a-z]+\d+(?:;[a-z]+\d+)*", re.IGNORECASE)
_MAC = re.compile(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}")
_PCI_ID = re.compile(r"(?:[0-9A-Fa-f]{4}:)?[0-9A-Fa-f]{2}:[0-9A-Fa-f]{2}(?:\.[0-7])?")
_VOLUME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+=:/-]*")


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


def check_volume_name(value: str) -> str:
    """A volume name or ID for a comma-separated Proxmox disk option, where a comma would
    start another option. Empty means "none"."""
    if value and (not _VOLUME.fullmatch(value) or ".." in value):
        raise ValueError("not a valid Proxmox volume name")
    return value


def check_address(value: str) -> str:
    """A host name or an IP address, as ssh and scp take it."""
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        if not _HOST_NAME.fullmatch(value) or ".." in value:
            raise ValueError("not a valid host name or IP address") from None
        return value


def check_vmid(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 100 <= value <= 999_999_999:
        raise ValueError("not a valid VM ID")
    return value


def _matching(pattern: re.Pattern, message: str):
    def check(value: str) -> str:
        if value and not pattern.fullmatch(value):
            raise ValueError(message)
        return value
    return check


# Parts of comma-separated Proxmox options, where a comma would start another option. Empty
# means "not given", as the forms send it.
check_bridge = _matching(_BRIDGE, "not a valid network bridge name")
check_option_word = _matching(_OPTION_WORD, "may contain only letters, digits and _ . + -")
check_cpu_flags = _matching(_CPU_FLAGS, "must look like +aes;-pcid")
check_boot_order = _matching(_BOOT_ORDER, "must look like cdn or order=scsi0;ide2;net0")
check_mac = _matching(_MAC, "not a valid MAC address")
check_pci_id = _matching(_PCI_ID, "not a valid PCI address, such as 0000:01:00.0")

BridgeName = Annotated[str, AfterValidator(check_bridge)]
OptionWord = Annotated[str, AfterValidator(check_option_word)]     # CPU type, NIC model, machine, …
CpuFlags = Annotated[str, Field(max_length=500), AfterValidator(check_cpu_flags)]
BootOrder = Annotated[str, Field(max_length=200), AfterValidator(check_boot_order)]
MacAddress = Annotated[str, AfterValidator(check_mac)]
PciId = Annotated[str, AfterValidator(check_pci_id)]
StorageId = Annotated[str, Field(max_length=100), AfterValidator(check_storage_id)]
StorageIdOrEmpty = Annotated[str, Field(max_length=100), AfterValidator(lambda v: check_storage_id(v) if v else v)]
NodeName = Annotated[str, Field(max_length=63), AfterValidator(check_node_name)]
FileName = Annotated[str, Field(max_length=200), AfterValidator(check_file_name)]
VolumeName = Annotated[str, Field(max_length=310), AfterValidator(check_volume_name)]
VmId = Annotated[int, AfterValidator(check_vmid)]

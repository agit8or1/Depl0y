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


StorageId = Annotated[str, Field(max_length=100), AfterValidator(check_storage_id)]
NodeName = Annotated[str, Field(max_length=63), AfterValidator(check_node_name)]
FileName = Annotated[str, Field(max_length=200), AfterValidator(check_file_name)]
VolumeName = Annotated[str, Field(max_length=310), AfterValidator(check_volume_name)]
VmId = Annotated[int, AfterValidator(check_vmid)]

"""Validate identifiers before they become part of an outbound request URL.

Several endpoints take an identifier from the request path (a PBS datastore or job
name, a Redfish interface id, a RAG document id) and put it into the path of a
request Depl0y makes to another system with stored credentials. Unvalidated, a
value such as ``../../nodes/localhost/status`` or ``x?y=z`` rewrites that request:
an operator could make Depl0y POST to an arbitrary PBS API endpoint as the stored
PBS user, or PATCH any Redfish resource on a BMC.

`path_segment()` accepts only a single, plain path segment made of characters that
need no URL encoding, and raises `InvalidPathSegment` (HTTP 400) otherwise.
"""
import re

from fastapi import HTTPException

# PBS SAFE_ID (proxmox-schema): letters, digits, "_", ".", "-"; must not start with
# "." or "-" (so "." and ".." are impossible).
SAFE_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}")
# Redfish resource ids: as SAFE_ID, plus ":" (a valid path character, RFC 3986 pchar).
REDFISH_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._:-]{0,127}")
# depl0y RAG service document ids: md5 hex digests.
MD5_HEX = re.compile(r"[0-9a-f]{32}")
# PBS task ids, "UPID:<node>:<pid>:<pstart>:<task>:<start>:<type>:<id>:<user>:". The
# worker id may carry systemd escapes such as "\x2d". Starting with "UPID:" means the
# value can never be "." or "..", and callers still URL-encode it (quote(safe="")).
PBS_UPID = re.compile(r"UPID:[A-Za-z0-9_.:@!\\=-]{1,512}")


class InvalidPathSegment(HTTPException, ValueError):
    """A request-supplied identifier that is not a single, plain URL path segment."""

    def __init__(self, what: str):
        super().__init__(status_code=400, detail=f"Invalid {what}")


def path_segment(value, what: str, pattern: re.Pattern = SAFE_ID) -> str:
    """Return `value` if it is one plain path segment matching `pattern`, else raise."""
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise InvalidPathSegment(what)
    return value

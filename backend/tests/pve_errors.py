"""Realistic Proxmox API failures for tests.

proxmoxer raises ResourceException(status_code, status_message, content, errors) for an
API refusal; the reason Proxmox gives is in `status_message` (and `errors`/`content`).
Depl0y shows that structured reason to the user (app.core.errors.upstream_reason) but
never an exception's text, so test doubles must have the real shape.
"""
from proxmoxer.core import ResourceException


def pve_error(message: str, status: int = 500, errors=None) -> ResourceException:
    return ResourceException(status, message, "", errors)

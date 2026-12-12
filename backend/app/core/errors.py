"""HTTP error responses that never carry exception text (CodeQL py/stack-trace-exposure).

    except Exception as exc:
        raise api_error(502, "Could not migrate the VM", exc)

The client receives "<public message> (ref <id>)". The server log receives the same id at
ERROR with the full exception and traceback, so a report from a user can be matched to
the log line. Exception text, tracebacks and internal paths never reach the response.

Upstream rejection reasons stay visible: when the exception is a structured upstream
error (proxmoxer's ResourceException: status_code / status_message / errors, or a
requests HTTPError's response), `upstream_reason()` builds a short reason from those
fields only, never from str(exc), strips control characters and caps the length:

    "Could not migrate the VM: 500 can't migrate local disk 'local-lvm:vm-101-disk-0' (ref 3f9a1c2e)"

Messages we write ourselves for users are raised directly as HTTPException with
explicit text, not passed through from exception strings.
"""
import errno
import json
import logging
import re
import secrets
from typing import Optional

from fastapi import HTTPException

from app.core.logsafe import log_safe

logger = logging.getLogger("depl0y.errors")

MAX_REASON = 300
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f  ]+")


def clean_text(text: str, limit: int = MAX_REASON) -> str:
    """One line, no control characters, capped: for upstream text (e.g. a remote
    command's stderr) that a message we write deliberately includes."""
    text = _CONTROL.sub(" ", str(text))
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "..."


_clean = clean_text


class PublicError(HTTPException):
    """An error whose message Depl0y wrote for the user.

    Raised where the problem is detected (with our own text, never another
    exception's string); FastAPI renders it like any HTTPException. str(exc) is the
    message, so existing logging and tests keep working.
    """

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(status_code=status_code, detail=message)
        self.message = message

    def __str__(self) -> str:
        return self.message


class InvalidInput(PublicError, ValueError):
    """Invalid request data, found by one of our validators (422 by default)."""

    def __init__(self, message: str, status_code: int = 422):
        super().__init__(message, status_code)


# Fixed phrases chosen by exception class (never from its text), checked in order.
_KNOWN_FAILURES = (
    ("CertificateChangedError", "the server certificate changed; review it under TLS certificates"),
    ("CertificateNotTrustedError", "the server certificate is not trusted yet; review it under TLS certificates"),
    ("ConnectTimeout", "connection timed out"),
    ("ReadTimeout", "the server did not answer in time"),
    ("Timeout", "timed out"),
    ("SSLError", "TLS handshake failed"),
    ("ConnectionError", "could not connect"),
    ("AuthenticationException", "authentication failed"),
    ("NoValidConnectionsError", "could not connect"),
    ("URLError", "could not connect"),
)


# OS-level network errors by errno (the fixed strerror wording, not the exception text).
_ERRNO_PHRASES = {
    errno.EHOSTUNREACH: "No route to host",
    errno.ENETUNREACH: "Network is unreachable",
    errno.ECONNREFUSED: "Connection refused",
    errno.ETIMEDOUT: "Connection timed out",
    errno.ECONNRESET: "Connection reset by peer",
}


def _known_failure(exc: BaseException) -> Optional[str]:
    if isinstance(exc, OSError) and exc.errno in _ERRNO_PHRASES:
        return _ERRNO_PHRASES[exc.errno]
    names = {cls.__name__ for cls in type(exc).__mro__}
    for name, phrase in _KNOWN_FAILURES:
        if name in names:
            return phrase
    return None


def _redfish_message(response) -> Optional[str]:
    """The BMC's own refusal from a Redfish error body (error / @Message.ExtendedInfo)."""
    try:
        body = response.json()
    except Exception:
        return None
    err = body.get("error") if isinstance(body, dict) else None
    if not isinstance(err, dict):
        return None
    info = err.get("@Message.ExtendedInfo")
    if isinstance(info, list) and info and isinstance(info[0], dict):
        mid = info[0].get("MessageId")
        msg = info[0].get("Message")
        if isinstance(msg, str) and msg.strip():
            return f"{mid.rsplit('.', 1)[-1]}: {msg}" if isinstance(mid, str) and mid else msg
    msg = err.get("message")
    return msg if isinstance(msg, str) and msg.strip() else None


def upstream_reason(exc: Optional[BaseException]) -> Optional[str]:
    """A short reason from an upstream error's structured fields or its type, or None."""
    if exc is None:
        return None
    known = _known_failure(exc)
    if known:
        return known
    status = getattr(exc, "status_code", None)
    message = getattr(exc, "status_message", None)
    errors = getattr(exc, "errors", None)
    response = getattr(exc, "response", None)
    if status is None and response is not None:  # requests.HTTPError
        status = getattr(response, "status_code", None)
        message = message or _redfish_message(response) or getattr(response, "reason", None)
    parts = []
    if isinstance(message, str) and message.strip():
        parts.append(message)
    content = getattr(exc, "content", None)  # proxmoxer: the JSON response body
    if isinstance(content, (bytes, bytearray)):
        content = content.decode("utf-8", errors="replace")
    if isinstance(content, str) and content.strip().startswith("{"):
        try:
            body_message = json.loads(content).get("message")
        except (ValueError, AttributeError):
            body_message = None
        if isinstance(body_message, str) and body_message.strip() and body_message not in parts:
            parts.append(body_message)
    if isinstance(errors, dict):
        parts += [f"{k}: {v}" for k, v in errors.items() if isinstance(k, str) and isinstance(v, str)]
    parts = [p for p in (_clean(p) for p in parts) if p]
    if not parts:
        return None
    reason = _clean("; ".join(parts))
    return f"{status} {reason}" if isinstance(status, int) else reason


def api_error(status_code: int, public: str, exc: Optional[BaseException] = None,
              *, upstream: bool = True) -> HTTPException:
    """Log `exc` with a reference id and return an HTTPException without its text.

    `public` must be our own text. With `upstream` (default) a structured upstream
    rejection reason is appended; pass upstream=False where even that must not show.
    """
    if isinstance(exc, HTTPException):
        # Already a deliberate HTTP error (404, PublicError, ...) that a broad
        # `except Exception` caught: keep its status and our own message.
        return exc
    ref = secrets.token_hex(4)
    reason = upstream_reason(exc) if upstream else None
    if exc is not None:
        logger.error("ref %s: %s (HTTP %s)", ref, log_safe(public), status_code,
                     exc_info=(type(exc), exc, exc.__traceback__))
    else:
        logger.error("ref %s: %s (HTTP %s)", ref, log_safe(public), status_code)
    detail = f"{public}: {reason} (ref {ref})" if reason else f"{public} (ref {ref})"
    return HTTPException(status_code=status_code, detail=detail)


def internal_error(exc: Optional[BaseException], public: str = "Internal error") -> HTTPException:
    """A 500 for an unexpected failure; see api_error."""
    return api_error(500, public, exc, upstream=False)


def error_message(public: str, exc: Optional[BaseException] = None, *, upstream: bool = True) -> str:
    """The text of api_error's detail, for endpoints that report failure in a JSON body.

    Logs `exc` with a reference id at ERROR (with traceback) and returns
    "<public>[: <structured upstream reason>] (ref <id>)", never the exception text.
    """
    if isinstance(exc, HTTPException) and isinstance(exc.detail, str):
        return exc.detail  # our own message
    return api_error(500, public, exc, upstream=upstream).detail


def error_brief(exc: Optional[BaseException]) -> str:
    """A short, safe error string for a field inside a response or a job status.

    "<upstream reason> (ref <id>)" when the failure has a structured or known reason,
    otherwise "internal error (ref <id>)". Logs the exception with the same id.
    """
    if isinstance(exc, HTTPException) and isinstance(exc.detail, str):
        return exc.detail
    ref = secrets.token_hex(4)
    if exc is not None:
        logger.error("ref %s: request failed", ref, exc_info=(type(exc), exc, exc.__traceback__))
    reason = upstream_reason(exc)
    return f"{reason} (ref {ref})" if reason else f"internal error (ref {ref})"

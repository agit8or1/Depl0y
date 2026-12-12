"""Neutralise untrusted values before they go into log records (CodeQL py/log-injection).

    logger.info("Deleting VM %s on %s", log_safe(vmid), log_safe(node))

`log_safe(value)` is the per-call-site barrier. It converts the value to a string and
escapes CR and LF with str.replace (the form CodeQL recognises as a sanitiser), escapes
every other control character, and caps the length, so a request value can never start
a fake log line or bury the real one.

`ControlCharFilter` is defence in depth: installed on the root handlers, it escapes CR
and LF in the final message of every record, including calls nobody wrapped. Tracebacks
are added by the formatter afterwards and keep their line breaks.
"""
import logging
import re

MAX_LOG_VALUE = 2000
# Raw string: the class is written with escapes, so it lists control characters
# explicitly rather than embedding them in the pattern.
_OTHER_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u0085\u2028\u2029]")


def _escape(match: "re.Match") -> str:
    code = ord(match.group())
    return "\\x%02x" % code if code < 0x100 else "\\u%04x" % code


def log_safe(value, limit: int = MAX_LOG_VALUE) -> str:
    """`value` as a single-line, length-capped string that is safe to log."""
    text = str(value)
    text = text.replace("\r", "\\r").replace("\n", "\\n")
    text = _OTHER_CONTROL.sub(_escape, text)
    if len(text) > limit:
        text = text[:limit] + "...[truncated]"
    return text


class ControlCharFilter(logging.Filter):
    """Escape CR and LF in the formatted message of every record passing a handler."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # a broken format string is logging's problem, not ours
            return True
        if "\r" in message or "\n" in message:
            record.msg = message.replace("\r", "\\r").replace("\n", "\\n")
            record.args = None
        return True

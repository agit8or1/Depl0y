"""Send email with the SMTP settings from System Settings (smtp_* keys).

Same settings and connection rules as the "Send test email" button
(app.api.system.send_test_email): port 465 + TLS → SMTPS, otherwise SMTP with
STARTTLS when ``smtp_tls`` is on.
"""
from __future__ import annotations

import logging
import smtplib
import ssl
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import List, Optional

logger = logging.getLogger(__name__)


def _setting(db, key: str, default: str = "") -> str:
    from app.models.database import SystemSettings
    row = db.query(SystemSettings).filter(SystemSettings.key == key).first()
    return row.value if row and row.value is not None else default


def smtp_configured(db) -> bool:
    return bool(_setting(db, "smtp_host"))


def default_recipients(db) -> List[str]:
    to = _setting(db, "smtp_to") or _setting(db, "smtp_from") or _setting(db, "smtp_username")
    return [a.strip() for a in to.split(",") if a.strip()]


def send_email(db, subject: str, text_body: str, html_body: Optional[str] = None,
               to: Optional[List[str]] = None, timeout: float = 30.0) -> List[str]:
    """Send one message; returns the recipients.  Raises on failure or when
    SMTP is not configured."""
    host = _setting(db, "smtp_host")
    if not host:
        raise RuntimeError("SMTP is not configured (System Settings → smtp_host)")
    try:
        port = int(_setting(db, "smtp_port", "587"))
    except (TypeError, ValueError):
        port = 587
    username = _setting(db, "smtp_username")
    password = _setting(db, "smtp_password")
    sender = _setting(db, "smtp_from") or username
    use_tls = _setting(db, "smtp_tls", "true").lower() in ("true", "1", "yes")
    recipients = [a for a in (to or default_recipients(db)) if a]
    if not recipients:
        raise RuntimeError("No email recipients (set smtp_to or the schedule's recipients)")

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    msg.attach(MIMEText(text_body, "plain", "utf-8"))
    if html_body:
        msg.attach(MIMEText(html_body, "html", "utf-8"))

    if use_tls and port == 465:
        with smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=timeout) as server:
            if username and password:
                server.login(username, password)
            server.sendmail(sender, recipients, msg.as_string())
    else:
        with smtplib.SMTP(host, port, timeout=timeout) as server:
            server.ehlo()
            if use_tls:
                server.starttls(context=ssl.create_default_context())
                server.ehlo()
            if username and password:
                server.login(username, password)
            server.sendmail(sender, recipients, msg.as_string())
    return recipients

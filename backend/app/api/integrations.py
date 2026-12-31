"""Integrations API — Slack, PagerDuty, Grafana/InfluxDB, OIDC settings"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from pydantic import BaseModel, Field, field_validator
from typing import Optional, List, Dict, Any, Literal
from app.core.database import get_db
from app.core.errors import api_error
from app.models.database import SystemSettings
from app.api.auth import require_admin
import logging
import json
import time

logger = logging.getLogger(__name__)
router = APIRouter()


# ── Helpers ───────────────────────────────────────────────────────────────────

def _get_setting(db: Session, key: str, default: str = "") -> str:
    row = db.query(SystemSettings).filter(SystemSettings.key == key).first()
    return row.value if row else default


def _set_setting(db: Session, key: str, value: str, description: str = "") -> None:
    row = db.query(SystemSettings).filter(SystemSettings.key == key).first()
    if row:
        row.value = value
    else:
        row = SystemSettings(key=key, value=value, description=description)
        db.add(row)
    db.commit()


# ── Pydantic schemas ──────────────────────────────────────────────────────────

class SlackSettings(BaseModel):
    webhook_url: Optional[str] = ""
    channel: Optional[str] = ""
    events: List[str] = []


class PagerDutySettings(BaseModel):
    integration_key: Optional[str] = ""
    routing_key: Optional[str] = ""
    alert_node_offline: bool = True
    alert_storage_critical: bool = True
    alert_backup_failure: bool = True
    alert_high_memory: bool = True
    alert_login_failures: bool = False
    severity_critical: str = "critical"
    severity_warning: str = "warning"
    severity_vm_stopped: str = "warning"
    severity_node_offline: str = "critical"


class InfluxDBSettings(BaseModel):
    enabled: bool = False
    version: Literal["v1", "v2"] = "v2"
    host: Optional[str] = ""          # base URL, e.g. https://influx.example:8086
    database: Optional[str] = ""      # v2 bucket / v1 database
    org: Optional[str] = ""           # v2 only
    token: Optional[str] = ""         # v2 only
    username: Optional[str] = ""      # v1 only (optional)
    password: Optional[str] = ""      # v1 only (optional)
    retention_policy: Optional[str] = ""  # v1 only (optional)
    verify_tls: bool = True
    interval_seconds: int = Field(60, ge=10, le=3600)

    @field_validator("host")
    @classmethod
    def _http_url(cls, v):
        v = (v or "").strip()
        if v and not (v.startswith("http://") or v.startswith("https://")):
            raise ValueError("host must be an http:// or https:// URL")
        return v


class OIDCSettings(BaseModel):
    provider_url: Optional[str] = ""   # the issuer URL
    client_id: Optional[str] = ""
    client_secret: Optional[str] = ""  # "****..." (as returned by GET) keeps the stored one
    scopes: Optional[str] = "openid email profile"
    callback_url: Optional[str] = ""   # redirect URI: https://<depl0y>/api/v1/auth/oidc/callback
    enabled: bool = False
    display_name: Optional[str] = ""   # login button: "Sign in with <display_name>"
    allow_email_linking: bool = False  # first sign-in may link by verified e-mail


# ── Slack ─────────────────────────────────────────────────────────────────────

@router.get("/slack")
async def get_slack_settings(
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Get current Slack integration settings."""
    url = _get_setting(db, "slack_webhook_url")
    channel = _get_setting(db, "slack_channel")
    events_raw = _get_setting(db, "slack_events", "[]")
    try:
        events = json.loads(events_raw)
    except Exception:
        events = []
    # Mask webhook URL — return only last 8 chars after the last slash
    masked_url = ""
    if url:
        parts = url.rsplit("/", 1)
        masked_url = (parts[0] + "/****" + parts[1][-4:]) if len(parts) > 1 and len(parts[1]) > 8 else "https://…/****"
    return {"webhook_url": masked_url, "channel": channel, "events": events, "configured": bool(url)}


@router.put("/slack")
async def save_slack_settings(
    data: SlackSettings,
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Save Slack integration settings."""
    if data.webhook_url and "/****" not in data.webhook_url:       # the masked form means "unchanged"
        _set_setting(db, "slack_webhook_url", data.webhook_url, "Slack incoming webhook URL")
    if data.channel is not None:
        _set_setting(db, "slack_channel", data.channel, "Slack channel name")
    _set_setting(db, "slack_events", json.dumps(data.events), "Slack notification event whitelist")
    logger.info(f"Slack settings updated by {current_user.username}")
    return {"success": True}


@router.post("/slack/test")
async def test_slack(
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Send a test Slack message."""
    import httpx
    url = _get_setting(db, "slack_webhook_url")
    if not url:
        raise HTTPException(status_code=400, detail="Slack webhook URL is not configured")
    payload = {
        "text": f":white_check_mark: *Depl0y test notification* — Slack integration is working correctly! (sent by {current_user.username})",
        "attachments": [
            {
                "color": "#36a64f",
                "fields": [
                    {"title": "Source", "value": "Depl0y", "short": True},
                    {"title": "Event", "value": "test", "short": True},
                ],
            }
        ],
    }
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.post(url, json=payload, timeout=10)
        if resp.status_code >= 400:
            raise HTTPException(
                status_code=502,
                detail=f"Slack returned HTTP {resp.status_code}: {resp.text[:200]}",
            )
        return {"success": True, "message": "Test message sent to Slack"}
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(502, 'Failed to reach Slack', exc)


# ── PagerDuty ─────────────────────────────────────────────────────────────────

@router.get("/pagerduty")
async def get_pagerduty_settings(
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Get PagerDuty integration settings."""
    raw = _get_setting(db, "pagerduty_settings", "{}")
    try:
        data = json.loads(raw)
    except Exception:
        data = {}
    # Mask integration/routing keys
    for k in ("integration_key", "routing_key"):
        v = data.get(k, "")
        if v and len(v) > 8:
            data[k] = "****" + v[-4:]
    return data


@router.put("/pagerduty")
async def save_pagerduty_settings(
    data: PagerDutySettings,
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Save PagerDuty integration settings."""
    existing_raw = _get_setting(db, "pagerduty_settings", "{}")
    try:
        existing = json.loads(existing_raw)
    except Exception:
        existing = {}

    new_data = data.model_dump()
    # Preserve existing keys if masked values submitted
    for k in ("integration_key", "routing_key"):
        v = new_data.get(k, "")
        if v and v.startswith("****"):
            new_data[k] = existing.get(k, "")

    _set_setting(db, "pagerduty_settings", json.dumps(new_data), "PagerDuty integration settings")
    logger.info(f"PagerDuty settings updated by {current_user.username}")
    return {"success": True}


@router.post("/pagerduty/test")
async def test_pagerduty(
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Send a test event to PagerDuty, then resolve it straight away."""
    from app.services.webhook_dispatcher import dispatcher

    pd = dispatcher.get_pagerduty_settings(db)
    if not pd.get("effective_routing_key"):
        raise HTTPException(status_code=400, detail="PagerDuty integration/routing key is not configured")
    dedup = f"depl0y-test-{int(time.time())}"
    ok = await dispatcher.dispatch_pagerduty(
        db, event_action="trigger",
        summary=f"Depl0y test alert (sent by {current_user.username})",
        severity="info", source="depl0y", dedup_key=dedup, pd_settings=pd,
    )
    if not ok:
        raise HTTPException(status_code=502, detail="PagerDuty did not accept the test event — check the key and the backend log")
    await dispatcher.dispatch_pagerduty(
        db, event_action="resolve", summary="Depl0y test alert resolved",
        severity="info", source="depl0y", dedup_key=dedup, pd_settings=pd,
    )
    return {"success": True, "message": "Test event sent to PagerDuty (and resolved)"}


# ── InfluxDB / Grafana ────────────────────────────────────────────────────────

@router.get("/influxdb")
async def get_influxdb_settings(
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Get InfluxDB push settings (token/password masked)."""
    from app.services import influx_export
    return influx_export.public_settings(db)


def _merge_influx(db: Session, data: InfluxDBSettings, encrypt: bool) -> Dict[str, Any]:
    """Form values merged with the stored ones: a masked or empty secret keeps
    the stored secret.  ``encrypt`` → secrets in stored (encrypted) form,
    otherwise decrypted for immediate use."""
    from app.services import influx_export
    existing = influx_export.normalize(influx_export.load_raw(db))
    new_data = data.model_dump()
    for k in influx_export.SECRET_FIELDS:
        v = new_data.get(k) or ""
        if influx_export.is_masked(v):
            stored = existing.get(k, "")          # unchanged in the form
            new_data[k] = stored if encrypt else influx_export.decrypt_secret(stored)
        elif v:
            new_data[k] = influx_export.encrypt_secret(v) if encrypt else v
        else:
            new_data[k] = ""                       # cleared in the form
    return new_data


@router.put("/influxdb")
async def save_influxdb_settings(
    data: InfluxDBSettings,
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Save InfluxDB push settings and apply the push interval immediately."""
    from app.services import influx_export
    new_data = _merge_influx(db, data, encrypt=True)
    if new_data["enabled"]:
        missing = influx_export.missing_fields(influx_export.load_settings_from(new_data))
        if missing:
            raise HTTPException(status_code=422, detail=f"Cannot enable InfluxDB export — missing: {', '.join(missing)}")
    _set_setting(db, "influxdb_settings", json.dumps(new_data), "InfluxDB push metrics settings")
    try:
        from app.services.scheduler import reschedule_influxdb_export
        reschedule_influxdb_export(new_data["interval_seconds"])
    except Exception as exc:
        logger.warning(f"Could not live-apply InfluxDB interval: {exc}")
    logger.info(f"InfluxDB settings updated by {current_user.username}")
    return {"success": True}


@router.post("/influxdb/test")
def test_influxdb(
    data: Optional[InfluxDBSettings] = None,
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Write one test point with the posted (unsaved) settings, or the saved
    ones when no body is sent.  Masked secrets fall back to the stored ones."""
    from app.services import influx_export
    if data is None:
        s = influx_export.load_settings(db)
    else:
        s = influx_export.load_settings_from(_merge_influx(db, data, encrypt=False))
    result = influx_export.check_connection(s)
    if not result["success"]:
        raise HTTPException(status_code=502, detail=f"InfluxDB test failed: {result['message']}")
    return result


# ── OIDC / SSO ────────────────────────────────────────────────────────────────

def _oidc_public_view(db: Session) -> Dict[str, Any]:
    """OIDC settings for the admin UI: the client secret is never returned."""
    from app.services import oidc as oidc_svc
    cfg = oidc_svc.load_settings(db)
    sec = cfg.pop("client_secret", "")
    cfg["client_secret"] = ("****" + sec[-4:] if len(sec) > 8 else "****") if sec else ""
    cfg["client_secret_set"] = bool(sec)
    cfg["redirect_uri_path"] = oidc_svc.CALLBACK_PATH
    return cfg


@router.get("/oidc")
async def get_oidc_settings(
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Get OIDC/SSO configuration (client secret masked)."""
    return _oidc_public_view(db)


@router.put("/oidc")
async def save_oidc_settings(
    data: OIDCSettings,
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Save OIDC/SSO configuration. The client secret is stored encrypted."""
    from app.services import oidc as oidc_svc
    from app.core.security import encrypt_data

    existing = oidc_svc.load_settings(db)
    new = data.model_dump()
    try:
        provider_url = oidc_svc.validate_issuer_url(new["provider_url"]) if (new.get("provider_url") or "").strip() else ""
        callback_url = oidc_svc.validate_callback_url(new["callback_url"]) if (new.get("callback_url") or "").strip() else ""
        scopes = oidc_svc.validate_scopes(new.get("scopes") or "")
    except ValueError as e:
        raise api_error(400, 'Request failed: save oidc settings', e)
    client_id = (new.get("client_id") or "").strip()
    display_name = (new.get("display_name") or "").strip()
    if len(display_name) > 64 or len(client_id) > 255:
        raise HTTPException(status_code=400, detail="Display name or client ID is too long")
    if new.get("enabled") and not (provider_url and client_id and callback_url):
        raise HTTPException(status_code=400,
                            detail="Issuer URL, client ID and callback URL are required to enable single sign-on")

    secret = new.get("client_secret") or ""
    if secret.startswith("****"):
        secret = existing.get("client_secret", "")

    stored = {
        "enabled": bool(new.get("enabled")),
        "display_name": display_name,
        "provider_url": provider_url,
        "client_id": client_id,
        "scopes": scopes,
        "callback_url": callback_url,
        "allow_email_linking": bool(new.get("allow_email_linking")),
        "client_secret_enc": encrypt_data(secret) if secret else "",
    }
    _set_setting(db, "oidc_settings", json.dumps(stored), "OIDC/SSO provider configuration")
    oidc_svc.clear_caches()
    logger.info(f"OIDC settings updated by {current_user.username}")
    try:
        from app.api.audit import log_audit_event
        log_audit_event(db, action="oidc_settings_updated", user_id=current_user.id,
                        resource_type="settings",
                        details={"enabled": stored["enabled"], "provider_url": provider_url,
                                 "client_id": client_id, "callback_url": callback_url,
                                 "allow_email_linking": stored["allow_email_linking"]})
    except Exception:
        pass
    return {"success": True}


@router.get("/oidc/links")
async def list_oidc_links(
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Depl0y accounts linked to a single sign-on identity."""
    from app.models.database import UserOidcIdentity, User
    rows = (db.query(UserOidcIdentity, User.username)
            .join(User, User.id == UserOidcIdentity.user_id)
            .order_by(User.username).all())
    return [{
        "id": r.id, "user_id": r.user_id, "username": username, "issuer": r.issuer,
        "subject": r.subject, "email": r.email, "linked_via": r.linked_via,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "last_login": r.last_login.isoformat() if r.last_login else None,
    } for r, username in rows]


@router.delete("/oidc/links/{link_id}")
async def delete_oidc_link(
    link_id: int,
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Unlink a single sign-on identity from its Depl0y account."""
    from app.models.database import UserOidcIdentity
    row = db.query(UserOidcIdentity).filter(UserOidcIdentity.id == link_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Link not found")
    details = {"user_id": row.user_id, "issuer": row.issuer, "subject": row.subject}
    db.delete(row)
    db.commit()
    try:
        from app.api.audit import log_audit_event
        log_audit_event(db, action="oidc_identity_unlinked", user_id=current_user.id,
                        resource_type="user", resource_id=details["user_id"], details=details)
    except Exception:
        pass
    return {"success": True}


# ── Aggregated get/save for the Integrations.vue UI ──────────────────────────

@router.get("/all")
async def get_all_integration_settings(
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Return all integration settings in one call (Slack, PagerDuty, InfluxDB, OIDC)."""
    # Slack
    slack_url = _get_setting(db, "slack_webhook_url")
    slack_channel = _get_setting(db, "slack_channel")
    try:
        slack_events = json.loads(_get_setting(db, "slack_events", "[]"))
    except Exception:
        slack_events = []
    masked_slack_url = ""
    if slack_url:
        parts = slack_url.rsplit("/", 1)
        masked_slack_url = (parts[0] + "/****" + parts[1][-4:]) if len(parts) > 1 and len(parts[1]) > 8 else "https://…/****"

    # PagerDuty
    pd_raw = _get_setting(db, "pagerduty_settings", "{}")
    try:
        pd = json.loads(pd_raw)
    except Exception:
        pd = {}
    for k in ("integration_key", "routing_key"):
        v = pd.get(k, "")
        if v and len(v) > 8:
            pd[k] = "****" + v[-4:]

    # InfluxDB
    from app.services import influx_export
    influx = influx_export.public_settings(db)

    # OIDC
    oidc = _oidc_public_view(db)

    return {
        "slack": {
            "webhook_url": masked_slack_url,
            "channel": slack_channel,
            "events": slack_events,
            "configured": bool(slack_url),
        },
        "pagerduty": pd,
        "influxdb": influx,
        "oidc": oidc,
    }

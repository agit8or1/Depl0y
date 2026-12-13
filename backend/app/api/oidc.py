"""OpenID Connect single sign-on (authorization-code flow with PKCE).

    GET /api/v1/auth/oidc/config    public: {enabled, display_name} for the login page
    GET /api/v1/auth/oidc/login     starts the flow: binds state/nonce/PKCE to the
                                    browser (encrypted HttpOnly cookie) and redirects
                                    to the provider
    GET /api/v1/auth/oidc/callback  the redirect URI registered with the provider

Only existing Depl0y accounts can sign in. An identity (issuer + subject) is
matched against the accounts it has been linked to; the first sign-in may link
it by e-mail address only when the administrator enabled that and the provider
asserts email_verified. After that, sign-in follows the password login exactly:
IP allowlist, IP and account lockouts, inactive accounts, the TOTP second step
(POST /auth/2fa/login) when the user has 2FA, the mandatory-2FA policy, the
refresh-token cookie, login_attempts and audit entries.

The browser comes back to the SPA at /login/oidc with the outcome in the URL
fragment (never sent to a server): #status=ok, #status=2fa&temp_token=..., or
#error=<code>. On success the refresh token is already in its httpOnly cookie
and the SPA trades it for an access token as on any page load.
"""
import hmac
import logging
import secrets
from datetime import datetime, timedelta
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.logsafe import log_safe
from app.models import User
from app.models.database import UserOidcIdentity
from app.services import oidc as svc
from app.api import auth as auth_api
from app.core.timeutil import utcnow

logger = logging.getLogger(__name__)
router = APIRouter()

SPA_CALLBACK = "/login/oidc"


def _client(request: Request):
    return (request.client.host if request.client else "unknown",
            request.headers.get("user-agent", ""))


def _to_spa(fragment: str) -> RedirectResponse:
    resp = RedirectResponse(f"{SPA_CALLBACK}#{fragment}", status_code=302)
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _audit(db: Session, action: str, user_id: Optional[int], details: dict, ip: str, ua: str,
           success: bool) -> None:
    try:
        from app.api.audit import log_audit_event
        log_audit_event(db, action=action, user_id=user_id, resource_type="user", details=details,
                        ip_address=ip, user_agent=ua, success=success)
    except Exception:
        pass


def _fail(db: Session, code: str, ip: str, ua: str, *, user: Optional[User] = None,
          attempted: str = "", count: bool = False, detail: str = "") -> RedirectResponse:
    """Refuse a sign-in: log, record, and send the browser back with a fixed error code."""
    logger.warning('OIDC sign-in refused (%s) from %s%s', log_safe(code), log_safe(ip), log_safe(f': {detail}' if detail else ''))
    attempted = (attempted or (user.username if user else "") or "(oidc)")[:100]
    ip_now_blocked = auth_api._ip_check_and_record_failure(ip) if count else False
    auth_api._record_login_attempt(db, user.id if user else None, attempted, ip, ua, False, f"oidc_{code}")
    _audit(db, "login_failed", user.id if user else None,
           {"username": attempted, "method": "oidc", "reason": code}, ip, ua, False)
    if ip_now_blocked:
        _audit(db, "login_ip_blocked", None,
               {"username": attempted, "ip": ip,
                "reason": f"IP blocked after {auth_api._IP_FAIL_MAX} failed attempts"}, ip, ua, False)
        code = "ip_blocked"
    return _to_spa("error=" + code)


@router.get("/config")
async def oidc_public_config(db: Session = Depends(get_db)):
    """Whether to show the single sign-on button, and its label. Nothing else."""
    cfg = svc.load_settings(db)
    enabled = svc.is_configured(cfg)
    return {"enabled": enabled, "display_name": svc.display_name(cfg) if enabled else ""}


@router.get("/login")
async def oidc_login(request: Request, next: Optional[str] = None, db: Session = Depends(get_db)):
    cfg = svc.load_settings(db)
    if not svc.is_configured(cfg):
        return _to_spa("error=not_configured")
    ip, ua = _client(request)
    if auth_api._check_ip_allowlist(db, ip):
        return _to_spa("error=ip_not_allowed")
    if auth_api._ip_is_blocked(ip):
        return _to_spa("error=ip_blocked")
    try:
        # Network calls run off the event loop.
        doc = await run_in_threadpool(svc.discover, cfg["provider_url"])
    except (svc.OIDCError, ValueError) as e:
        logger.error("OIDC discovery failed: %s", e)
        return _to_spa("error=discovery_failed")

    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier, challenge = svc.new_pkce()
    resp = RedirectResponse(svc.authorization_url(doc, cfg, state, nonce, challenge), status_code=302)
    resp.headers["Cache-Control"] = "no-store"
    resp.set_cookie(
        svc.FLOW_COOKIE,
        svc.seal_flow({"state": state, "nonce": nonce, "verifier": verifier,
                       "next": svc.safe_next_path(next),
                       "iss": cfg["provider_url"], "cid": cfg["client_id"]}),
        max_age=svc.FLOW_TTL, path=svc.FLOW_COOKIE_PATH, httponly=True,
        # Lax, not Strict: the provider sends the browser back with a cross-site
        # top-level GET, on which Strict cookies are withheld.
        samesite="lax", secure=svc.cookie_secure(cfg),
    )
    return resp


@router.get("/callback")
async def oidc_callback(
    request: Request,
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
):
    cfg = svc.load_settings(db)
    flow = svc.open_flow(request.cookies.get(svc.FLOW_COOKIE))
    resp = await _callback(request, db, cfg, flow, code, state, error)
    # The flow cookie is single-use, whatever the outcome.
    resp.delete_cookie(svc.FLOW_COOKIE, path=svc.FLOW_COOKIE_PATH, httponly=True, samesite="lax",
                       secure=svc.cookie_secure(cfg))
    return resp


async def _callback(request: Request, db: Session, cfg: dict, flow: Optional[dict], code: Optional[str],
              state: Optional[str], error: Optional[str]) -> RedirectResponse:
    ip, ua = _client(request)
    if not svc.is_configured(cfg):
        return _to_spa("error=not_configured")
    if auth_api._check_ip_allowlist(db, ip):
        return _to_spa("error=ip_not_allowed")
    if auth_api._ip_is_blocked(ip):
        _audit(db, "login_blocked_ip", None, {"method": "oidc", "reason": "ip_blocked"}, ip, ua, False)
        return _to_spa("error=ip_blocked")

    # The state must come back to the browser that started the flow.
    if (not flow or not state
            or not hmac.compare_digest(state.encode(), flow["state"].encode())
            or flow.get("iss") != cfg["provider_url"] or flow.get("cid") != cfg["client_id"]):
        return _fail(db, "bad_state", ip, ua)
    next_path = svc.safe_next_path(flow.get("next"))
    if error:
        # access_denied etc. The value is logged, never reflected to the page.
        return _fail(db, "idp_error", ip, ua, detail=str(error)[:100])
    if not code:
        return _fail(db, "missing_code", ip, ua)

    def _verify():
        doc = svc.discover(cfg["provider_url"])
        tokens = svc.exchange_code(doc, cfg, code, flow["verifier"])
        return svc.validate_id_token(tokens["id_token"], doc, cfg, flow["nonce"])

    try:
        claims = await run_in_threadpool(_verify)
    except svc.OIDCError as e:
        return _fail(db, e.code, ip, ua, count=(e.code == "invalid_token"), detail=e.detail)
    except ValueError as e:
        return _fail(db, "discovery_failed", ip, ua, detail=str(e))

    iss, sub = claims["iss"], claims["sub"]
    email = claims.get("email") if isinstance(claims.get("email"), str) else ""
    attempted = email or f"oidc:{sub}"

    identity = db.query(UserOidcIdentity).filter(
        UserOidcIdentity.issuer == iss, UserOidcIdentity.subject == sub).first()
    user = identity.user if identity else None
    link_by_email = False
    if user is None:
        # First sign-in of this identity: link it by e-mail only if the admin
        # allowed that and the provider vouches for the address.
        if not (cfg.get("allow_email_linking") and claims.get("email_verified") is True and email):
            return _fail(db, "unknown_user", ip, ua, attempted=attempted, count=True,
                         detail=f"no account linked to {iss} {sub}")
        matches = db.query(User).filter(func.lower(User.email) == email.lower()).all()
        if len(matches) != 1:
            return _fail(db, "unknown_user", ip, ua, attempted=attempted, count=True,
                         detail=f"{len(matches)} accounts with e-mail {email}")
        user = matches[0]
        other = db.query(UserOidcIdentity).filter(
            UserOidcIdentity.user_id == user.id, UserOidcIdentity.issuer == iss).first()
        if other is not None:
            # The account is already linked to a different identity at this provider.
            return _fail(db, "already_linked", ip, ua, user=user, count=True,
                         detail=f"{user.username} is linked to another subject")
        link_by_email = True

    lockout_msg = auth_api._check_account_lockout(db, user.username)
    if lockout_msg:
        return _fail(db, "account_locked", ip, ua, user=user, detail=lockout_msg)
    if not user.is_active:
        return _fail(db, "account_disabled", ip, ua, user=user)

    now = utcnow()
    if link_by_email:
        identity = UserOidcIdentity(user_id=user.id, issuer=iss, subject=sub, email=email[:255],
                                    linked_via="email", created_at=now)
        db.add(identity)
        db.commit()
        _audit(db, "oidc_identity_linked", user.id,
               {"username": user.username, "issuer": iss, "subject": sub, "email": email,
                "linked_via": "email"}, ip, ua, True)
    identity.last_login = now
    db.commit()

    frag_next = "&next=" + quote(next_path, safe="")
    if user.totp_enabled:
        # Same second step as after a password: POST /auth/2fa/login with this token.
        auth_api._cleanup_temp_tokens()
        temp_token = secrets.token_urlsafe(32)
        auth_api._temp_tokens[temp_token] = {
            "username": user.username,
            "ip_address": ip,
            "user_agent": ua,
            "first_factor": "oidc",
            "expires_at": now + timedelta(seconds=auth_api._TEMP_TOKEN_TTL),
        }
        return _to_spa("status=2fa&temp_token=" + quote(temp_token, safe="") + frag_next)

    auth_api._clear_failed_attempts(db, user.username)
    auth_api._ip_clear_failures(ip)
    auth_api._record_login_attempt(db, user.id, user.username, ip, ua, True, None)
    _audit(db, "login", user.id, {"username": user.username, "method": "oidc", "issuer": iss}, ip, ua, True)
    result = auth_api._finalize_login(db, user, ip, ua)
    resp = _to_spa("status=ok" + frag_next)
    auth_api._set_refresh_cookie(resp, request, result["refresh_token"])
    return resp

"""OIDC single sign-on against a fake identity provider.

The provider is simulated in-process: discovery and the token endpoint replace
app.services.oidc.requests, and the JWKS is served through PyJWKClient.fetch_data,
so PyJWKClient's own key lookup and rotation logic still runs. ID tokens are
signed with a locally generated RSA key.
"""
import base64
import hashlib
import json
import time
from datetime import datetime, timedelta
from urllib.parse import parse_qs, unquote, urlparse

import jwt
import pyotp
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.api import auth as auth_api
from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.core.security import create_access_token
from app.models.database import AuditLog, Base, SystemSettings, User, UserOidcIdentity, UserRole
from app.models.security import AccountLockout, LoginAttempt
from app.services import oidc as svc
from app.core.timeutil import utcnow

API = "/api/v1"
ISSUER = "https://idp.example.test/realms/lab"
CLIENT_ID = "depl0y"
CLIENT_SECRET = "s3cr3t-client-secret-value-for-tests-0001"  # >= 32 bytes (HS256 key in the alg-confusion test)
CALLBACK = "https://depl0y.example.test/api/v1/auth/oidc/callback"


def _jwk(key, kid):
    d = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    d.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return d


class FakeIdP:
    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = "k1"
        self.jwks = {"keys": [_jwk(self.key, self.kid)]}
        self.jwks_fetches = 0
        self.authorize = None     # query of the last authorize redirect
        self.token_requests = []
        self.claims = {}          # overrides / additions for the next ID token
        self.drop_claims = set()
        self.header = {}
        self.sign = None          # custom signer: f(claims, idp) -> token

    def discovery(self):
        return {
            "issuer": ISSUER,
            "authorization_endpoint": ISSUER + "/protocol/openid-connect/auth",
            "token_endpoint": ISSUER + "/protocol/openid-connect/token",
            "jwks_uri": ISSUER + "/protocol/openid-connect/certs",
            "id_token_signing_alg_values_supported": ["RS256"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post"],
        }

    def id_token(self, sub="user-123", email="alice@example.com", email_verified=True):
        now = int(time.time())
        claims = {"iss": ISSUER, "sub": sub, "aud": CLIENT_ID, "iat": now, "exp": now + 300,
                  "nonce": self.authorize["nonce"][0], "email": email, "email_verified": email_verified}
        claims.update(self.claims)
        for k in self.drop_claims:
            claims.pop(k, None)
        if self.sign:
            return self.sign(claims, self)
        return jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": self.kid, **self.header})

    # requests replacements
    def get(self, url, **kw):
        assert url == ISSUER + "/.well-known/openid-configuration"
        return _Resp(200, self.discovery())

    def post(self, url, data=None, auth=None, **kw):
        assert url == ISSUER + "/protocol/openid-connect/token"
        self.token_requests.append({"data": dict(data), "auth": auth})
        # PKCE: the verifier must hash to the challenge sent to /authorize.
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(data["code_verifier"].encode()).digest()).rstrip(b"=").decode()
        if challenge != self.authorize["code_challenge"][0] or data.get("code") != "good-code":
            return _Resp(400, {"error": "invalid_grant"})
        if auth != (CLIENT_ID, CLIENT_SECRET):
            return _Resp(401, {"error": "invalid_client"})
        return _Resp(200, {"access_token": "at", "token_type": "Bearer", "id_token": self.next_token})


class _Resp:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body

    def json(self):
        return self._body


@pytest.fixture
def idp(monkeypatch):
    fake = FakeIdP()
    fake.next_token = None
    monkeypatch.setattr(svc.requests, "get", fake.get)
    monkeypatch.setattr(svc.requests, "post", fake.post)

    def fetch_data(client_self):
        fake.jwks_fetches += 1
        data = json.loads(json.dumps(fake.jwks))
        if client_self.jwk_set_cache is not None:
            client_self.jwk_set_cache.put(data)
        return data
    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", fetch_data)
    return fake


@pytest.fixture(autouse=True)
def db(monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    Base.metadata.drop_all(bind=engine)
    import app.models.security  # noqa: F401
    Base.metadata.create_all(bind=engine)
    svc.clear_caches()
    auth_api._ip_fail_tracker.clear()
    auth_api._temp_tokens.clear()
    s = SessionLocal()
    s.add(User(id=1, username="admin", email="admin@example.com", hashed_password="x", role=UserRole.ADMIN))
    s.add(User(id=2, username="alice", email="Alice@Example.com", hashed_password="x", role=UserRole.OPERATOR))
    s.commit()
    yield s
    s.close()


@pytest.fixture
def client():
    from app.main import app
    # https, so the Secure flow cookie (the callback URL is https) is sent back.
    return TestClient(app, base_url="https://depl0y.example.test")


def _admin():
    return {"Authorization": "Bearer " + create_access_token({"sub": "admin", "tv": 0})}


def _configure(client, **over):
    body = {"enabled": True, "display_name": "Lab IdP", "provider_url": ISSUER, "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET, "scopes": "openid email profile", "callback_url": CALLBACK,
            "allow_email_linking": False}
    body.update(over)
    r = client.put(f"{API}/integrations/oidc", json=body, headers=_admin())
    assert r.status_code == 200, r.text


def _link(db, user_id=2, sub="user-123"):
    db.add(UserOidcIdentity(user_id=user_id, issuer=ISSUER, subject=sub, email="alice@example.com"))
    db.commit()


def _start(client, idp, next_path="/vms"):
    r = client.get(f"{API}/auth/oidc/login", params={"next": next_path}, follow_redirects=False)
    assert r.status_code == 302, r.text
    loc = urlparse(r.headers["location"])
    assert f"{loc.scheme}://{loc.netloc}{loc.path}" == idp.discovery()["authorization_endpoint"]
    idp.authorize = parse_qs(loc.query)
    return r


def _callback(client, idp, code="good-code", state=None, **token_kw):
    if idp.next_token is None:
        idp.next_token = idp.id_token(**token_kw)
    st = state if state is not None else idp.authorize["state"][0]
    r = client.get(f"{API}/auth/oidc/callback", params={"code": code, "state": st}, follow_redirects=False)
    assert r.status_code == 302, r.text
    loc = r.headers["location"]
    assert loc.startswith("/login/oidc#")
    frag = {k: v[0] for k, v in parse_qs(loc.split("#", 1)[1]).items()}
    return r, frag


def _sso(client, idp, **kw):
    _start(client, idp)
    return _callback(client, idp, **kw)


def _audit(db, action):
    db.expire_all()
    return db.query(AuditLog).filter(AuditLog.action == action).all()


# ── settings ──────────────────────────────────────────────────────────────

def test_public_config_and_secret_handling(client, db):
    assert client.get(f"{API}/auth/oidc/config").json() == {"enabled": False, "display_name": ""}
    _configure(client)
    assert client.get(f"{API}/auth/oidc/config").json() == {"enabled": True, "display_name": "Lab IdP"}

    stored = json.loads(db.query(SystemSettings).filter(SystemSettings.key == "oidc_settings").one().value)
    assert "client_secret" not in stored and CLIENT_SECRET not in json.dumps(stored)
    assert stored["client_secret_enc"]

    got = client.get(f"{API}/integrations/oidc", headers=_admin()).json()
    assert got["client_secret"].startswith("****") and CLIENT_SECRET not in json.dumps(got)
    assert CLIENT_SECRET not in client.get(f"{API}/integrations/all", headers=_admin()).text

    # Saving the masked value back keeps the stored secret.
    _configure(client, client_secret=got["client_secret"], display_name="Other")
    assert svc.load_settings(db)["client_secret"] == CLIENT_SECRET


@pytest.mark.parametrize("field,value", [
    ("provider_url", "http://idp.example.test"),
    ("callback_url", "https://depl0y.example.test/elsewhere"),
    ("callback_url", "https://depl0y.example.test/api/v1/auth/oidc/callback?x=1"),
    ("callback_url", "javascript:alert(1)"),
    ("scopes", "openid bad\"scope"),
])
def test_settings_validation(client, field, value):
    body = {"enabled": True, "provider_url": ISSUER, "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
            "callback_url": CALLBACK, field: value}
    assert client.put(f"{API}/integrations/oidc", json=body, headers=_admin()).status_code == 400


def test_settings_admin_only(client):
    viewer = {"Authorization": "Bearer " + create_access_token({"sub": "alice", "tv": 0})}
    assert client.get(f"{API}/integrations/oidc", headers=viewer).status_code == 403
    assert client.put(f"{API}/integrations/oidc", json={}, headers=viewer).status_code == 403


# ── happy path ────────────────────────────────────────────────────────────

def test_happy_path_logs_in_like_password_login(client, idp, db):
    _configure(client)
    _link(db)
    r = _start(client, idp)
    q = idp.authorize
    assert q["response_type"] == ["code"] and q["client_id"] == [CLIENT_ID]
    assert q["redirect_uri"] == [CALLBACK]          # from the settings, not the Host header
    assert q["code_challenge_method"] == ["S256"] and q["nonce"][0] and q["state"][0]
    flow_cookie = r.cookies.get(svc.FLOW_COOKIE) or client.cookies.get(svc.FLOW_COOKIE)
    assert flow_cookie and q["state"][0] not in flow_cookie   # sealed, not readable
    set_cookie = r.headers["set-cookie"].lower()
    assert "httponly" in set_cookie and "samesite=lax" in set_cookie and "secure" in set_cookie

    r, frag = _callback(client, idp)
    assert frag == {"status": "ok", "next": "/vms"}
    assert idp.token_requests[-1]["data"]["redirect_uri"] == CALLBACK
    # Refresh cookie as after a password login; the SPA trades it for an access token.
    assert "depl0y_refresh=" in r.headers.get("set-cookie", "")
    tok = client.post(f"{API}/auth/refresh")
    assert tok.status_code == 200, tok.text
    me = client.get(f"{API}/auth/me", headers={"Authorization": "Bearer " + tok.json()["access_token"]})
    assert me.json()["username"] == "alice"

    entries = _audit(db, "login")
    assert len(entries) == 1 and entries[0].user_id == 2 and entries[0].details["method"] == "oidc"
    att = db.query(LoginAttempt).filter(LoginAttempt.success == True).all()  # noqa: E712
    assert [a.user_id for a in att] == [2]
    assert db.query(UserOidcIdentity).one().last_login is not None

    # The flow cookie is single-use: replaying the callback fails.
    idp.next_token = None
    _, frag = _callback(client, idp)
    assert frag == {"error": "bad_state"}


def test_jwks_key_rotation(client, idp, db):
    _configure(client)
    _link(db)
    _, frag = _sso(client, idp)
    assert frag["status"] == "ok"
    # The provider rotates to a new key with a new kid; PyJWKClient refetches once.
    idp.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    idp.kid = "k2"
    idp.jwks = {"keys": [_jwk(idp.key, "k2")]}
    import app.services.oidc as m
    m.jwks_client(idp.discovery()["jwks_uri"]).cooldown_duration = 0
    idp.next_token = None
    fetches = idp.jwks_fetches
    _, frag = _sso(client, idp)
    assert frag["status"] == "ok" and idp.jwks_fetches == fetches + 1


@pytest.mark.parametrize("raw,expected", [
    ("/vms/3?tab=x", "/vms/3?tab=x"),
    ("https://evil.example/", "/"),
    ("//evil.example/", "/"),
    ("/\\evil.example", "/"),
    ("/api/v1/auth/logout", "/"),
    ("javascript:alert(1)", "/"),
    ("/ok\r\nSet-Cookie: x", "/"),
])
def test_next_path_is_same_origin_relative(raw, expected):
    assert svc.safe_next_path(raw) == expected


# ── refusals ──────────────────────────────────────────────────────────────

def _refused(client, idp, db, expect, **kw):
    _, frag = _sso(client, idp, **kw)
    assert frag == {"error": expect}
    assert "depl0y_refresh" not in client.cookies
    f = _audit(db, "login_failed")
    assert f and f[-1].details["method"] == "oidc" and f[-1].details["reason"] == expect
    return frag


def test_bad_state(client, idp, db):
    _configure(client)
    _link(db)
    _start(client, idp)
    idp.next_token = idp.id_token()
    _, frag = _callback(client, idp, state="forged-state")
    assert frag == {"error": "bad_state"}
    assert idp.token_requests == []               # the code is never redeemed
    assert _audit(db, "login_failed")[-1].details["reason"] == "bad_state"


def test_callback_without_flow_cookie(client, idp, db):
    _configure(client)
    _link(db)
    _start(client, idp)
    client.cookies.clear()
    idp.next_token = idp.id_token()
    _, frag = _callback(client, idp)
    assert frag == {"error": "bad_state"}


def test_bad_nonce(client, idp, db):
    _configure(client)
    _link(db)
    idp.claims = {"nonce": "attacker-nonce"}
    _refused(client, idp, db, "invalid_token")


def test_missing_nonce(client, idp, db):
    _configure(client)
    _link(db)
    idp.drop_claims = {"nonce"}
    _refused(client, idp, db, "invalid_token")


def test_wrong_audience(client, idp, db):
    _configure(client)
    _link(db)
    idp.claims = {"aud": "some-other-client"}
    _refused(client, idp, db, "invalid_token")


def test_multiple_audiences_need_azp(client, idp, db):
    _configure(client)
    _link(db)
    idp.claims = {"aud": [CLIENT_ID, "other"]}
    _refused(client, idp, db, "invalid_token")


def test_wrong_issuer(client, idp, db):
    _configure(client)
    _link(db)
    idp.claims = {"iss": "https://evil.example.test/realms/lab"}
    _refused(client, idp, db, "invalid_token")


def test_expired_token(client, idp, db):
    _configure(client)
    _link(db)
    now = int(time.time())
    idp.claims = {"iat": now - 400, "exp": now - svc.LEEWAY - 5}
    _refused(client, idp, db, "invalid_token")


def test_small_clock_skew_is_tolerated(client, idp, db):
    _configure(client)
    _link(db)
    now = int(time.time())
    idp.claims = {"iat": now + 20, "exp": now - 20}  # within LEEWAY both ways
    _, frag = _sso(client, idp)
    assert frag["status"] == "ok"


def test_token_issued_in_the_future_refused(client, idp, db):
    _configure(client)
    _link(db)
    now = int(time.time())
    idp.claims = {"iat": now + 3600, "exp": now + 7200}
    _refused(client, idp, db, "invalid_token")


def test_alg_none_refused(client, idp, db):
    _configure(client)
    _link(db)

    def unsigned(claims, _idp):
        h = base64.urlsafe_b64encode(json.dumps({"alg": "none", "kid": "k1"}).encode()).rstrip(b"=")
        p = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=")
        return (h + b"." + p + b".").decode()
    idp.sign = unsigned
    _refused(client, idp, db, "invalid_token")


def test_hs256_key_confusion_refused(client, idp, db):
    """HS256 signed with the RSA public key (or the client secret) is refused."""
    from cryptography.hazmat.primitives import serialization
    _configure(client)
    _link(db)
    pem = idp.key.public_key().public_bytes(serialization.Encoding.PEM,
                                            serialization.PublicFormat.SubjectPublicKeyInfo)

    def hs256(claims, _idp):
        header = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "kid": "k1", "typ": "JWT"}).encode()).rstrip(b"=")
        payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=")
        import hmac as _h
        sig = base64.urlsafe_b64encode(_h.new(pem, header + b"." + payload, hashlib.sha256).digest()).rstrip(b"=")
        return (header + b"." + payload + b"." + sig).decode()
    idp.sign = hs256
    _refused(client, idp, db, "invalid_token")

    idp.next_token = None
    idp.sign = lambda claims, _idp: jwt.encode(claims, CLIENT_SECRET, algorithm="HS256", headers={"kid": "k1"})
    _refused(client, idp, db, "invalid_token")


def test_token_signed_by_unknown_key_refused(client, idp, db):
    _configure(client)
    _link(db)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    idp.sign = lambda claims, _idp: jwt.encode(claims, other, algorithm="RS256", headers={"kid": "k1"})
    _refused(client, idp, db, "invalid_token")


def test_unknown_user_refused(client, idp, db):
    _configure(client, allow_email_linking=False)
    _refused(client, idp, db, "unknown_user")
    assert db.query(UserOidcIdentity).count() == 0
    assert db.query(User).count() == 2            # no account is ever created
    att = db.query(LoginAttempt).all()
    assert att and att[-1].success is False and att[-1].failure_reason == "oidc_unknown_user"


def test_unknown_email_refused_even_with_linking(client, idp, db):
    _configure(client, allow_email_linking=True)
    _refused(client, idp, db, "unknown_user", email="nobody@example.com")
    assert db.query(User).count() == 2


# ── linking by e-mail ─────────────────────────────────────────────────────

def test_email_linking_when_enabled_and_verified(client, idp, db):
    _configure(client, allow_email_linking=True)
    _, frag = _sso(client, idp, email="alice@example.com")   # case differs from the account
    assert frag["status"] == "ok"
    link = db.query(UserOidcIdentity).one()
    assert (link.user_id, link.issuer, link.subject, link.linked_via) == (2, ISSUER, "user-123", "email")
    assert _audit(db, "oidc_identity_linked")
    # Next time the link is used even with linking switched off.
    _configure(client, allow_email_linking=False)
    idp.next_token = None
    _, frag = _sso(client, idp, email="changed@example.com")
    assert frag["status"] == "ok"


def test_email_linking_requires_email_verified(client, idp, db):
    _configure(client, allow_email_linking=True)
    _refused(client, idp, db, "unknown_user", email_verified=False)
    idp.next_token = None
    _refused(client, idp, db, "unknown_user", email_verified="true")   # only a real boolean counts
    assert db.query(UserOidcIdentity).count() == 0


def test_email_linking_off_by_default(client, idp, db):
    _configure(client)
    _refused(client, idp, db, "unknown_user")
    assert db.query(UserOidcIdentity).count() == 0


def test_email_linking_never_moves_an_existing_link(client, idp, db):
    _configure(client, allow_email_linking=True)
    _link(db, user_id=2, sub="the-real-alice")
    _refused(client, idp, db, "already_linked", sub="someone-else")
    assert db.query(UserOidcIdentity).one().subject == "the-real-alice"


def test_link_removed_with_user(client, idp, db):
    _link(db)
    db.delete(db.query(User).filter(User.id == 2).one())
    db.commit()
    assert db.query(UserOidcIdentity).count() == 0


def test_admin_can_list_and_unlink(client, idp, db):
    _link(db)
    rows = client.get(f"{API}/integrations/oidc/links", headers=_admin()).json()
    assert [(r["username"], r["subject"]) for r in rows] == [("alice", "user-123")]
    assert client.delete(f"{API}/integrations/oidc/links/{rows[0]['id']}", headers=_admin()).status_code == 200
    assert db.query(UserOidcIdentity).count() == 0
    assert _audit(db, "oidc_identity_unlinked")


# ── 2FA, lockouts, policy ─────────────────────────────────────────────────

def test_totp_required_after_oidc(client, idp, db):
    secret = pyotp.random_base32()
    db.query(User).filter(User.id == 2).update({"totp_enabled": True, "totp_secret": secret})
    db.commit()
    _configure(client)
    _link(db)
    r, frag = _sso(client, idp)
    assert frag["status"] == "2fa" and frag["temp_token"] and frag["next"] == "/vms"
    assert "depl0y_refresh" not in r.headers.get("set-cookie", "")   # no session yet
    assert not _audit(db, "login")

    bad = client.post(f"{API}/auth/2fa/login", json={"temp_token": frag["temp_token"], "totp_code": "000000"})
    assert bad.status_code == 401
    ok = client.post(f"{API}/auth/2fa/login",
                     json={"temp_token": frag["temp_token"], "totp_code": pyotp.TOTP(secret).now()})
    assert ok.status_code == 200, ok.text
    entry = _audit(db, "login")[-1]
    assert entry.details["method"] == "2fa" and entry.details["first_factor"] == "oidc"


def test_mandatory_2fa_policy_still_applies(client, idp, db):
    _configure(client)
    _link(db)
    db.add(SystemSettings(key="require_totp", value="all"))
    db.commit()
    _, frag = _sso(client, idp)
    assert frag["status"] == "ok"
    access = client.post(f"{API}/auth/refresh").json()["access_token"]
    h = {"Authorization": "Bearer " + access}
    assert client.get(f"{API}/auth/me", headers=h).status_code == 200
    r = client.get(f"{API}/integrations/oidc/links", headers=h)
    assert r.status_code == 403 and r.json()["detail"] == "totp_enrollment_required"


def test_locked_account_refused(client, idp, db):
    db.add(AccountLockout(username="alice", locked_until=utcnow() + timedelta(minutes=10),
                          reason="test", failed_attempts=5))
    db.commit()
    _configure(client)
    _link(db)
    _refused(client, idp, db, "account_locked")


def test_inactive_account_refused(client, idp, db):
    db.query(User).filter(User.id == 2).update({"is_active": False})
    db.commit()
    _configure(client)
    _link(db)
    _refused(client, idp, db, "account_disabled")


def test_repeated_failures_block_the_ip(client, idp, db):
    _configure(client)
    for _ in range(auth_api._IP_FAIL_MAX - 1):
        idp.next_token = None
        _refused(client, idp, db, "unknown_user")
    idp.next_token = None
    _, frag = _sso(client, idp)
    assert frag == {"error": "ip_blocked"}
    assert _audit(db, "login_ip_blocked")
    # Blocked for password login too, and for a correctly linked SSO identity.
    assert client.post(f"{API}/auth/login", json={"username": "alice", "password": "x"}).status_code == 429
    _link(db)
    r = client.get(f"{API}/auth/oidc/login", follow_redirects=False)
    assert r.headers["location"] == "/login/oidc#error=ip_blocked"


def test_ip_allowlist_applies(client, idp, db):
    db.add(SystemSettings(key="ip_allowlist", value="10.99.0.0/16"))
    db.commit()
    _configure(client)
    r = client.get(f"{API}/auth/oidc/login", follow_redirects=False)
    assert r.headers["location"] == "/login/oidc#error=ip_not_allowed"


def test_idp_error_is_not_reflected(client, idp, db):
    _configure(client)
    _start(client, idp)
    r = client.get(f"{API}/auth/oidc/callback",
                   params={"error": "<script>alert(1)</script>", "state": idp.authorize["state"][0]},
                   follow_redirects=False)
    assert r.headers["location"] == "/login/oidc#error=idp_error"


def test_disabled_sso_refuses_flow(client, idp, db):
    r = client.get(f"{API}/auth/oidc/login", follow_redirects=False)
    assert r.headers["location"] == "/login/oidc#error=not_configured"


def test_discovery_issuer_mismatch_refused(client, idp, db, monkeypatch):
    _configure(client)
    monkeypatch.setattr(idp, "discovery", lambda: {**FakeIdP.discovery(idp), "issuer": "https://evil.example.test"})
    r = client.get(f"{API}/auth/oidc/login", follow_redirects=False)
    assert r.headers["location"] == "/login/oidc#error=discovery_failed"

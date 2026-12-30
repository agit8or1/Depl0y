"""OpenID Connect single sign-on: settings, discovery, PKCE and ID-token checks.

The HTTP flow (authorize redirect, callback, login) lives in app/api/oidc.py.
This module has no FastAPI dependencies so the checks can be tested directly.

Security decisions:
  - Authorization-code flow with PKCE (S256), state and nonce.
  - The ID token is verified against the issuer's JWKS (PyJWKClient, cached,
    refetched once on an unknown key id so key rotation works), with an
    allow-list of asymmetric algorithms: never "none", never HMAC (a client
    secret must not be usable to mint ID tokens, and an RSA public key must
    never be accepted as an HMAC secret).
  - iss must equal the issuer from discovery, which must match the configured
    issuer; aud must contain the client id (and azp must be the client id when
    present or when there are several audiences); exp/iat are checked with
    LEEWAY seconds of clock skew; the nonce must match the one bound to the
    browser.
  - The client secret is stored Fernet-encrypted (encrypt_data), like the other
    stored credentials, and never returned by the API.
"""
from __future__ import annotations

import base64
from app.core.errors import InvalidInput
import hashlib
import hmac
import json
import logging
import re
import secrets
import threading
import time
from typing import Any, Dict, Optional, Tuple
from urllib.parse import quote, urlencode, urlparse

import jwt
import requests
from jwt import PyJWKClient

logger = logging.getLogger(__name__)

SETTINGS_KEY = "oidc_settings"
CALLBACK_PATH = "/api/v1/auth/oidc/callback"

# Asymmetric signature algorithms only. The key type each one needs:
ALLOWED_ALGS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512")
_ALG_KTY = {"RS": "RSA", "PS": "RSA", "ES": "EC"}

LEEWAY = 60                # seconds of clock skew allowed on exp/iat
MAX_ID_TOKEN_AGE = 600     # an ID token issued longer ago than this is refused
HTTP_TIMEOUT = 10
DISCOVERY_TTL = 3600
JWKS_LIFESPAN = 600        # cache the key set this long
JWKS_COOLDOWN = 10         # at most one forced refetch (unknown kid) per this many seconds

_SCOPE_RE = re.compile(r"^[\x21\x23-\x5B\x5D-\x7E]+\Z")  # RFC 6749 scope-token


class OIDCError(Exception):
    """A refused sign-in. `code` is a short, fixed identifier that may be shown
    to the user; `detail` is for the log only."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


# ── Settings ─────────────────────────────────────────────────────────────────

DEFAULTS: Dict[str, Any] = {
    "enabled": False,
    "display_name": "",
    "provider_url": "",
    "client_id": "",
    "scopes": "openid email profile",
    "callback_url": "",
    "allow_email_linking": False,
}


def load_settings(db) -> Dict[str, Any]:
    """The stored OIDC settings with the client secret decrypted (key
    "client_secret"). Never return this dict from an API endpoint."""
    from app.models.database import SystemSettings
    from app.core.security import decrypt_data

    row = db.query(SystemSettings).filter(SystemSettings.key == SETTINGS_KEY).first()
    try:
        stored = json.loads(row.value) if row and row.value else {}
    except (TypeError, ValueError):
        stored = {}
    if not isinstance(stored, dict):
        stored = {}
    cfg = {k: stored.get(k, v) for k, v in DEFAULTS.items()}
    secret = ""
    if stored.get("client_secret_enc"):
        try:
            secret = decrypt_data(stored["client_secret_enc"])
        except Exception:
            logger.error("OIDC client secret could not be decrypted (ENCRYPTION_KEY changed?)")
            secret = ""
    elif stored.get("client_secret"):
        # Saved by a version that kept the secret in plain text; encrypted on the next save.
        secret = str(stored["client_secret"])
    cfg["client_secret"] = secret
    return cfg


def is_configured(cfg: Dict[str, Any]) -> bool:
    return bool(cfg.get("enabled") and cfg.get("provider_url") and cfg.get("client_id")
                and cfg.get("callback_url"))


def display_name(cfg: Dict[str, Any]) -> str:
    name = (cfg.get("display_name") or "").strip()
    if name:
        return name
    host = urlparse(cfg.get("provider_url") or "").hostname
    return host or "SSO"


def validate_issuer_url(url: str) -> str:
    url = (url or "").strip()
    p = urlparse(url)
    if p.scheme != "https" or not p.hostname or p.query or p.fragment or p.username or p.password:
        raise InvalidInput("Issuer URL must be an https:// URL without query, fragment or credentials", 400)
    return url


def validate_callback_url(url: str) -> str:
    """The redirect URI registered with the IdP. It comes from the settings,
    never from the request's Host header."""
    url = (url or "").strip()
    p = urlparse(url)
    if p.scheme not in ("https", "http") or not p.hostname or p.username or p.password:
        raise InvalidInput("Callback URL must be an absolute http(s):// URL", 400)
    if p.path != CALLBACK_PATH or p.query or p.fragment or p.params:
        raise InvalidInput(f"Callback URL must end in {CALLBACK_PATH} (no query or fragment)", 400)
    return url


def validate_scopes(scopes: str) -> str:
    tokens = (scopes or "").split()
    if not tokens:
        tokens = ["openid"]
    for t in tokens:
        if not _SCOPE_RE.match(t):
            raise InvalidInput(f"Invalid scope: {t!r}", 400)
    if "openid" not in tokens:
        tokens.insert(0, "openid")
    return " ".join(dict.fromkeys(tokens))


def cookie_secure(cfg: Dict[str, Any]) -> bool:
    return urlparse(cfg.get("callback_url") or "").scheme == "https"


# ── Next-path ────────────────────────────────────────────────────────────────

def safe_next_path(raw: Optional[str]) -> str:
    """A same-origin, relative SPA path to return to after sign-in, or "/".

    Refuses absolute and scheme-relative URLs ("//evil", "/\\evil"), anything
    with a scheme or control characters, and API paths."""
    if not raw or not isinstance(raw, str) or len(raw) > 512:
        return "/"
    if not raw.startswith("/") or raw.startswith("//") or raw.startswith("/\\"):
        return "/"
    if any(ord(c) < 0x21 or c in "\\" for c in raw):
        return "/"
    p = urlparse(raw)
    if p.scheme or p.netloc:
        return "/"
    if p.path.startswith("/api/") or p.path == "/api":
        return "/"
    return raw


# ── Discovery and keys ───────────────────────────────────────────────────────

_lock = threading.Lock()
_discovery_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_jwks_clients: Dict[str, PyJWKClient] = {}


def clear_caches() -> None:
    with _lock:
        _discovery_cache.clear()
        _jwks_clients.clear()


def _https_url(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    p = urlparse(value)
    return p.scheme == "https" and bool(p.hostname)


def discover(issuer: str) -> Dict[str, Any]:
    """Fetch and check /.well-known/openid-configuration (cached)."""
    issuer = validate_issuer_url(issuer)
    now = time.time()
    with _lock:
        hit = _discovery_cache.get(issuer)
        if hit and hit[0] > now:
            return hit[1]
    url = issuer.rstrip("/") + "/.well-known/openid-configuration"
    try:
        r = requests.get(url, timeout=HTTP_TIMEOUT, allow_redirects=False,
                         headers={"Accept": "application/json"})
    except requests.RequestException as e:
        raise OIDCError("discovery_failed", f"{url}: {e}")
    if r.status_code != 200:
        raise OIDCError("discovery_failed", f"{url}: HTTP {r.status_code}")
    try:
        doc = r.json()
    except ValueError:
        raise OIDCError("discovery_failed", f"{url}: not JSON")
    if not isinstance(doc, dict):
        raise OIDCError("discovery_failed", f"{url}: not a JSON object")
    # OpenID Connect Discovery 1.0 §4.3: the issuer in the document must be the
    # one we asked for. (A trailing slash difference is tolerated; tokens are
    # then checked against the document's exact value.)
    doc_issuer = doc.get("issuer")
    if not isinstance(doc_issuer, str) or doc_issuer.rstrip("/") != issuer.rstrip("/"):
        raise OIDCError("discovery_failed", f"issuer mismatch: {doc_issuer!r} != {issuer!r}")
    for k in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        if not _https_url(doc.get(k)):
            raise OIDCError("discovery_failed", f"{k} missing or not https")
    methods = doc.get("code_challenge_methods_supported")
    if isinstance(methods, list) and methods and "S256" not in methods:
        raise OIDCError("discovery_failed", "provider does not support PKCE S256")
    with _lock:
        _discovery_cache[issuer] = (now + DISCOVERY_TTL, doc)
    return doc


def jwks_client(jwks_uri: str) -> PyJWKClient:
    with _lock:
        client = _jwks_clients.get(jwks_uri)
        if client is None:
            client = PyJWKClient(jwks_uri, cache_jwk_set=True, lifespan=JWKS_LIFESPAN,
                                 cooldown_duration=JWKS_COOLDOWN, timeout=HTTP_TIMEOUT)
            _jwks_clients[jwks_uri] = client
        return client


# ── Authorization request ────────────────────────────────────────────────────

def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def new_pkce() -> Tuple[str, str]:
    """(code_verifier, S256 code_challenge) per RFC 7636."""
    verifier = secrets.token_urlsafe(64)  # 86 characters from the unreserved set
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def authorization_url(doc: Dict[str, Any], cfg: Dict[str, Any], state: str, nonce: str,
                      code_challenge: str) -> str:
    params = {
        "response_type": "code",
        "client_id": cfg["client_id"],
        "redirect_uri": cfg["callback_url"],
        "scope": validate_scopes(cfg.get("scopes") or ""),
        "state": state,
        "nonce": nonce,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    endpoint = doc["authorization_endpoint"]
    sep = "&" if urlparse(endpoint).query else "?"
    return endpoint + sep + urlencode(params, quote_via=quote)


# ── Token exchange ───────────────────────────────────────────────────────────

def exchange_code(doc: Dict[str, Any], cfg: Dict[str, Any], code: str, code_verifier: str) -> Dict[str, Any]:
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": cfg["callback_url"],
        "code_verifier": code_verifier,
    }
    auth = None
    secret = cfg.get("client_secret") or ""
    if secret:
        methods = doc.get("token_endpoint_auth_methods_supported")
        if not isinstance(methods, list) or not methods:
            methods = ["client_secret_basic"]  # the default per OIDC Discovery
        if "client_secret_basic" in methods:
            # RFC 6749 §2.3.1: form-encode both parts before Basic encoding.
            auth = (quote(cfg["client_id"], safe=""), quote(secret, safe=""))
        elif "client_secret_post" in methods:
            data["client_id"] = cfg["client_id"]
            data["client_secret"] = secret
        else:
            raise OIDCError("token_exchange_failed", f"no supported client auth method in {methods}")
    else:
        data["client_id"] = cfg["client_id"]  # public client: PKCE only
    try:
        r = requests.post(doc["token_endpoint"], data=data, auth=auth, timeout=HTTP_TIMEOUT,
                          allow_redirects=False, headers={"Accept": "application/json"})
    except requests.RequestException as e:
        raise OIDCError("token_exchange_failed", str(e))
    try:
        body = r.json()
    except ValueError:
        body = None
    if r.status_code != 200 or not isinstance(body, dict):
        err = body.get("error") if isinstance(body, dict) else None
        raise OIDCError("token_exchange_failed", f"HTTP {r.status_code} {err or ''}".strip())
    if not isinstance(body.get("id_token"), str):
        raise OIDCError("token_exchange_failed", "no id_token in the token response")
    return body


# ── ID token ─────────────────────────────────────────────────────────────────

def validate_id_token(id_token: str, doc: Dict[str, Any], cfg: Dict[str, Any], nonce: str) -> Dict[str, Any]:
    """Verify signature and claims; return the claims or raise OIDCError("invalid_token")."""
    try:
        header = jwt.get_unverified_header(id_token)
    except jwt.PyJWTError as e:
        raise OIDCError("invalid_token", f"unreadable header: {e}")
    alg = header.get("alg")
    if alg not in ALLOWED_ALGS:
        raise OIDCError("invalid_token", f"algorithm {alg!r} not allowed")
    supported = doc.get("id_token_signing_alg_values_supported")
    if isinstance(supported, list) and alg not in supported:
        raise OIDCError("invalid_token", f"algorithm {alg} not advertised by the provider")

    try:
        signing_key = jwks_client(doc["jwks_uri"]).get_signing_key_from_jwt(id_token)
    except jwt.PyJWKClientConnectionError as e:
        raise OIDCError("jwks_unavailable", str(e))
    except jwt.PyJWTError as e:
        raise OIDCError("invalid_token", f"no matching signing key: {e}")
    jwk_data = getattr(signing_key, "_jwk_data", {}) or {}
    if jwk_data.get("kty") != _ALG_KTY[alg[:2]]:
        raise OIDCError("invalid_token", f"key type {jwk_data.get('kty')!r} does not fit {alg}")
    if jwk_data.get("alg") and jwk_data["alg"] != alg:
        raise OIDCError("invalid_token", f"key is for {jwk_data['alg']}, token uses {alg}")
    if jwk_data.get("use") not in (None, "sig"):
        raise OIDCError("invalid_token", "key is not a signing key")

    try:
        claims = jwt.decode(
            id_token,
            signing_key.key,
            algorithms=[alg],
            audience=cfg["client_id"],
            issuer=doc["issuer"],
            leeway=LEEWAY,
            options={"require": ["iss", "sub", "aud", "exp", "iat"], "verify_signature": True},
        )
    except jwt.PyJWTError as e:
        raise OIDCError("invalid_token", f"{type(e).__name__}: {e}")

    aud = claims.get("aud")
    azp = claims.get("azp")
    if isinstance(aud, list) and len(aud) > 1 and azp is None:
        raise OIDCError("invalid_token", "several audiences and no azp")
    if azp is not None and azp != cfg["client_id"]:
        raise OIDCError("invalid_token", "azp is not this client")
    iat = claims.get("iat")
    if not isinstance(iat, (int, float)) or iat < time.time() - MAX_ID_TOKEN_AGE - LEEWAY:
        raise OIDCError("invalid_token", "token issued too long ago")
    token_nonce = claims.get("nonce")
    if not isinstance(token_nonce, str) or not hmac.compare_digest(token_nonce.encode(), nonce.encode()):
        raise OIDCError("invalid_token", "nonce mismatch")
    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub or len(sub) > 255:
        raise OIDCError("invalid_token", "bad sub")
    return claims


# ── Browser-bound flow state ─────────────────────────────────────────────────
# state, nonce, PKCE verifier and the return path travel in a short-lived,
# HttpOnly, SameSite=Lax cookie, encrypted with the app's Fernet key (so it can
# be neither read nor forged), and expire after FLOW_TTL seconds.

FLOW_COOKIE = "depl0y_oidc_flow"
FLOW_COOKIE_PATH = "/api/v1/auth/oidc"
FLOW_TTL = 600
_FLOW_PURPOSE = "depl0y-oidc-flow-v1"


def seal_flow(data: Dict[str, Any]) -> str:
    from app.core.security import cipher_suite
    payload = dict(data, p=_FLOW_PURPOSE)
    return cipher_suite.encrypt(json.dumps(payload, separators=(",", ":")).encode()).decode()


def open_flow(token: Optional[str]) -> Optional[Dict[str, Any]]:
    from app.core.security import cipher_suite
    if not token:
        return None
    try:
        data = json.loads(cipher_suite.decrypt(token.encode(), ttl=FLOW_TTL))
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("p") != _FLOW_PURPOSE:
        return None
    for k in ("state", "nonce", "verifier"):
        if not isinstance(data.get(k), str) or not data[k]:
            return None
    return data

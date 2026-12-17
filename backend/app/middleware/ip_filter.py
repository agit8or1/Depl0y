"""IP ban/allow list and GeoIP middleware"""
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from fastapi import status
import asyncio
import ipaddress
import logging
import threading
import time
import urllib.request
import json
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)

# In-memory GeoIP cache — uses ip-api.com (free, no key, no file)
_geoip_cache: dict = {}  # {ip: {"code": str|None, "ts": float}}
_CACHE_TTL = 86400  # 24 hours


def _get_country(ip: str) -> Optional[str]:
    """Return ISO 3166-1 alpha-2 country code via ip-api.com with 24h caching."""
    now = time.time()
    cached = _geoip_cache.get(ip)
    if cached and (now - cached["ts"]) < _CACHE_TTL:
        return cached["code"]
    code = None
    try:
        url = f"http://ip-api.com/json/{ip}?fields=status,countryCode"
        req = urllib.request.Request(url, headers={"User-Agent": "depl0y/1.0"})
        # Fixed host; `ip` is the connecting socket's address, already parsed by ipaddress.
        with urllib.request.urlopen(req, timeout=3) as resp:  # nosec B310
            data = json.loads(resp.read().decode())
            if data.get("status") == "success":
                code = data.get("countryCode")
    except Exception as e:
        logger.debug(f"GeoIP lookup failed for {ip}: {e}")
    _cache_put(ip, {"code": code, "ts": now})
    return code


# Every distinct client IP adds an entry (scanners, IPv6), so the cache is capped:
# expired entries go first, then the oldest.
_CACHE_MAX = 10_000


def _cache_put(ip: str, entry: dict) -> None:
    if len(_geoip_cache) >= _CACHE_MAX and ip not in _geoip_cache:
        now = entry["ts"]
        for key in [k for k, v in _geoip_cache.items() if now - v["ts"] >= _CACHE_TTL]:
            _geoip_cache.pop(key, None)
        while len(_geoip_cache) >= _CACHE_MAX:
            _geoip_cache.pop(min(_geoip_cache, key=lambda k: _geoip_cache[k]["ts"]), None)
    _geoip_cache[ip] = entry


def _cached_country(ip: str):
    """(hit, code) from the cache without any network call."""
    cached = _geoip_cache.get(ip)
    if cached and (time.time() - cached["ts"]) < _CACHE_TTL:
        return True, cached["code"]
    return False, None


def _ip_matches(client_ip: str, entry_ip: str) -> bool:
    """Check whether client_ip matches a single IP or CIDR range."""
    try:
        network = ipaddress.ip_network(entry_ip, strict=False)
        return ipaddress.ip_address(client_ip) in network
    except ValueError:
        return False


def _is_private(ip: str) -> bool:
    """Return True for loopback/private/link-local addresses."""
    try:
        addr = ipaddress.ip_address(ip)
        return addr.is_loopback or addr.is_private or addr.is_link_local
    except ValueError:
        return False


def _get_setting(db, key: str, default: str) -> str:
    from app.models.database import SystemSettings
    row = db.query(SystemSettings).filter(SystemSettings.key == key).first()
    return row.value if row else default


# The filter configuration (list mode, IP entries, GeoIP settings and rules) was read
# with three or four queries on every request from a public address. It is cached for a
# few seconds; the security API calls invalidate_ip_filter_cache() after every change,
# so admin changes take effect on the next request.
_CONFIG_TTL = 5.0
_config_cache: dict = {"expires": 0.0, "data": None}
_config_lock = threading.Lock()


def invalidate_ip_filter_cache() -> None:
    with _config_lock:
        _config_cache["expires"] = 0.0
        _config_cache["data"] = None


def _aware(dt):
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _load_filter_config() -> dict:
    from app.core.database import SessionLocal
    from app.models.security import IPBanList, GeoIPRule
    db = SessionLocal()
    try:
        entries = [
            {"ip_address": e.ip_address, "list_type": e.list_type, "expires_at": e.expires_at}
            for e in db.query(IPBanList).filter(IPBanList.is_active == True).all()
        ]
        geoip_enabled = _get_setting(db, "geoip_enabled", "false").lower() == "true"
        rules = db.query(GeoIPRule).filter(GeoIPRule.is_active == True).all() if geoip_enabled else []
        return {
            "ip_list_mode": _get_setting(db, "ip_list_mode", "blacklist"),
            "entries": entries,
            "geoip_enabled": geoip_enabled,
            "geoip_mode": _get_setting(db, "geoip_mode", "blacklist") if geoip_enabled else "blacklist",
            "block_codes": {r.country_code for r in rules if r.action == "block"},
            "allow_codes": {r.country_code for r in rules if r.action == "allow"},
        }
    finally:
        db.close()


def _filter_config() -> dict:
    now = time.monotonic()
    with _config_lock:
        if _config_cache["data"] is not None and now < _config_cache["expires"]:
            return _config_cache["data"]
    data = _load_filter_config()
    with _config_lock:
        _config_cache["data"] = data
        _config_cache["expires"] = now + _CONFIG_TTL
    return data


class IPFilterMiddleware(BaseHTTPMiddleware):
    """Middleware that enforces IP ban/allow list and GeoIP country rules."""

    async def dispatch(self, request: Request, call_next):
        client_ip = request.client.host if request.client else "unknown"

        # Skip filtering for loopback / health checks
        if client_ip in ("unknown", "127.0.0.1", "::1") or _is_private(client_ip):
            return await call_next(request)

        cfg = _filter_config()
        now = datetime.now(timezone.utc)

        # ── 1. IP Ban / Allow list ──────────────────────────────────────────
        # Expiry is checked against the clock on every request, not when cached.
        live = [e for e in cfg["entries"] if e["expires_at"] is None or _aware(e["expires_at"]) > now]
        if cfg["ip_list_mode"] == "blacklist":
            for entry in live:
                if entry["list_type"] == "ban" and _ip_matches(client_ip, entry["ip_address"]):
                    logger.warning(f"Blocked banned IP: {client_ip} (rule: {entry['ip_address']})")
                    return JSONResponse(
                        status_code=status.HTTP_403_FORBIDDEN,
                        content={"detail": "Access denied"},
                    )
        elif cfg["ip_list_mode"] == "whitelist":
            matched = any(_ip_matches(client_ip, e["ip_address"]) for e in live if e["list_type"] == "allow")
            if not matched:
                logger.warning(f"Blocked non-whitelisted IP: {client_ip}")
                return JSONResponse(
                    status_code=status.HTTP_403_FORBIDDEN,
                    content={"detail": "Access denied"},
                )

        # ── 2. GeoIP filtering ──────────────────────────────────────────────
        if cfg["geoip_enabled"]:
            hit, country_code = _cached_country(client_ip)
            if not hit:
                # The lookup is a blocking HTTP call (up to 3 s); in this async
                # dispatch it stalled every request on the server. Run it in a thread.
                country_code = await asyncio.to_thread(_get_country, client_ip)
            if country_code:
                if cfg["geoip_mode"] == "blacklist":
                    if country_code in cfg["block_codes"]:
                        logger.warning(f"Blocked IP {client_ip} from blocked country {country_code}")
                        return JSONResponse(
                            status_code=status.HTTP_403_FORBIDDEN,
                            content={"detail": "Access denied from your region"},
                        )
                elif cfg["geoip_mode"] == "whitelist":
                    if cfg["allow_codes"] and country_code not in cfg["allow_codes"]:
                        logger.warning(f"Blocked IP {client_ip} - country {country_code} not in whitelist")
                        return JSONResponse(
                            status_code=status.HTTP_403_FORBIDDEN,
                            content={"detail": "Access denied from your region"},
                        )

        return await call_next(request)

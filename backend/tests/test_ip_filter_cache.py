"""IP filter middleware: configuration cached briefly, invalidated by every security API change.

Requests come from public addresses (RFC 5737 documentation ranges count as private
to ipaddress, so ordinary public addresses are used; nothing is sent anywhere) (private and loopback addresses skip the
filter), through httpx's ASGI transport, which lets a test choose the client address.
"""
import asyncio
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import event

from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.core.timeutil import utcnow
from app.middleware import ip_filter
from app.models.database import Base, User, UserRole
from app.models.security import IPBanList
from tests.auth_headers import BearerHeaders

API = "/api/v1"
ADMIN = BearerHeaders("admin")


@pytest.fixture(autouse=True)
def db(monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    s.add(User(id=1, username="admin", email="a@example.com", hashed_password="x", role=UserRole.ADMIN))
    s.commit()
    ip_filter.invalidate_ip_filter_cache()
    yield s
    s.close()
    ip_filter.invalidate_ip_filter_cache()


def _get(path, ip, **kw):
    from app.main import app

    async def go():
        transport = httpx.ASGITransport(app=app, client=(ip, 40000))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            if kw.get("json") is not None:
                return await c.post(path, json=kw["json"], headers=kw.get("headers"))
            return await c.get(path, headers=kw.get("headers"))
    return asyncio.run(go())


def _filter_queries(fn):
    seen = []

    def on_exec(conn, cursor, statement, params, context, many):
        if "ip_ban_list" in statement or "geoip_rules" in statement or "'ip_list_mode'" in str(params):
            seen.append(statement)
        elif "system_settings" in statement and params and any(
                k in str(params) for k in ("ip_list_mode", "geoip_enabled", "geoip_mode")):
            seen.append(statement)
    event.listen(engine, "before_cursor_execute", on_exec)
    try:
        fn()
    finally:
        event.remove(engine, "before_cursor_execute", on_exec)
    return len(seen)


def test_filter_configuration_is_read_once_then_cached():
    first = _filter_queries(lambda: _get("/health", "8.8.4.20"))
    second = _filter_queries(lambda: _get("/health", "8.8.4.21"))
    assert first >= 2          # list mode + IP entries (+ GeoIP setting)
    assert second == 0         # within the TTL: no filter queries at all


def test_a_ban_added_through_the_api_applies_to_the_next_request(db):
    assert _get("/health", "8.8.4.9").status_code == 200          # primes the cache
    r = _get(f"{API}/security/ip-list", "8.8.4.50", headers=ADMIN,
             json={"ip_address": "8.8.4.9", "list_type": "ban", "reason": "test"})
    assert r.status_code == 201, r.text
    assert _get("/health", "8.8.4.9").status_code == 403          # not served from the old cache
    assert _get("/health", "8.8.4.10").status_code == 200


def test_switching_to_whitelist_mode_applies_immediately(db):
    assert _get("/health", "8.8.4.30").status_code == 200
    r = _get(f"{API}/security/ip-list", "8.8.4.50", headers=ADMIN,
             json={"ip_address": "8.8.4.50", "list_type": "allow"})
    assert r.status_code == 201, r.text
    from fastapi.testclient import TestClient  # noqa: F401  (PUT via httpx below)
    from app.main import app

    async def put():
        transport = httpx.ASGITransport(app=app, client=("8.8.4.50", 40000))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            return await c.put(f"{API}/security/settings", json={"ip_list_mode": "whitelist"}, headers=ADMIN)
    assert asyncio.run(put()).status_code == 200
    assert _get("/health", "8.8.4.30").status_code == 403          # not on the allow list
    assert _get("/health", "8.8.4.50").status_code == 200


def test_expired_entries_are_ignored_even_when_cached(db):
    db.add(IPBanList(ip_address="8.8.4.40", list_type="ban", is_active=True,
                     expires_at=utcnow() - timedelta(minutes=1)))
    db.commit()
    ip_filter.invalidate_ip_filter_cache()
    assert _get("/health", "8.8.4.40").status_code == 200

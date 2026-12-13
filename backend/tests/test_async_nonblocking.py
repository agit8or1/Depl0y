"""Async endpoints must not block the event loop.

On FastAPI an `async def` endpoint runs on the event loop itself: a blocking call in
it (time.sleep, requests, urllib, bcrypt) stalls every other request until it returns.
Benchmarked before the fix with 20 concurrent requests (scripts/bench/async_blocking.py):
logins were serialised (10.3 s) and /health waited up to 10.3 s.
"""
import ast
import asyncio
import os
import pathlib
import time

import httpx
import pytest

from app.core import async_http
from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.core.security import get_password_hash
from app.models.database import Base, User, UserRole
from tests.auth_headers import BearerHeaders

API = "/api/v1"
APP = pathlib.Path(__file__).resolve().parents[1] / "app"
BLOCKING = {"time.sleep", "requests.get", "requests.post", "requests.put", "requests.delete",
            "requests.request", "urllib.request.urlopen", "urlopen"}


# ── static guard ──────────────────────────────────────────────────────────────

def _dotted(n):
    if isinstance(n, ast.Attribute):
        base = _dotted(n.value)
        return f"{base}.{n.attr}" if base else None
    return n.id if isinstance(n, ast.Name) else None


def _blocking_calls(fn):
    """Blocking calls directly in an async function (nested sync defs run in threads)."""
    out, stack = [], list(fn.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if isinstance(node, ast.Call):
            name = _dotted(node.func) or ""
            if name in BLOCKING or name.endswith(".urlopen"):
                out.append(f"{fn.name}:{node.lineno} {name}")
        stack.extend(ast.iter_child_nodes(node))
    return out


@pytest.mark.parametrize("path", ["api/auth.py", "api/llm.py", "api/security.py",
                                  "services/vm_import_service.py"])
def test_no_blocking_calls_in_async_functions(path):
    tree = ast.parse((APP / path).read_text())
    found = [c for fn in ast.walk(tree) if isinstance(fn, ast.AsyncFunctionDef)
             for c in _blocking_calls(fn)]
    assert found == [], f"blocking calls on the event loop in {path}: {found}"


# ── fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    s.add(User(id=1, username="admin", email="a@example.com", role=UserRole.ADMIN,
               hashed_password=get_password_hash("correct-horse-1")))
    s.commit()
    yield s
    s.close()


@pytest.fixture
def transport(monkeypatch):
    """Route app.core.async_http through an httpx.MockTransport set per test."""
    holder = {}

    def use(handler):
        monkeypatch.setattr(async_http, "_TRANSPORT", httpx.MockTransport(handler))
    holder["use"] = use
    return use


ADMIN = BearerHeaders("admin")   # minted when used, never at import


async def _with_health(client, slow):
    """Start `slow`, then /health; return (slow result, seconds from start until /health
    answered). Measured from the start: if the event loop is blocked, even the 50 ms
    pause before /health only ends when the blocking call returns."""
    t0 = time.perf_counter()
    task = asyncio.create_task(slow)
    await asyncio.sleep(0.05)
    await client.get("/health")
    health_done = time.perf_counter() - t0
    result = await task
    assert not task.cancelled()
    return result, health_done


def _client():
    from app.main import app
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


# ── login ─────────────────────────────────────────────────────────────────────

def test_login_password_check_does_not_block_other_requests(db, monkeypatch):
    from app.api import auth
    monkeypatch.setattr(auth, "verify_password", lambda p, h: (time.sleep(0.5), True)[1])  # bcrypt-like

    async def go():
        async with _client() as c:
            r, health = await _with_health(
                c, c.post(f"{API}/auth/login", json={"username": "admin", "password": "correct-horse-1"}))
        return r, health
    r, health = asyncio.run(go())
    assert r.status_code == 200, r.text
    assert health < 0.35, f"/health answered {health:.2f}s after a login started (blocked)"


def test_login_keeps_timing_protection_for_unknown_users(db, monkeypatch):
    from app.api import auth
    calls = {"hash": 0, "verify": 0}
    sleeps = []
    real_sleep = asyncio.sleep

    def fake_hash(p):
        calls["hash"] += 1
        return "dummy"

    def fake_verify(p, h):
        calls["verify"] += 1
        return False

    async def fake_sleep(d):
        sleeps.append(d)
        await real_sleep(0)

    monkeypatch.setattr(auth, "get_password_hash", fake_hash)
    monkeypatch.setattr(auth, "verify_password", fake_verify)
    monkeypatch.setattr(auth.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(auth, "_TIMING_DUMMY_HASH", None)   # fresh process

    async def go(username):
        async with _client() as c:
            return await c.post(f"{API}/auth/login", json={"username": username, "password": "x"})
    r = asyncio.run(go("nobody"))
    assert r.status_code == 401
    # The dummy hash is computed once (lazily); the unknown-user path then does exactly
    # one bcrypt verify, like a wrong password for a real user.
    assert calls == {"hash": 1, "verify": 1}
    assert sleeps and all(0.001 <= d <= 0.05 for d in sleeps[:1])
    for username in ("nobody", "someone-else"):
        calls.update(hash=0, verify=0)
        r = asyncio.run(go(username))
        assert r.status_code == 401 and calls == {"hash": 0, "verify": 1}   # no per-request hash
    calls.update(hash=0, verify=0)
    r = asyncio.run(go("admin"))
    assert r.status_code == 401 and calls == {"hash": 0, "verify": 1}


# ── RAG service on an LLM VM ──────────────────────────────────────────────────

@pytest.fixture
def rag(monkeypatch):
    from app.api import llm
    monkeypatch.setattr(llm, "_get_vm_creds", lambda vm_id, db: (None, "10.9.9.9", "u", "p"))


def test_rag_query_passes_through_and_keeps_its_timeout(db, rag, transport):
    seen = []

    async def handler(req):
        seen.append((req.method, str(req.url), req.extensions.get("timeout")))
        return httpx.Response(200, json={"results": ["a"]})
    transport(handler)

    async def go():
        async with _client() as c:
            return await c.post(f"{API}/llm/ai-tune/1/rag/query", json={"query": "q"}, headers=ADMIN)
    r = asyncio.run(go())
    assert r.status_code == 200 and r.json() == {"results": ["a"]}
    method, url, timeout = seen[0]
    assert method == "POST" and url == "http://10.9.9.9:11501/query"
    assert timeout["read"] == 60 and timeout["connect"] == 60


@pytest.mark.parametrize("response,code", [
    (httpx.ConnectError("refused"), 503),        # unreachable
    (httpx.ReadTimeout("slow"), 503),            # timed out
    (httpx.Response(500, text="boom"), 503),     # HTTP error status (urllib raised HTTPError)
    (httpx.Response(200, text="not json"), 500),
])
def test_rag_error_mapping_is_unchanged(db, rag, transport, response, code):
    async def handler(req):
        if isinstance(response, Exception):
            raise response
        return response
    transport(handler)

    async def go():
        async with _client() as c:
            return await c.get(f"{API}/llm/ai-tune/1/rag/docs", headers=ADMIN)
    r = asyncio.run(go())
    assert r.status_code == code
    assert "boom" not in r.text and "refused" not in r.text


def test_slow_rag_service_does_not_block_other_requests(db, rag, transport):
    async def handler(req):
        await asyncio.sleep(0.5)
        return httpx.Response(200, json=[])
    transport(handler)

    async def go():
        async with _client() as c:
            return await _with_health(c, c.get(f"{API}/llm/ai-tune/1/rag/docs", headers=ADMIN))
    r, health = asyncio.run(go())
    assert r.status_code == 200
    assert health < 0.35, f"/health answered {health:.2f}s after a RAG call started (blocked)"


# ── GeoIP lookup ──────────────────────────────────────────────────────────────

def test_geoip_lookup_uses_canonical_address_and_user_agent(db, transport):
    seen = []

    async def handler(req):
        seen.append((str(req.url), req.headers.get("user-agent"), req.extensions["timeout"]["read"]))
        return httpx.Response(200, json={"status": "success", "country": "X", "countryCode": "XX"})
    transport(handler)

    async def go():
        async with _client() as c:
            return await c.get(f"{API}/security/lookup-ip/2001:0db8:0000:0000:0000:0000:0000:0001",
                               headers=ADMIN)
    r = asyncio.run(go())
    assert r.status_code == 200 and r.json()["country_code"] == "XX"
    assert seen == [("http://ip-api.com/json/2001:db8::1?fields=status,country,countryCode,city,isp,org",
                     "depl0y/1.0", 5)]


@pytest.mark.parametrize("response,code,body", [
    (httpx.ConnectError("refused"), 502, None),
    (httpx.Response(503), 502, None),
    (httpx.Response(200, json=["not", "an", "object"]), 502, None),
    (httpx.Response(200, json={"status": "fail"}), 200, "Private or reserved IP"),
])
def test_geoip_lookup_failures(db, transport, response, code, body):
    async def handler(req):
        if isinstance(response, Exception):
            raise response
        return response
    transport(handler)

    async def go():
        async with _client() as c:
            return await c.get(f"{API}/security/lookup-ip/8.8.8.8", headers=ADMIN)
    r = asyncio.run(go())
    assert r.status_code == code
    if body:
        assert r.json()["error"] == body


# ── VM import job ─────────────────────────────────────────────────────────────

def test_upload_disk_posts_the_file_with_the_same_timeout(tmp_path, monkeypatch):
    import requests
    from app.services import vm_import_service as svc
    disk = tmp_path / "d.qcow2"
    disk.write_bytes(b"qcow")
    seen = {}

    def fake_post(url, **kw):
        seen.update(url=url, **kw)
        seen["body"] = kw["files"]["filename"][1].read()
        return "resp"
    monkeypatch.setattr(requests, "post", fake_post)
    assert svc._upload_disk("https://pve:8006/x", str(disk), "import-1.qcow2",
                            auth=None, headers={"A": "b"}, verify=False) == "resp"
    assert seen["timeout"] == 7200 and seen["verify"] is False and seen["data"] == {"content": "iso"}
    assert seen["files"]["filename"][0] == "import-1.qcow2" and seen["body"] == b"qcow"


def test_import_job_cancellation_marks_job_and_cleans_up(tmp_path, monkeypatch):
    from app.services import vm_import_service as svc
    import_dir = tmp_path / "import"
    import_dir.mkdir()
    (import_dir / "disk.vmdk").write_bytes(b"x")
    job_id = "cancel-test"
    svc._import_jobs[job_id] = {"status": "queued", "progress": 0, "import_dir": str(import_dir)}
    monkeypatch.setattr(svc, "find_disk_files", lambda d: [os.path.join(d, "disk.vmdk")])

    async def slow_convert(src, dst, job):
        await asyncio.sleep(30)
    monkeypatch.setattr(svc, "convert_disk", slow_convert)

    async def go():
        task = asyncio.create_task(svc.run_import_job(job_id, {}, None))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    try:
        asyncio.run(go())
        job = svc._import_jobs[job_id]
        assert job["status"] == "error" and job["error"] == "interrupted"
        assert not import_dir.exists()                 # temp files removed
    finally:
        svc._import_jobs.pop(job_id, None)


def test_async_http_reuses_one_ssl_context(transport):
    async def handler(req):
        return httpx.Response(200, json={})
    transport(handler)

    async def go():
        for _ in range(3):
            await async_http.request_json("GET", "http://svc.invalid/x", timeout=1)
    asyncio.run(go())
    first = async_http._ssl_context()
    asyncio.run(go())
    assert async_http._ssl_context() is first      # built once, not per request


def test_async_http_always_verifies_certificates():
    import ssl
    from app.core import async_http
    ctx = async_http._SSL_CONTEXT
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname is True

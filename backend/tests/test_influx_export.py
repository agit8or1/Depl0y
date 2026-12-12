"""InfluxDB exporter: line protocol, v1/v2 request shape, disabled = silent, secrets."""
import json
import types

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.database import SessionLocal, engine
from app.models.database import Base, ProxmoxHost, ProxmoxNode, SystemSettings, User, UserRole
from app.services import influx_export as ix


# ── Line protocol ────────────────────────────────────────────────────────────

def test_escaping_of_measurement_tags_fields_and_strings():
    line = ix.format_line(
        "my measure,x",
        {"node name": "pve,1=a", "empty": "", "none": None, "b": "z"},
        {"field key": 1.5, "count": 3, "flag": True, "msg": 'say "hi" \\ there\nnow', "skip": None},
        1700000000,
    )
    assert line == (
        'my\\ measure\\,x,b=z,node\\ name=pve\\,1\\=a '
        'field\\ key=1.5,count=3i,flag=true,msg="say \\"hi\\" \\\\ there now" 1700000000'
    )


def test_line_without_fields_is_dropped_and_nan_skipped():
    assert ix.format_line("m", {"a": "b"}, {"x": None, "y": float("nan")}) is None
    assert ix.format_line("m", {}, {"x": float("inf"), "y": 2.0}) == "m y=2.0"


def test_node_guest_storage_and_bmc_lines():
    node = types.SimpleNamespace(host_id=1, node_name="pve1", status="online", cpu_usage=12, cpu_cores=8,
                                 memory_used=4, memory_total=16, disk_used=1, disk_total=4, uptime=99,
                                 vm_count=3, lxc_count=1)
    off = types.SimpleNamespace(host_id=1, node_name="pve2", status="offline", cpu_usage=50, cpu_cores=8,
                                memory_used=4, memory_total=16, disk_used=1, disk_total=4, uptime=99,
                                vm_count=0, lxc_count=0)
    lines = ix.node_lines([node, off], {1: "Lab cluster"}, 10, {(1, "pve1"): {"netin": 100.0, "netout": 50.5}})
    assert lines[0].startswith("depl0y_node,host=Lab\\ cluster,node=pve1 online=1i,cpu_pct=12.0,")
    assert "mem_pct=25.0" in lines[0] and "net_in_bytes_per_s=100.0" in lines[0] and lines[0].endswith(" 10")
    assert "online=0i" in lines[1] and "cpu_pct" not in lines[1]

    res = [
        {"type": "qemu", "vmid": 100, "name": "web 1", "node": "pve1", "status": "running", "cpu": 0.25,
         "maxcpu": 2, "mem": 512, "maxmem": 1024, "uptime": 5, "netin": 1, "netout": 2},
        {"type": "lxc", "vmid": 101, "name": "ct", "node": "pve1", "status": "stopped", "maxmem": 1024},
        {"type": "qemu", "vmid": 9000, "template": 1, "status": "stopped"},
        {"type": "storage", "storage": "local-lvm", "node": "pve1", "disk": 25, "maxdisk": 100,
         "status": "available", "plugintype": "lvmthin", "shared": 0},
        {"type": "node", "node": "pve1"},
    ]
    g = ix.resource_lines("h", res, 10)
    assert len(g) == 3
    assert g[0].startswith("depl0y_guest,host=h,name=web\\ 1,node=pve1,type=qemu,vmid=100 running=1i,status=\"running\",cpu_pct=25.0")
    assert "running=0i" in g[1] and "mem_used_bytes=0i" in g[1]
    assert g[2].startswith("depl0y_storage,host=h,node=pve1,plugin=lvmthin,shared=0,storage=local-lvm active=1i,")
    assert "used_pct=25.0" in g[2]

    b = ix.bmc_lines({
        "pve_node:3": {"power_state": "On", "health": "Warning", "consumed_watts": 210, "max_temp_c": 41,
                       "stale": False, "error": None, "reachable": True, "model": "PowerEdge R640"},
        "pbs:1": {"stale": True, "error": "timeout", "health": "OK"},
    }, {"pve_node:3": "pve1"}, 10)
    assert b[0] == ('depl0y_bmc,bmc=pve_node:3,kind=pve_node,model=PowerEdge\\ R640,name=pve1 '
                    'reachable=1i,stale=0i,powered_on=1i,consumed_watts=210.0,max_temp_c=41.0,'
                    'health_code=1i,health="Warning" 10')
    assert b[1] == "depl0y_bmc,bmc=pbs:1,kind=pbs reachable=0i,stale=1i 10"


# ── Request shape ────────────────────────────────────────────────────────────

def _capture():
    seen = []

    def handler(request: httpx.Request):
        seen.append(request)
        return httpx.Response(204)
    return seen, httpx.Client(transport=httpx.MockTransport(handler))


def test_v2_request_shape():
    seen, client = _capture()
    s = ix.normalize({"version": "v2", "host": "https://influx.test:8086/", "database": "metrics",
                      "org": "my org", "token": "tok123"})
    r = ix.write_lines(s, ["m a=1i 1", "m a=2i 2"], client=client)
    assert r == {"sent": 2, "batches": 1, "errors": []}
    req = seen[0]
    assert req.method == "POST"
    assert req.url.path == "/api/v2/write"
    assert dict(req.url.params) == {"org": "my org", "bucket": "metrics", "precision": "s"}
    assert req.headers["authorization"] == "Token tok123"
    assert req.headers["content-type"].startswith("text/plain")
    assert req.content == b"m a=1i 1\nm a=2i 2"


def test_v1_request_shape_with_basic_auth_and_rp():
    seen, client = _capture()
    s = ix.normalize({"version": "v1", "host": "http://influx.test:8086", "database": "depl0y",
                      "username": "u", "password": "p", "retention_policy": "autogen"})
    ix.write_lines(s, ["m a=1i"], client=client)
    req = seen[0]
    assert req.url.path == "/write"
    assert dict(req.url.params) == {"db": "depl0y", "precision": "s", "rp": "autogen"}
    assert req.headers["authorization"].startswith("Basic ")
    assert "token" not in req.headers["authorization"].lower()


def test_v1_without_credentials_sends_no_auth():
    seen, client = _capture()
    ix.write_lines(ix.normalize({"version": "v1", "host": "http://i:8086", "database": "d"}), ["m a=1i"], client=client)
    assert "authorization" not in seen[0].headers


def test_batching_and_errors_do_not_raise(monkeypatch):
    calls = []

    def handler(request):
        calls.append(request.content.count(b"\n") + 1)
        if len(calls) == 2:
            return httpx.Response(500, text="boom")
        return httpx.Response(204)
    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(ix, "BATCH_LINES", 2)
    s = ix.normalize({"version": "v2", "host": "http://i", "database": "b", "org": "o", "token": "t"})
    r = ix.write_lines(s, [f"m a={i}i" for i in range(5)], client=client)
    assert calls == [2, 2, 1]
    assert r["sent"] == 3 and r["batches"] == 3 and r["errors"] == ["HTTP 500: boom"]

    def boom(request):
        raise httpx.ConnectTimeout("timed out")
    r = ix.write_lines(s, ["m a=1i"], client=httpx.Client(transport=httpx.MockTransport(boom)))
    assert r["sent"] == 0 and r["errors"][0].startswith("connection timed out (ref ")


def test_legacy_settings_are_read():
    s = ix.normalize({"host": "http://i:8086", "database": "d", "token": "t", "interval_seconds": 5})
    assert s["version"] == "v2" and s["enabled"] is False and s["interval_seconds"] == 10
    assert ix.normalize({"host": "http://i:8086", "database": "d"})["version"] == "v1"


# ── Export job + API ─────────────────────────────────────────────────────────

@pytest.fixture
def db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    s.add(User(id=1, username="admin", email="a@example.com", hashed_password="x", role=UserRole.ADMIN))
    s.add(ProxmoxNode(id=1, host_id=1, node_name="pve1", status="offline"))
    s.commit()
    yield s
    s.close()


class _NoNetwork:
    def __init__(self, *a, **kw):
        raise AssertionError("no HTTP request expected")


def _store(db, data):
    db.add(SystemSettings(key="influxdb_settings", value=json.dumps(data)))
    db.commit()


def test_disabled_export_makes_no_requests(db, monkeypatch):
    monkeypatch.setattr(ix.httpx, "Client", _NoNetwork)
    monkeypatch.setattr(ix, "collect_lines", lambda *a, **k: pytest.fail("collected while disabled"))
    assert ix.export_once(db) == {"skipped": "disabled"}
    _store(db, {"enabled": False, "host": "http://i", "database": "d", "token": "t", "org": "o"})
    assert ix.export_once(db) == {"skipped": "disabled"}


def test_enabled_but_incomplete_makes_no_requests(db, monkeypatch):
    monkeypatch.setattr(ix.httpx, "Client", _NoNetwork)
    _store(db, {"enabled": True, "version": "v2", "host": "http://i", "database": "d"})
    r = ix.export_once(db)
    assert r["skipped"] == "incomplete" and set(r["missing"]) == {"org", "token"}


def test_enabled_export_pushes_collected_lines(db, monkeypatch):
    seen = []
    real_client = httpx.Client

    def factory(*a, verify=True, timeout=None, **kw):
        seen.append({"verify": verify, "timeout": timeout})
        return real_client(transport=httpx.MockTransport(lambda r: (seen.append(r), httpx.Response(204))[1]))
    monkeypatch.setattr(ix.httpx, "Client", factory)
    _store(db, {"enabled": True, "version": "v2", "host": "https://i", "database": "b", "org": "o",
                "token": ix.encrypt_secret("secret-token"), "verify_tls": False})
    # No active Proxmox hosts → node rows from the DB + BMC cache only.
    from app.api import idrac
    monkeypatch.setattr(idrac, "bmc_status_cache", {"standalone:1": {"power_state": "Off", "stale": False}})
    r = ix.export_once(db)
    assert r["errors"] == [] and r["sent"] == 2
    assert seen[0] == {"verify": False, "timeout": ix.HTTP_TIMEOUT}
    req = seen[1]
    assert req.headers["authorization"] == "Token secret-token"
    body = req.content.decode()
    assert "depl0y_node,host=1,node=pve1 online=0i" in body
    assert "depl0y_bmc,bmc=standalone:1,kind=standalone reachable=1i,stale=0i,powered_on=0i" in body


def test_scheduler_job_swallows_errors(monkeypatch):
    from app.services import scheduler
    monkeypatch.setattr(ix, "export_once", lambda db: (_ for _ in ()).throw(RuntimeError("x")))
    scheduler.run_influxdb_export()  # must not raise


def _client():
    from app.api import integrations
    from app.api.auth import require_admin
    app = FastAPI()
    app.include_router(integrations.router, prefix="/api/v1/integrations")

    def admin():
        s = SessionLocal()
        try:
            return s.query(User).filter(User.id == 1).first()
        finally:
            s.close()
    app.dependency_overrides[require_admin] = admin
    return TestClient(app)


def test_api_encrypts_masks_and_keeps_secrets(db):
    c = _client()
    body = {"enabled": False, "version": "v1", "host": "http://influx:8086", "database": "d",
            "username": "u", "password": "hunter2-password", "token": "", "interval_seconds": 30}
    assert c.put("/api/v1/integrations/influxdb", json=body).status_code == 200
    stored = json.loads(db.query(SystemSettings).filter(SystemSettings.key == "influxdb_settings").first().value)
    assert stored["password"].startswith("enc:") and "hunter2" not in json.dumps(stored)

    got = c.get("/api/v1/integrations/influxdb").json()
    assert got["password"] == "****word" and got["version"] == "v1" and got["configured"] is True
    assert c.get("/api/v1/integrations/all").json()["influxdb"]["password"] == "****word"

    # Saving the masked value back keeps the stored secret.
    assert c.put("/api/v1/integrations/influxdb", json={**body, "password": got["password"]}).status_code == 200
    assert ix.load_settings(SessionLocal())["password"] == "hunter2-password"


def test_api_rejects_enabling_incomplete_and_bad_url(db):
    c = _client()
    r = c.put("/api/v1/integrations/influxdb", json={"enabled": True, "version": "v2", "host": "http://i", "database": "b"})
    assert r.status_code == 422 and "org" in r.json()["detail"]
    assert c.put("/api/v1/integrations/influxdb", json={"host": "influx:8086"}).status_code == 422


def test_api_test_connection_uses_form_values(db, monkeypatch):
    got = {}

    def fake_check(s):
        got.update(s)
        return {"success": True, "message": "ok"}
    monkeypatch.setattr(ix, "check_connection", fake_check)
    c = _client()
    r = c.post("/api/v1/integrations/influxdb/test",
               json={"version": "v2", "host": "http://i", "database": "b", "org": "o", "token": "tok"})
    assert r.status_code == 200 and got["token"] == "tok" and got["org"] == "o"

    monkeypatch.setattr(ix, "check_connection", lambda s: {"success": False, "message": "HTTP 401: unauthorized"})
    r = c.post("/api/v1/integrations/influxdb/test", json={"host": "http://i", "database": "b"})
    assert r.status_code == 502 and "401" in r.json()["detail"]

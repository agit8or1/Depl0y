"""Proxmox resource pools (/pve-node/{host_id}/pools) against a simulated PVE API.

Checks the exact pools/* calls (and parameters) proxied to Proxmox, that
reads are open to every role on a granted host while create/update/delete
are admin-only, per-host scoping, and Proxmox failures surfacing as 500.
"""
import pytest
from tests.pve_errors import pve_error
from fastapi.testclient import TestClient

from app.core.database import SessionLocal, engine
from app.core.security import create_access_token
from app.models.database import Base, ProxmoxHost, User, UserHostPermission, UserRole
from tests.test_ha_failover import FakePVE

API = "/api/v1/pve-node"
MINE, OTHER, INACTIVE = 1, 2, 3


@pytest.fixture
def pve(monkeypatch):
    from app.api import node as node_api
    from app.core.config import settings
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    for uid, name, role in ((1, "admin", UserRole.ADMIN), (2, "oper", UserRole.OPERATOR),
                            (3, "viewer", UserRole.VIEWER)):
        s.add(User(id=uid, username=name, email=f"{name}@example.com", hashed_password="x", role=role))
    s.add(ProxmoxHost(id=MINE, name="h1", hostname="h1.invalid", username="root@pam", is_active=True))
    s.add(ProxmoxHost(id=OTHER, name="h2", hostname="h2.invalid", username="root@pam", is_active=True))
    s.add(ProxmoxHost(id=INACTIVE, name="h3", hostname="h3.invalid", username="root@pam", is_active=False))
    s.flush()
    s.add_all([UserHostPermission(user_id=2, host_id=MINE, can_manage=True),
               UserHostPermission(user_id=3, host_id=MINE, can_view=True)])
    s.commit()
    s.close()
    fake = FakePVE(replies={
        ("GET", "pools"): [{"poolid": "web", "comment": "Web tier"}],
        ("GET", "pools/web"): {"comment": "Web tier", "members": [{"id": "qemu/101", "vmid": 101}]},
    })
    monkeypatch.setattr(node_api, "_pve", lambda host: fake)
    return fake


@pytest.fixture
def client(pve):
    from app.main import app
    return TestClient(app)


def _h(username="admin"):
    return {"Authorization": "Bearer " + create_access_token({"sub": username, "tv": 0})}


@pytest.mark.parametrize("user", ["admin", "oper", "viewer"])
def test_list_and_get_pool_for_every_role(client, pve, user):
    r = client.get(f"{API}/{MINE}/pools", headers=_h(user))
    assert r.status_code == 200 and r.json() == [{"poolid": "web", "comment": "Web tier"}]
    r = client.get(f"{API}/{MINE}/pools/web", headers=_h(user))
    assert r.status_code == 200 and r.json()["members"][0]["vmid"] == 101
    assert pve._calls == [("GET", "pools", {}), ("GET", "pools/web", {})]


def test_create_pool_sends_body(client, pve):
    r = client.post(f"{API}/{MINE}/pools", headers=_h(), json={"poolid": "db", "comment": "Databases"})
    assert r.status_code == 200 and r.json() == {"success": True}
    assert pve._calls == [("POST", "pools", {"poolid": "db", "comment": "Databases"})]


def test_update_pool_adds_members(client, pve):
    body = {"vms": "101,102", "storage": "local-zfs", "comment": "Web"}
    r = client.put(f"{API}/{MINE}/pools/web", headers=_h(), json=body)
    assert r.status_code == 200 and r.json() == {"success": True}
    assert pve._calls == [("PUT", "pools/web", body)]


def test_update_pool_removes_members(client, pve):
    body = {"vms": "102", "delete": 1}
    client.put(f"{API}/{MINE}/pools/web", headers=_h(), json=body)
    assert pve._calls == [("PUT", "pools/web", body)]


def test_delete_pool(client, pve):
    r = client.delete(f"{API}/{MINE}/pools/web", headers=_h())
    assert r.status_code == 200 and r.json() == {"success": True}
    assert pve._calls == [("DELETE", "pools/web", {})]


WRITES = [("POST", "/pools", {"poolid": "x"}), ("PUT", "/pools/web", {"comment": "c"}),
          ("DELETE", "/pools/web", None)]


@pytest.mark.parametrize("method,path,body", WRITES)
@pytest.mark.parametrize("user", ["oper", "viewer"])
def test_writes_are_admin_only(client, pve, user, method, path, body):
    r = client.request(method, f"{API}/{MINE}{path}", headers=_h(user), json=body)
    assert r.status_code == 403 and r.json()["detail"] == "Admin privileges required"
    assert pve._calls == []


@pytest.mark.parametrize("path", ["/pools", "/pools/web"])
def test_reads_are_host_scoped(client, pve, path):
    r = client.get(f"{API}/{OTHER}{path}", headers=_h("viewer"))
    assert r.status_code == 403 and r.json()["detail"] == "No access to this Proxmox host"
    assert pve._calls == []


def test_admin_reaches_any_host(client, pve):
    assert client.get(f"{API}/{OTHER}/pools", headers=_h()).status_code == 200


@pytest.mark.parametrize("host_id", [INACTIVE, 999])
def test_unknown_or_inactive_host_is_404(client, pve, host_id):
    assert client.get(f"{API}/{host_id}/pools", headers=_h()).status_code == 404
    assert client.post(f"{API}/{host_id}/pools", headers=_h(), json={"poolid": "x"}).status_code == 404
    assert pve._calls == []


def test_create_requires_a_json_object_body(client, pve):
    assert client.post(f"{API}/{MINE}/pools", headers=_h()).status_code == 422
    assert client.post(f"{API}/{MINE}/pools", headers=_h(), json=["db"]).status_code == 422
    assert pve._calls == []


@pytest.mark.parametrize("method,path,call,body", [
    ("GET", "/pools", ("GET", "pools"), None),
    ("GET", "/pools/web", ("GET", "pools/web"), None),
    ("POST", "/pools", ("POST", "pools"), {"poolid": "web"}),
    ("PUT", "/pools/web", ("PUT", "pools/web"), {"vms": "999"}),
    ("DELETE", "/pools/web", ("DELETE", "pools/web"), None),
])
def test_proxmox_errors_surface_as_500(client, pve, method, path, call, body):
    pve._replies[call] = pve_error("pool 'web' is not empty")
    r = client.request(method, f"{API}/{MINE}{path}", headers=_h(), json=body)
    assert r.status_code == 500 and "is not empty" in r.json()["detail"]


def test_routes_registered():
    from app.main import app
    paths = app.openapi()["paths"]
    assert set(paths[f"{API}/{{host_id}}/pools"]) == {"get", "post"}
    assert set(paths[f"{API}/{{host_id}}/pools/{{poolid}}"]) == {"get", "put", "delete"}

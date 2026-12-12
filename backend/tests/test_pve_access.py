"""Proxmox users & permissions (/pve-access, 18 routes) against a simulated PVE API.

Every route is driven through the app; the tests check the exact
access/* path, method and parameters proxied to Proxmox, that every route
except the role list is admin-only, per-host scoping for the one
non-admin route, and that Proxmox failures surface as 500 with the message.
"""
import pytest
from tests.pve_errors import pve_error
from fastapi.testclient import TestClient

from app.core.database import SessionLocal, engine
from app.core.security import create_access_token
from app.models.database import Base, ProxmoxHost, User, UserHostPermission, UserRole
from tests.test_ha_failover import FakePVE

API = "/api/v1/pve-access"
MINE, OTHER, INACTIVE = 1, 2, 3
U = "alice%40pve"  # what the frontend sends: encodeURIComponent("alice@pve")


@pytest.fixture
def pve(monkeypatch):
    from app.api import pve_access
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
    s.add_all([UserHostPermission(user_id=2, host_id=MINE, can_admin=True),
               UserHostPermission(user_id=3, host_id=MINE, can_view=True)])
    s.commit()
    s.close()
    fake = FakePVE()
    monkeypatch.setattr(pve_access, "_pve", lambda host: fake)
    return fake


@pytest.fixture
def client(pve):
    from app.main import app
    return TestClient(app)


def _h(username="admin"):
    return {"Authorization": "Bearer " + create_access_token({"sub": username, "tv": 0})}


# (method, url, json body, expected proxmox call, expected response)
OK = {"success": True}
CASES = [
    ("GET", "/users", None, ("GET", "access/users", {"full": 1}), None),
    ("GET", "/users?full=0", None, ("GET", "access/users", {"full": 0}), None),
    ("POST", "/users", {"userid": "alice@pve", "password": "s3cret-pass", "groups": "ops"},
     ("POST", "access/users", {"userid": "alice@pve", "password": "s3cret-pass", "groups": "ops"}), OK),
    ("PUT", f"/users/{U}", {"email": "a@example.com", "enable": 0},
     ("PUT", "access/users/alice@pve", {"email": "a@example.com", "enable": 0}), OK),
    ("DELETE", f"/users/{U}", None, ("DELETE", "access/users/alice@pve", {}), OK),
    ("GET", f"/users/{U}/tokens", None, ("GET", "access/users/alice@pve/token", {}), None),
    ("POST", f"/users/{U}/tokens/ci", {"privsep": 1, "comment": "CI"},
     ("POST", "access/users/alice@pve/token/ci", {"privsep": 1, "comment": "CI"}), None),
    ("DELETE", f"/users/{U}/tokens/ci", None, ("DELETE", "access/users/alice@pve/token/ci", {}), OK),
    ("GET", "/groups", None, ("GET", "access/groups", {}), None),
    ("GET", "/groups/ops", None, ("GET", "access/groups/ops", {}), None),
    ("POST", "/groups", {"groupid": "ops", "comment": "Operators"},
     ("POST", "access/groups", {"groupid": "ops", "comment": "Operators"}), OK),
    ("PUT", "/groups/ops", {"comment": "Ops team"}, ("PUT", "access/groups/ops", {"comment": "Ops team"}), OK),
    ("DELETE", "/groups/ops", None, ("DELETE", "access/groups/ops", {}), OK),
    ("GET", "/roles", None, ("GET", "access/roles", {}), None),
    ("POST", "/roles", {"roleid": "Auditor2", "privs": "Sys.Audit,VM.Audit"},
     ("POST", "access/roles", {"roleid": "Auditor2", "privs": "Sys.Audit,VM.Audit"}), OK),
    ("PUT", "/roles/Auditor2", {"privs": "Sys.Audit", "append": 1},
     ("PUT", "access/roles/Auditor2", {"privs": "Sys.Audit", "append": 1}), OK),
    ("DELETE", "/roles/Auditor2", None, ("DELETE", "access/roles/Auditor2", {}), OK),
    ("GET", "/acl", None, ("GET", "access/acl", {}), None),
    ("PUT", "/acl", {"path": "/vms/100", "roles": "PVEVMUser", "users": "alice@pve", "propagate": 1},
     ("PUT", "access/acl", {"path": "/vms/100", "roles": "PVEVMUser", "users": "alice@pve", "propagate": 1}), OK),
    ("PUT", "/acl", {"path": "/", "roles": "Administrator", "groups": "ops", "delete": 1},
     ("PUT", "access/acl", {"path": "/", "roles": "Administrator", "groups": "ops", "delete": 1}), OK),
]
IDS = [f"{m} {p}" for m, p, *_ in CASES]


@pytest.mark.parametrize("method,path,body,call,expected", CASES, ids=IDS)
def test_admin_route_proxies_exact_call(client, pve, method, path, body, call, expected):
    reply = [{"id": "x"}] if method == "GET" else {"tokenid": "ci", "value": "secret-uuid"}
    pve._replies[(call[0], call[1])] = reply
    r = client.request(method, API + "/" + str(MINE) + path, headers=_h(), json=body)
    assert r.status_code == 200, r.text
    assert pve._calls == [call]
    assert r.json() == (expected if expected is not None else reply)


def test_token_creation_returns_secret_once(client, pve):
    pve._replies[("POST", "access/users/alice@pve/token/ci")] = {
        "full-tokenid": "alice@pve!ci", "value": "0b1c-secret", "info": {"privsep": 1}}
    r = client.post(f"{API}/{MINE}/users/{U}/tokens/ci", headers=_h(), json={})
    assert r.json()["value"] == "0b1c-secret"
    assert pve._calls == [("POST", "access/users/alice@pve/token/ci", {})]


def test_empty_proxmox_list_becomes_empty_array(client, pve):
    for path in ("/users", "/groups", "/roles", "/acl", f"/users/{U}/tokens"):
        r = client.get(f"{API}/{MINE}{path}", headers=_h())
        assert r.status_code == 200 and r.json() == [], path


@pytest.mark.parametrize("method,path,body,call,expected", CASES, ids=IDS)
@pytest.mark.parametrize("user", ["oper", "viewer"])
def test_non_admins_refused_except_role_list(client, pve, user, method, path, body, call, expected):
    r = client.request(method, API + "/" + str(MINE) + path, headers=_h(user), json=body)
    if (method, path) == ("GET", "/roles"):
        assert r.status_code == 200
        assert pve._calls == [call]
    else:
        assert r.status_code == 403 and r.json()["detail"] == "Admin privileges required"
        assert pve._calls == []


def test_role_list_is_host_scoped(client, pve):
    r = client.get(f"{API}/{OTHER}/roles", headers=_h("viewer"))
    assert r.status_code == 403 and r.json()["detail"] == "No access to this Proxmox host"
    assert pve._calls == []


def test_unauthenticated_is_refused(client, pve):
    assert client.get(f"{API}/{MINE}/roles").status_code == 401
    assert client.delete(f"{API}/{MINE}/users/{U}").status_code == 401
    assert pve._calls == []


@pytest.mark.parametrize("host_id", [INACTIVE, 999])
def test_unknown_or_inactive_host_is_404(client, pve, host_id):
    for method, path in (("GET", "/users"), ("DELETE", f"/users/{U}"), ("PUT", "/acl")):
        r = client.request(method, f"{API}/{host_id}{path}", headers=_h(), json={"path": "/"})
        assert r.status_code == 404 and r.json()["detail"] == "Proxmox host not found"
    assert pve._calls == []


@pytest.mark.parametrize("method,path,body,call,expected", CASES, ids=IDS)
def test_proxmox_errors_surface_as_500(client, pve, method, path, body, call, expected):
    pve._replies[(call[0], call[1])] = pve_error("parameter verification failed", 400)
    r = client.request(method, API + "/" + str(MINE) + path, headers=_h(), json=body)
    assert r.status_code == 500
    assert "parameter verification failed" in r.json()["detail"]


def test_bodies_are_required_where_proxmox_needs_them(client, pve):
    for method, path in (("POST", "/users"), ("PUT", f"/users/{U}"), ("POST", "/groups"),
                         ("POST", "/roles"), ("PUT", "/roles/x"), ("PUT", "/acl")):
        r = client.request(method, f"{API}/{MINE}{path}", headers=_h())
        assert r.status_code == 422, (method, path)
    assert pve._calls == []


def test_eighteen_routes_registered():
    from app.main import app
    ops = {(m, p) for p, item in app.openapi()["paths"].items() if p.startswith(API)
           for m in item}
    assert len(ops) == 18

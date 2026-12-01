"""LXC containers on the node page: create, power actions, config, delete (app/api/node.py).

Proxmox is a recording FakePVE; route functions are called directly for the exact
API calls, and through TestClient for routing, roles and host scoping.
"""
import inspect
import types

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.api import node
from app.api.auth import get_current_user, require_operator
from app.core.database import SessionLocal, engine
from app.core.security import create_access_token
from app.models.database import Base, ProxmoxHost, User, UserHostPermission, UserRole
from tests.test_ha_failover import FakePVE

OPER = types.SimpleNamespace(id=7)
UPID = "UPID:pve1:0001:lxc"
CT = "nodes/pve1/lxc"


@pytest.fixture
def pve(monkeypatch):
    fake = FakePVE()
    fake.tasks = []
    monkeypatch.setattr(node, "_get_host", lambda host_id, db: object())
    monkeypatch.setattr(node, "_pve", lambda host: fake)
    monkeypatch.setattr(node.task_tracker, "register",
                        lambda upid, host_id, nd, desc, **kw: fake.tasks.append((upid, host_id, nd, desc, kw)))
    return fake


def writes(fake):
    return [c for c in fake._calls if c[0] != "GET"]


# ── create ────────────────────────────────────────────────────────────────

GOOD = {"vmid": 150, "hostname": "web-1", "memory": 512, "cores": 2, "password": "s3cretpass",
        "ostemplate": "local:vztmpl/debian-12.tar.zst", "storage": "local-lvm", "rootfs": "local-lvm:8",
        "net0": "name=eth0,bridge=vmbr0,ip=dhcp", "unprivileged": 1}


def test_create_forwards_every_field_and_registers_task(pve):
    pve._replies[("POST", CT)] = UPID
    assert node.create_lxc(1, "pve1", dict(GOOD), db=None, current_user=OPER) == {"upid": UPID}
    assert writes(pve) == [("POST", CT, GOOD)]
    assert pve.tasks == [(UPID, 1, "pve1", "Create LXC 150",
                          {"user_id": 7, "vmid": 150, "task_type": "vzcreate"})]


def test_create_without_vmid_lets_proxmox_pick(pve):
    pve._replies[("POST", CT)] = UPID
    body = {k: v for k, v in GOOD.items() if k != "vmid"}
    node.create_lxc(1, "pve1", body, db=None, current_user=OPER)
    assert writes(pve) == [("POST", CT, body)]
    assert pve.tasks[0][3] == "Create LXC" and pve.tasks[0][4]["vmid"] is None


@pytest.mark.parametrize("bad, message", [
    ({"vmid": 99}, "vmid must be between 100 and 999999999"),
    ({"vmid": "abc"}, "vmid must be an integer"),
    ({"hostname": "web 1"}, "hostname cannot contain spaces"),
    ({"hostname": "-web"}, "hostname must start and end with alphanumeric"),
    ({"hostname": "web.example"}, "hostname must start and end with alphanumeric"),
    ({"hostname": "a" * 64}, "63 characters or fewer"),
    ({"hostname": "  "}, "hostname cannot be empty"),
    ({"memory": 32}, "memory must be at least 64 MB"),
    ({"memory": 4194305}, "memory must be at most"),
    ({"cores": 0}, "cores must be between 1 and 512"),
    ({"cores": "x"}, "cores must be an integer"),
    ({"password": "short"}, "password must be at least 8 characters"),
])
def test_create_rejects_bad_fields_before_calling_proxmox(pve, bad, message):
    with pytest.raises(HTTPException) as e:
        node.create_lxc(1, "pve1", {**GOOD, **bad}, db=None, current_user=OPER)
    assert e.value.status_code == 422 and message in e.value.detail
    assert pve._calls == [] and pve.tasks == []


def test_create_reports_every_bad_field_at_once(pve):
    with pytest.raises(HTTPException) as e:
        node.create_lxc(1, "pve1", {**GOOD, "vmid": 5, "memory": 1, "password": "x"}, db=None, current_user=OPER)
    assert e.value.detail.count(";") == 2


def test_create_proxmox_error_is_500_with_message(pve):
    pve._replies[("POST", CT)] = RuntimeError("500 Internal Server Error: CT 150 already exists")
    with pytest.raises(HTTPException) as e:
        node.create_lxc(1, "pve1", dict(GOOD), db=None, current_user=OPER)
    assert e.value.status_code == 500 and "already exists" in e.value.detail
    assert pve.tasks == []


# ── power ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("action", ["start", "stop", "shutdown", "reboot", "suspend", "resume"])
def test_power_action_posts_status_endpoint(pve, action):
    pve._replies[("POST", f"{CT}/150/status/{action}")] = UPID
    assert node.ct_action(1, "pve1", 150, action, db=None, current_user=OPER) == {"upid": UPID}
    assert writes(pve) == [("POST", f"{CT}/150/status/{action}", {})]
    assert pve.tasks == [(UPID, 1, "pve1", f"LXC 150 {action}",
                          {"user_id": 7, "vmid": 150, "task_type": f"vz{action}"})]


@pytest.mark.parametrize("action", ["destroy", "delete", "current", "start;reboot", "snapshots", "clone"])
def test_power_action_rejects_anything_else(pve, action):
    with pytest.raises(HTTPException) as e:
        node.ct_action(1, "pve1", 150, action, db=None, current_user=OPER)
    assert e.value.status_code == 400 and "Invalid action" in e.value.detail
    assert pve._calls == []


def test_power_action_proxmox_error(pve):
    pve._replies[("POST", f"{CT}/150/status/start")] = RuntimeError("CT 150 is locked (backup)")
    with pytest.raises(HTTPException) as e:
        node.ct_action(1, "pve1", 150, "start", db=None, current_user=OPER)
    assert e.value.status_code == 500 and "locked" in e.value.detail
    assert pve.tasks == []


def test_power_action_clears_host_cache(pve):
    node.pve_cache.set("pve:1:nodes/pve1/lxc", ["stale"], ttl=60)
    node.pve_cache.set("pve:2:nodes/pve9/lxc", ["other"], ttl=60)
    node.ct_action(1, "pve1", 150, "stop", db=None, current_user=OPER)
    assert node.pve_cache.get("pve:1:nodes/pve1/lxc") is None
    assert node.pve_cache.get("pve:2:nodes/pve9/lxc") == ["other"]


def test_status_reads_current(pve):
    pve._replies[("GET", f"{CT}/150/status/current")] = {"status": "running"}
    assert node.get_ct_status(1, "pve1", 150, db=None, current_user=OPER) == {"status": "running"}


# ── config ────────────────────────────────────────────────────────────────

def test_config_get_returns_proxmox_config(pve):
    cfg = {"hostname": "web-1", "memory": 512, "rootfs": "local-lvm:vm-150-disk-0,size=8G"}
    pve._replies[("GET", f"{CT}/150/config")] = cfg
    assert node.get_ct_config(1, "pve1", 150, db=None, current_user=OPER) == cfg


def test_config_update_puts_exact_fields(pve):
    body = {"memory": 1024, "cores": 4, "swap": 256, "description": "web", "delete": "mp0"}
    assert node.update_ct_config(1, "pve1", 150, dict(body), db=None, current_user=OPER) == {"success": True}
    assert writes(pve) == [("PUT", f"{CT}/150/config", body)]


def test_config_errors_are_500(pve):
    pve._replies[("GET", f"{CT}/150/config")] = RuntimeError("Configuration file 'nodes/pve1/lxc/150.conf' does not exist")
    pve._replies[("PUT", f"{CT}/150/config")] = RuntimeError("400 Parameter verification failed: memory")
    with pytest.raises(HTTPException) as e:
        node.get_ct_config(1, "pve1", 150, db=None, current_user=OPER)
    assert e.value.status_code == 500 and "does not exist" in e.value.detail
    with pytest.raises(HTTPException) as e:
        node.update_ct_config(1, "pve1", 150, {"memory": -1}, db=None, current_user=OPER)
    assert e.value.status_code == 500 and "Parameter verification failed" in e.value.detail


# ── delete ────────────────────────────────────────────────────────────────

def test_delete_destroys_and_registers_task(pve):
    pve._replies[("DELETE", f"{CT}/150")] = UPID
    assert node.delete_ct(1, "pve1", 150, db=None, current_user=OPER) == {"upid": UPID}
    assert writes(pve) == [("DELETE", f"{CT}/150", {})]
    assert pve.tasks == [(UPID, 1, "pve1", "Delete LXC 150",
                          {"user_id": 7, "vmid": 150, "task_type": "vzdestroy"})]


def test_delete_proxmox_error(pve):
    pve._replies[("DELETE", f"{CT}/150")] = RuntimeError("CT 150 is running - stop it first")
    with pytest.raises(HTTPException) as e:
        node.delete_ct(1, "pve1", 150, db=None, current_user=OPER)
    assert e.value.status_code == 500 and "running" in e.value.detail and pve.tasks == []


# ── list ──────────────────────────────────────────────────────────────────

def test_list_offline_node_is_empty_and_other_errors_500(pve):
    node.pve_cache.clear_prefix("pve:1:")
    pve._replies[("GET", CT)] = RuntimeError("Max retries exceeded: No route to host")
    assert node.list_containers(1, "pve1", db=None, current_user=OPER) == []
    pve._replies[("GET", CT)] = RuntimeError("403 Forbidden: Permission check failed")
    with pytest.raises(HTTPException) as e:
        node.list_containers(1, "pve1", db=None, current_user=OPER)
    assert e.value.status_code == 500
    node.pve_cache.clear_prefix("pve:1:")


# ── roles, routing and host scoping over HTTP ─────────────────────────────

def test_role_dependencies():
    def dep(fn):
        return inspect.signature(fn).parameters["current_user"].default.dependency
    for fn in (node.list_containers, node.get_ct_config, node.get_ct_status):
        assert dep(fn) is get_current_user
    for fn in (node.create_lxc, node.ct_action, node.update_ct_config, node.delete_ct):
        assert dep(fn) is require_operator


@pytest.fixture
def http(monkeypatch, pve):
    from app.core.config import settings
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    for uid, name, role in ((1, "admin", UserRole.ADMIN), (2, "oper", UserRole.OPERATOR), (3, "viewer", UserRole.VIEWER)):
        s.add(User(id=uid, username=name, email=f"{name}@example.com", hashed_password="x", role=role))
    for hid in (1, 2):
        s.add(ProxmoxHost(id=hid, name=f"h{hid}", hostname=f"h{hid}.invalid", username="root@pam", is_active=True))
    s.flush()
    s.add_all([UserHostPermission(user_id=2, host_id=1, can_view=True),
               UserHostPermission(user_id=3, host_id=1, can_view=True)])
    s.commit()
    s.close()
    from app.main import app
    return TestClient(app)


def _h(user):
    return {"Authorization": "Bearer " + create_access_token({"sub": user, "tv": 0})}


BASE = "/api/v1/pve-node/{h}/nodes/pve1/lxc"


@pytest.mark.parametrize("method, path, body", [
    ("POST", "", GOOD),
    ("POST", "/150/start", None),
    ("PUT", "/150/config", {"memory": 1024}),
    ("DELETE", "/150", None),
])
def test_viewer_cannot_change_containers(http, pve, method, path, body):
    r = http.request(method, BASE.format(h=1) + path, headers=_h("viewer"), json=body)
    assert r.status_code == 403 and writes(pve) == []


@pytest.mark.parametrize("method, path, body", [
    ("GET", "/150/config", None),
    ("POST", "", GOOD),
    ("POST", "/150/stop", None),
    ("PUT", "/150/config", {"memory": 1024}),
    ("DELETE", "/150", None),
])
def test_operator_refused_on_ungranted_host(http, pve, method, path, body):
    r = http.request(method, BASE.format(h=2) + path, headers=_h("oper"), json=body)
    assert r.status_code == 403 and r.json()["detail"] == "No access to this Proxmox host"
    assert pve._calls == []


def test_operator_drives_container_on_granted_host(http, pve):
    pve._replies[("POST", f"{CT}/150/status/shutdown")] = UPID
    r = http.post(BASE.format(h=1) + "/150/shutdown", headers=_h("oper"))
    assert r.status_code == 200 and r.json() == {"upid": UPID}
    r = http.put(BASE.format(h=1) + "/150/config", headers=_h("oper"), json={"cores": 2})
    assert r.status_code == 200
    r = http.post(BASE.format(h=1), headers=_h("oper"), json={**GOOD, "hostname": "bad name"})
    assert r.status_code == 422
    assert writes(pve) == [("POST", f"{CT}/150/status/shutdown", {}), ("PUT", f"{CT}/150/config", {"cores": 2})]
    assert pve.tasks[0][4]["user_id"] == 2


@pytest.mark.parametrize("name, method, path", [
    ("snapshots", "POST", "nodes/pve1/lxc/150/snapshot"),
    ("clone", "POST", "nodes/pve1/lxc/150/clone"),
    ("migrate", "POST", "nodes/pve1/lxc/150/migrate"),
    ("termproxy", "POST", "nodes/pve1/lxc/150/termproxy"),
    ("resize", "PUT", "nodes/pve1/lxc/150/resize"),
])
def test_named_ct_routes_are_not_swallowed_by_power_action(http, pve, name, method, path):
    # POST /lxc/{vmid}/{action} used to be registered first and answered these with 400.
    body = {"snapname": "s1", "newid": 151, "target": "pve2", "disk": "rootfs", "size": "+1G"}
    r = http.post(BASE.format(h=1) + f"/150/{name}", headers=_h("admin"), json=body)
    assert "Invalid action" not in r.text
    assert any(c[0] == method and c[1] == path for c in pve._calls), (name, r.status_code, r.text[:200])

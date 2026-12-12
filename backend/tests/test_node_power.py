"""Proxmox OS-level node power (shutdown / reboot) against a simulated PVE API.

POST /pve-node/{host_id}/nodes/{node}/status/{command} must send exactly
nodes/{node}/status with command=<shutdown|reboot>, refuse anything else
before reaching Proxmox, be admin-only, and turn Proxmox failures into 502.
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
    s.add_all([UserHostPermission(user_id=2, host_id=MINE, can_admin=True),
               UserHostPermission(user_id=3, host_id=MINE, can_view=True)])
    s.commit()
    s.close()
    fake = FakePVE()
    hosts_seen = []

    def _pve(host):
        hosts_seen.append(host.id)
        return fake
    monkeypatch.setattr(node_api, "_pve", _pve)
    fake.hosts_seen = hosts_seen
    return fake


@pytest.fixture
def client(pve):
    from app.main import app
    return TestClient(app)


def _h(username="admin"):
    return {"Authorization": "Bearer " + create_access_token({"sub": username, "tv": 0})}


def _calls(fake):
    return list(fake._calls)


@pytest.mark.parametrize("command", ["shutdown", "reboot"])
def test_admin_power_command_posts_node_status(client, pve, command):
    r = client.post(f"{API}/{MINE}/nodes/pve2/status/{command}", headers=_h())
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "success", "command": command, "node": "pve2"}
    assert _calls(pve) == [("POST", "nodes/pve2/status", {"command": command})]
    assert pve.hosts_seen == [MINE]


@pytest.mark.parametrize("command", ["stop", "start", "wakeonlan", "REBOOT", "reboot;id", "poweroff"])
def test_unknown_command_is_refused_before_proxmox(client, pve, command):
    r = client.post(f"{API}/{MINE}/nodes/pve2/status/{command}", headers=_h())
    assert r.status_code == 400
    assert "Invalid command" in r.json()["detail"]
    assert _calls(pve) == []


@pytest.mark.parametrize("user", ["oper", "viewer"])
def test_non_admins_are_refused(client, pve, user):
    r = client.post(f"{API}/{MINE}/nodes/pve2/status/reboot", headers=_h(user))
    assert r.status_code == 403
    assert _calls(pve) == []


def test_unauthenticated_is_refused(client, pve):
    r = client.post(f"{API}/{MINE}/nodes/pve2/status/reboot")
    assert r.status_code == 401
    assert _calls(pve) == []


def test_unknown_or_inactive_host_is_404(client, pve):
    for host_id in (INACTIVE, 999):
        r = client.post(f"{API}/{host_id}/nodes/pve2/status/shutdown", headers=_h())
        assert r.status_code == 404 and r.json()["detail"] == "Proxmox host not found"
    assert _calls(pve) == []


def test_admin_reaches_any_host(client, pve):
    r = client.post(f"{API}/{OTHER}/nodes/pve9/status/reboot", headers=_h())
    assert r.status_code == 200
    assert _calls(pve) == [("POST", "nodes/pve9/status", {"command": "reboot"})]
    assert pve.hosts_seen == [OTHER]


def test_proxmox_failure_is_502(client, pve):
    pve._replies[("POST", "nodes/pve2/status")] = pve_error("Permission check failed (/nodes/pve2, Sys.PowerMgmt)", 403)
    r = client.post(f"{API}/{MINE}/nodes/pve2/status/shutdown", headers=_h())
    assert r.status_code == 502
    assert r.json()["detail"].startswith("Proxmox error:") and "Sys.PowerMgmt" in r.json()["detail"]


def test_route_is_admin_only_and_registered():
    import inspect
    from app.api import node
    from app.api.auth import require_admin
    dep = inspect.signature(node.node_power_command).parameters["current_user"].default.dependency
    assert dep is require_admin
    from app.main import app
    assert "post" in app.openapi()["paths"]["/api/v1/pve-node/{host_id}/nodes/{node}/status/{command}"]

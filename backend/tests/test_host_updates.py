"""Host package updates (updates-mgmt PVE refresh/apply) against a simulated PVE API.

Checks the exact apt calls sent to Proxmox for refresh, that apply runs apt-get
over SSH (Proxmox has no install-updates API: POST nodes/{n}/apt/upgrade is a
501) as a depl0y job answered by the task-status route, task-tracker
registration, the per-node apply rate limit and 409 while a run is active,
audit entries, role rules (refresh: operator, apply: admin), per-host scoping
and Proxmox failures. Nothing here touches a real server: SSH is faked.
"""
import pytest
import requests
from tests.pve_errors import pve_error
from fastapi.testclient import TestClient

from app.core.database import SessionLocal, engine
from app.core.security import create_access_token
from app.models.database import AuditLog, Base, ProxmoxHost, User, UserHostPermission, UserRole
from tests.test_ha_failover import FakePVE

API = "/api/v1/updates-mgmt/pve"
MINE, OTHER, INACTIVE = 1, 2, 3
UPID_REFRESH = "UPID:pve1:00001111:00002222:65000000:aptupdate::root@pam:"
CLUSTER = [{"type": "cluster", "name": "c"},
           {"type": "node", "name": "pve1", "ip": "10.0.0.1", "online": 1, "local": 1},
           {"type": "node", "name": "pve2", "ip": "10.0.0.2", "online": 1}]


@pytest.fixture
def pve(monkeypatch):
    from app.api import updates_mgmt
    from app.core.config import settings
    from app.services.task_tracker import task_tracker
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    monkeypatch.setattr(updates_mgmt, "_rate_limit_state", {})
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
    from app.services import host_upgrade
    monkeypatch.setattr(host_upgrade, "_jobs", {})
    monkeypatch.setattr(host_upgrade, "_active", {})
    monkeypatch.setattr(host_upgrade, "_done", {})
    fake = FakePVE(replies={
        ("POST", "nodes/pve1/apt/update"): UPID_REFRESH,
        ("GET", "nodes/pve1/apt/update"): [{"Package": "pve-manager", "Version": "9.1.2"}],
        ("GET", "cluster/status"): CLUSTER,
    })
    fake.tasks = []
    fake.ssh = []          # (ip, command, timeout, jump) per run_on_node call
    fake.finished = []     # (upid, status, exitstatus) per task_tracker.update_status
    monkeypatch.setattr(updates_mgmt, "_pve", lambda host: fake)
    monkeypatch.setattr(host_upgrade, "ssh_address", lambda host: "10.0.0.1")

    def run_on_node(ip, command, stdin=None, timeout=120, jump=None, once=False):
        fake.ssh.append((ip, command, timeout, jump))
        return "Reading package lists...\n0 upgraded\ndepl0y-apt-exit:0\n"
    monkeypatch.setattr(host_upgrade, "run_on_node", run_on_node)
    monkeypatch.setattr(task_tracker, "register",
                        lambda upid, host_id, node, description, **kw:
                        fake.tasks.append((upid, host_id, node, description, kw)))
    monkeypatch.setattr(task_tracker, "update_status",
                        lambda upid, status, exit_status=None: fake.finished.append((upid, status, exit_status)))
    return fake


@pytest.fixture
def client(pve):
    from app.main import app
    return TestClient(app)


def _h(username="admin"):
    return {"Authorization": "Bearer " + create_access_token({"sub": username, "tv": 0})}


def _audit():
    s = SessionLocal()
    try:
        return [(a.user_id, a.resource_type, a.resource_id, a.details)
                for a in s.query(AuditLog).filter(AuditLog.action == "apt_upgrade").all()]
    finally:
        s.close()


# ── refresh ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("user,uid", [("admin", 1), ("oper", 2)])
def test_refresh_posts_apt_update_and_tracks_task(client, pve, user, uid):
    r = client.post(f"{API}/{MINE}/pve1/refresh", headers=_h(user))
    assert r.status_code == 200, r.text
    assert r.json() == {"upid": UPID_REFRESH, "host_id": MINE, "node": "pve1"}
    assert pve._calls == [("POST", "nodes/pve1/apt/update", {})]
    assert pve.tasks == [(UPID_REFRESH, MINE, "pve1", "APT refresh packages on pve1",
                          {"user_id": uid, "task_type": "aptupdate"})]


def test_refresh_refuses_viewer(client, pve):
    r = client.post(f"{API}/{MINE}/pve1/refresh", headers=_h("viewer"))
    assert r.status_code == 403
    assert pve._calls == [] and pve.tasks == []


def test_refresh_proxmox_failure_is_502_without_task(client, pve):
    pve._replies[("POST", "nodes/pve1/apt/update")] = pve_error("apt lock held by another process")
    r = client.post(f"{API}/{MINE}/pve1/refresh", headers=_h())
    assert r.status_code == 502 and "apt lock" in r.json()["detail"]
    assert pve.tasks == []


def test_refresh_survives_task_tracker_failure(client, pve, monkeypatch):
    from app.services.task_tracker import task_tracker

    def boom(*a, **kw):
        raise RuntimeError("tracker down")
    monkeypatch.setattr(task_tracker, "register", boom)
    r = client.post(f"{API}/{MINE}/pve1/refresh", headers=_h())
    assert r.status_code == 200 and r.json()["upid"] == UPID_REFRESH


# ── apply ──────────────────────────────────────────────────────────────────

DIST_UPGRADE = ("export DEBIAN_FRONTEND=noninteractive APT_LISTCHANGES_FRONTEND=none; "
                "{ apt-get update && apt-get -y -o Dpkg::Options::=--force-confdef "
                "-o Dpkg::Options::=--force-confold -o DPkg::Lock::Timeout=120 dist-upgrade; } 2>&1; "
                "echo \"depl0y-apt-exit:$?\"")


def _wait(upid):
    from app.services import host_upgrade
    assert host_upgrade.wait(upid, 5)


def test_apply_all_runs_dist_upgrade_over_ssh_audits_and_tracks(client, pve):
    r = client.post(f"{API}/{MINE}/pve1/apply", headers=_h())
    assert r.status_code == 200, r.text
    upid = r.json()["upid"]
    assert upid.startswith("depl0y-apt:")
    assert r.json() == {"upid": upid, "host_id": MINE, "node": "pve1", "packages": None}
    _wait(upid)
    # No write to the Proxmox API at all: the old POST nodes/pve1/apt/upgrade is gone.
    assert [c for c in pve._calls if c[0] != "GET"] == []
    assert pve.ssh == [("10.0.0.1", DIST_UPGRADE, 3600, "10.0.0.1")]
    assert pve.tasks == [(upid, MINE, "pve1", "APT upgrade all packages on pve1",
                          {"user_id": 1, "task_type": "aptupgrade"})]
    assert pve.finished == [(upid, "stopped", "OK")]
    assert _audit() == [(1, "node", MINE, {"host_name": "h1", "node": "pve1", "packages": "all",
                                           "upid": upid})]


def test_apply_other_node_uses_its_cluster_ip_and_jumps_via_api_node(client, pve):
    r = client.post(f"{API}/{MINE}/pve2/apply", headers=_h())
    assert r.status_code == 200, r.text
    _wait(r.json()["upid"])
    assert [(ip, jump) for ip, _, _, jump in pve.ssh] == [("10.0.0.2", "10.0.0.1")]


def test_apply_selected_packages_only_upgrades_those(client, pve):
    r = client.post(f"{API}/{MINE}/pve1/apply", headers=_h(),
                    json={"packages": ["pve-manager", "proxmox-ve"]})
    assert r.status_code == 200
    assert r.json()["packages"] == ["pve-manager", "proxmox-ve"]
    _wait(r.json()["upid"])
    cmd = pve.ssh[0][1]
    assert "install --only-upgrade pve-manager proxmox-ve; }" in cmd and "dist-upgrade" not in cmd
    assert pve.tasks[0][3] == "APT upgrade 2 package(s) on pve1"
    assert _audit()[0][3]["packages"] == ["pve-manager", "proxmox-ve"]


@pytest.mark.parametrize("body", [{"packages": []}, {"packages": "pve-manager"}, {"other": 1}])
def test_apply_treats_non_list_packages_as_all(client, pve, body):
    r = client.post(f"{API}/{MINE}/pve1/apply", headers=_h(), json=body)
    assert r.status_code == 200 and r.json()["packages"] is None
    _wait(r.json()["upid"])
    assert pve.ssh[0][1] == DIST_UPGRADE


@pytest.mark.parametrize("bad", ["pve-manager; reboot", "-oAPT::Foo=1", "$(id)", "Upper", "a", 5])
def test_apply_refuses_invalid_package_names(client, pve, bad):
    r = client.post(f"{API}/{MINE}/pve1/apply", headers=_h(), json={"packages": ["vim", bad]})
    assert r.status_code == 400 and "Invalid package name" in r.json()["detail"]
    assert pve.ssh == [] and pve.tasks == [] and _audit() == []


def test_apply_is_rate_limited_per_node(client, pve):
    r = client.post(f"{API}/{MINE}/pve1/apply", headers=_h())
    assert r.status_code == 200
    _wait(r.json()["upid"])
    r = client.post(f"{API}/{MINE}/pve1/apply", headers=_h())
    assert r.status_code == 429
    assert len(pve.ssh) == 1
    # A different node on the same host is not affected.
    r = client.post(f"{API}/{MINE}/pve2/apply", headers=_h())
    assert r.status_code == 200
    _wait(r.json()["upid"])


def test_apply_while_running_is_409(client, pve, monkeypatch):
    import threading
    from app.api import updates_mgmt
    from app.services import host_upgrade
    release = threading.Event()

    def slow(ip, command, stdin=None, timeout=120, jump=None, once=False):
        release.wait(5)
        return "depl0y-apt-exit:0\n"
    monkeypatch.setattr(host_upgrade, "run_on_node", slow)
    first = client.post(f"{API}/{MINE}/pve1/apply", headers=_h())
    assert first.status_code == 200
    updates_mgmt._rate_limit_state.clear()          # 409 must not depend on the rate limit
    r = client.post(f"{API}/{MINE}/pve1/apply", headers=_h())
    assert r.status_code == 409 and "already being installed" in r.json()["detail"]
    status = client.get(f"{API}/{MINE}/pve1/task/{first.json()['upid']}", headers=_h()).json()
    assert status["status"] == "running" and "exitstatus" not in status
    release.set()
    _wait(first.json()["upid"])
    assert client.post(f"{API}/{MINE}/pve1/apply", headers=_h()).status_code == 200


@pytest.mark.parametrize("user", ["oper", "viewer"])
def test_apply_is_admin_only(client, pve, user):
    r = client.post(f"{API}/{MINE}/pve1/apply", headers=_h(user))
    assert r.status_code == 403
    assert pve._calls == [] and pve.ssh == [] and pve.tasks == [] and _audit() == []


def test_apply_cluster_status_failure_is_502_without_audit_or_task(client, pve):
    pve._replies[("GET", "cluster/status")] = pve_error("permission denied", 401)
    r = client.post(f"{API}/{MINE}/pve1/apply", headers=_h())
    assert r.status_code == 502 and "permission denied" in r.json()["detail"]
    assert pve.ssh == [] and pve.tasks == [] and _audit() == []


def test_apply_unknown_or_offline_node(client, pve):
    r = client.post(f"{API}/{MINE}/nope/apply", headers=_h())
    assert r.status_code == 404 and "not part of" in r.json()["detail"]
    pve._replies[("GET", "cluster/status")] = [dict(CLUSTER[1]), dict(CLUSTER[2], online=0)]
    r = client.post(f"{API}/{MINE}/pve2/apply", headers=_h())
    assert r.status_code == 409 and "offline" in r.json()["detail"]
    assert pve.ssh == [] and _audit() == []


def test_failed_upgrade_reports_exit_code_and_output_tail(client, pve, monkeypatch):
    from app.services import host_upgrade
    monkeypatch.setattr(host_upgrade, "run_on_node", lambda ip, cmd, **kw:
                        "E: Could not get lock /var/lib/dpkg/lock-frontend\ndepl0y-apt-exit:100\n")
    upid = client.post(f"{API}/{MINE}/pve1/apply", headers=_h()).json()["upid"]
    _wait(upid)
    st = client.get(f"{API}/{MINE}/pve1/task/{upid}", headers=_h("viewer")).json()
    assert st["status"] == "stopped" and st["exitstatus"] == "apt-get exited with code 100"
    assert "E: Could not get lock /var/lib/dpkg/lock-frontend" in st["log"]
    assert pve.finished == [(upid, "stopped", "apt-get exited with code 100")]


def test_task_status_for_job_is_answered_locally_and_scoped(client, pve):
    upid = client.post(f"{API}/{MINE}/pve1/apply", headers=_h()).json()["upid"]
    _wait(upid)
    n_calls = len(pve._calls)
    r = client.get(f"{API}/{MINE}/pve1/task/{upid}", headers=_h("viewer"))
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "stopped" and body["exitstatus"] == "OK" and body["upid"] == upid
    assert body["log"][-1] == "depl0y-apt-exit:0"
    assert len(pve._calls) == n_calls          # no Proxmox call for a depl0y job id
    # The same id under another node, or an unknown job id, is 404.
    assert client.get(f"{API}/{MINE}/pve2/task/{upid}", headers=_h()).status_code == 404
    assert client.get(f"{API}/{MINE}/pve1/task/depl0y-apt:nope", headers=_h()).status_code == 404


# ── host resolution & scoping ────────────────────────────────────────────────

@pytest.mark.parametrize("action", ["refresh", "apply"])
def test_unknown_or_inactive_host_is_404(client, pve, action):
    for host_id in (INACTIVE, 999):
        r = client.post(f"{API}/{host_id}/pve1/{action}", headers=_h())
        assert r.status_code == 404
    assert pve._calls == []


def test_operator_cannot_refresh_ungranted_host(client, pve):
    r = client.post(f"{API}/{OTHER}/pve1/refresh", headers=_h("oper"))
    assert r.status_code == 403 and r.json()["detail"] == "No access to this Proxmox host"
    assert pve._calls == []


def test_list_and_task_status_proxy_to_proxmox(client, pve):
    r = client.get(f"{API}/{MINE}/pve1", headers=_h("viewer"))
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 1 and body["updates"][0]["Package"] == "pve-manager"
    pve._replies[("GET", f"nodes/pve1/tasks/{UPID_REFRESH}/status")] = {"status": "stopped", "exitstatus": "OK"}
    r = client.get(f"{API}/{MINE}/pve1/task/{UPID_REFRESH}", headers=_h("viewer"))
    assert r.status_code == 200 and r.json() == {"status": "stopped", "exitstatus": "OK"}


def test_list_reports_proxmox_error_inline(client, pve):
    pve._replies[("GET", "nodes/pve1/apt/update")] = requests.exceptions.ConnectionError("connection refused")
    r = client.get(f"{API}/{MINE}/pve1", headers=_h())
    assert r.status_code == 200
    assert r.json()["count"] == 0 and "could not connect" in r.json()["error"]


def test_overview_is_scoped_to_callers_hosts(client, pve):
    pve._replies[("GET", "nodes")] = [{"node": "pve1"}]
    r = client.get("/api/v1/updates-mgmt/overview", headers=_h("viewer"))
    assert r.status_code == 200
    assert {i["host_id"] for i in r.json()["items"]} == {MINE}
    r = client.get("/api/v1/updates-mgmt/overview", headers=_h())
    assert {i["host_id"] for i in r.json()["items"]} == {MINE, OTHER}

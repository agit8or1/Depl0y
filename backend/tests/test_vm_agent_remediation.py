"""VM-agent remediation: a fixed allow-list of actions, queued by an admin,
pulled once by the agent, results recorded; plus the embedded agent's package
manager detection and action mapping, run with a fake subprocess layer."""
import json
import subprocess
import types
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.api import vm_agent
from app.core.database import SessionLocal, engine
from app.core.security import create_access_token
from tests.auth_headers import BearerHeaders
from app.models.database import (
    AuditLog, Base, OSType, ProxmoxHost, SystemSettings, User, UserHostPermission, UserRole,
    VirtualMachine, VmAgent, VmAgentAction, VmAgentEnrollment,
)
from app.core.timeutil import utcnow

API = "/api/v1/vm-agent"
MINE, OTHER = 1, 2
VM_MINE, VM_OTHER = 40, 50
TOKEN_MINE = "11111111-1111-1111-1111-111111111111"
TOKEN_OTHER = "22222222-2222-2222-2222-222222222222"
TOKEN_LOOSE = "33333333-3333-3333-3333-333333333333"
AGENT_MINE, AGENT_OTHER, AGENT_LOOSE = 1, 2, 3
DENIED = "No access to this Proxmox host"


@pytest.fixture(autouse=True)
def db(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    for uid, name, role in ((1, "admin", UserRole.ADMIN), (2, "oper", UserRole.OPERATOR),
                            (3, "viewer", UserRole.VIEWER)):
        s.add(User(id=uid, username=name, email=f"{name}@example.com", hashed_password="x", role=role))
    for hid in (MINE, OTHER):
        s.add(ProxmoxHost(id=hid, name=f"h{hid}", hostname=f"h{hid}.invalid", username="root@pam", is_active=False))
    s.flush()
    s.add_all([UserHostPermission(user_id=2, host_id=MINE, can_view=True),
               UserHostPermission(user_id=3, host_id=MINE, can_view=True)])
    for vid, hid in ((VM_MINE, MINE), (VM_OTHER, OTHER)):
        s.add(VirtualMachine(id=vid, name=f"vm{vid}", hostname=f"vm{vid}", proxmox_host_id=hid, vmid=vid,
                             os_type=OSType.UBUNTU, cpu_cores=1, memory=512, disk_size=8,
                             username="u", password="p", created_by=1))
    s.flush()
    for aid, vid, tok in ((AGENT_MINE, VM_MINE, TOKEN_MINE), (AGENT_OTHER, VM_OTHER, TOKEN_OTHER),
                          (AGENT_LOOSE, None, TOKEN_LOOSE)):
        s.add(VmAgent(id=aid, vm_id=vid, token_hash=vm_agent._hash_token(tok), hostname=f"agent{aid}", enabled=True,
                      registered_at=utcnow()))
    s.add(SystemSettings(key="linux_vm_agent_enabled", value="true"))
    s.commit()
    yield s
    s.close()


@pytest.fixture
def client():
    from app.main import app
    return TestClient(app)


def _h(username):
    return {"Authorization": "Bearer " + create_access_token({"sub": username, "tv": 0})}


def _agent_h(token=TOKEN_MINE):
    return {"Authorization": f"Bearer {token}"}


# Minted when used, not at import: a token from collection time expires in long runs.
ADMIN = BearerHeaders("admin")


def _enable(client, agent_id=AGENT_MINE):
    r = client.put(f"{API}/{agent_id}/remediation", json={"enabled": True}, headers=ADMIN)
    assert r.status_code == 200, r.text


def _queue(client, action="apply_security_updates", agent_id=AGENT_MINE, **kw):
    return client.post(f"{API}/{agent_id}/actions", json={"action": action, **kw}, headers=ADMIN)


def _poll(client, token=TOKEN_MINE, db=None):
    if db is not None:  # step past the per-agent poll interval
        db.query(VmAgent).update({"last_poll_at": None})
        db.commit()
    return client.get(f"{API}/actions/pending", headers=_agent_h(token))


def _result(client, action_id, token=TOKEN_MINE, **kw):
    body = {"action_id": action_id, "status": "succeeded", "exit_code": 0, "output": "done", **kw}
    return client.post(f"{API}/actions/result", json=body, headers=_agent_h(token))


def _audits(db, action):
    db.expire_all()
    return db.query(AuditLog).filter(AuditLog.action == action).all()


# ── allow-list ──────────────────────────────────────────────────────────────

ALLOWED = [
    "apply_security_updates", "apply_all_updates", "reboot_if_required",
    "restart_service:nginx", "restart_service:nginx.service", "restart_service:getty@tty1",
    "restart_service:php8.1-fpm", "restart_service:systemd-resolved", "restart_service:" + "a" * 100,
]
REFUSED = [
    "", "reboot", "APPLY_ALL_UPDATES", "apply_security_updates ", " apply_all_updates",
    "apply_all_updates\n", "apply_all_updates;id", "shell:id", "run:apt-get install x",
    "restart_service:", "restart_service", "restart_service:nginx; reboot", "restart_service:nginx && id",
    "restart_service:nginx\n", "restart_service:nginx\nid", "restart_service:$(id)", "restart_service:`id`",
    "restart_service:nginx|sh", "restart_service:nginx >/etc/passwd", "restart_service:-H evil",
    "restart_service:--now", "restart_service:../../etc/passwd", "restart_service:a/b",
    "restart_service:..", "restart_service:nginx..service", "restart_service:ngínx", "restart_service:nginx\x00",
    "restart_service:'nginx'", 'restart_service:"nginx"', "restart_service:nginx restart",
    "restart_service:sshd.socket", "restart_service:multi-user.target", "restart_service:apt-daily.timer",
    "restart_service:" + "a" * 101, "restart_service:restart_service:nginx",
]


@pytest.mark.parametrize("action", ALLOWED)
def test_server_allow_list_accepts(action):
    assert vm_agent.validate_action(action) == action


@pytest.mark.parametrize("action", REFUSED + [None, 1, ["apply_all_updates"]])
def test_server_allow_list_refuses(action):
    with pytest.raises(ValueError):
        vm_agent.validate_action(action)


@pytest.mark.parametrize("action", REFUSED)
def test_queue_refuses_anything_off_the_allow_list(client, db, action):
    _enable(client)
    r = _queue(client, action)
    assert r.status_code == 422, (action, r.text)
    assert db.query(VmAgentAction).count() == 0


def test_refused_queue_attempt_is_audited(client, db):
    _enable(client)
    assert _queue(client, "restart_service:nginx; reboot").status_code == 422
    [entry] = _audits(db, "vm_agent_action_refused")
    assert entry.user_id == 1 and entry.details["agent_action"] == "restart_service:nginx; reboot"


@pytest.mark.parametrize("extra", [{"args": ["-y"]}, {"command": "id"}, {"service": "nginx"}, {"params": {}}])
def test_queue_takes_no_parameters_beyond_the_action(client, db, extra):
    _enable(client)
    assert _queue(client, "apply_all_updates", **extra).status_code == 422
    assert db.query(VmAgentAction).count() == 0


def test_action_ttl_is_bounded(client):
    _enable(client)
    for ttl in (0, 25):
        assert _queue(client, ttl_hours=ttl).status_code == 422


# ── who may do what ─────────────────────────────────────────────────────────

def test_remediation_is_disabled_by_default(client, db):
    assert db.get(VmAgent, AGENT_MINE).remediation_enabled is False
    assert client.get(f"{API}/{AGENT_MINE}", headers=ADMIN).json()["remediation_enabled"] is False
    r = _queue(client)
    assert r.status_code == 409 and "not enabled" in r.json()["detail"]
    assert _poll(client).json() == {"remediation_enabled": False, "actions": []}


def test_operator_and_viewer_cannot_enable_or_queue(client, db):
    for user in ("oper", "viewer"):
        assert client.put(f"{API}/{AGENT_MINE}/remediation", json={"enabled": True},
                          headers=_h(user)).status_code == 403
    _enable(client)
    for user in ("oper", "viewer"):
        r = client.post(f"{API}/{AGENT_MINE}/actions", json={"action": "apply_all_updates"}, headers=_h(user))
        assert r.status_code == 403
    assert db.query(VmAgentAction).count() == 0
    _queue(client)
    action_id = db.query(VmAgentAction).one().id
    assert client.post(f"{API}/{AGENT_MINE}/actions/{action_id}/cancel", headers=_h("oper")).status_code == 403


def test_admin_queues_and_it_is_audited(client, db):
    _enable(client)
    [enabled] = _audits(db, "vm_agent_remediation_enabled")
    assert enabled.user_id == 1 and enabled.resource_id == AGENT_MINE
    r = _queue(client, "restart_service:nginx")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "queued" and body["action"] == "restart_service:nginx"
    assert body["created_by_username"] == "admin"
    expires = datetime.fromisoformat(body["expires_at"])
    assert timedelta(hours=23, minutes=59) < expires - utcnow() <= timedelta(hours=24)
    [entry] = _audits(db, "vm_agent_action_queued")
    assert entry.user_id == 1 and entry.details["agent_action"] == "restart_service:nginx"
    assert entry.details["action_id"] == body["id"]


ADMIN_ONLY = [
    ("get", "/"), ("get", "/1"), ("get", "/1/scans"), ("get", "/1/actions"),
    ("put", "/1/remediation"), ("post", "/1/actions"), ("post", "/1/actions/1/cancel"),
    ("delete", "/1"), ("post", "/1/install-command"),
    ("post", "/enrollments"), ("get", "/enrollments"), ("delete", "/enrollments/1"),
    ("get", "/settings/linux-agent"), ("put", "/settings/linux-agent"),
]


@pytest.mark.parametrize("method,path", ADMIN_ONLY)
@pytest.mark.parametrize("user", ["oper", "viewer"])
def test_every_agent_management_route_is_admin_only(client, method, path, user):
    # Agent 1 is on a host the operator and viewer may reach: refused by role, not scope.
    kw = {"json": {}} if method in ("post", "put") else {}
    r = getattr(client, method)(API + path, headers=_h(user), **kw)
    assert r.status_code == 403 and r.json()["detail"] == "Admin privileges required", (path, r.text)


def test_queue_is_capped_per_agent(client):
    _enable(client)
    for _ in range(vm_agent.MAX_QUEUED_ACTIONS_PER_AGENT):
        assert _queue(client).status_code == 201
    assert _queue(client).status_code == 409


def test_disabling_remediation_cancels_queued_actions(client, db):
    _enable(client)
    _queue(client)
    r = client.put(f"{API}/{AGENT_MINE}/remediation", json={"enabled": False}, headers=ADMIN)
    assert r.json()["cancelled_actions"] == 1
    db.expire_all()
    assert db.query(VmAgentAction).one().status == "cancelled"
    assert _poll(client).json()["actions"] == []
    assert _audits(db, "vm_agent_remediation_disabled")


def test_queue_refused_when_feature_disabled(client, db):
    _enable(client)
    db.query(SystemSettings).update({"value": "false"})
    db.commit()
    assert _queue(client).status_code == 403
    assert _poll(client).status_code == 403


# ── agent side: auth, single use, expiry ────────────────────────────────────

@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer nope"}, {"Authorization": TOKEN_MINE},
                                     {"Authorization": "Basic " + TOKEN_MINE}])
def test_agent_endpoints_require_agent_token(client, headers):
    assert client.get(f"{API}/actions/pending", headers=headers).status_code == 401
    r = client.post(f"{API}/actions/result", json={"action_id": 1, "status": "succeeded"}, headers=headers)
    assert r.status_code == 401


def test_user_jwt_and_enrollment_token_are_not_agent_credentials(client, db):
    assert client.get(f"{API}/actions/pending", headers=ADMIN).status_code == 401
    e = client.post(f"{API}/enrollments", json={"vm_id": VM_MINE}, headers=ADMIN).json()
    assert client.get(f"{API}/actions/pending", headers=_agent_h(e["token"])).status_code == 401


def test_disabled_agent_cannot_poll(client, db):
    db.query(VmAgent).filter(VmAgent.id == AGENT_MINE).update({"enabled": False})
    db.commit()
    assert _poll(client).status_code == 401


def test_action_is_delivered_once(client, db):
    _enable(client)
    action_id = _queue(client, "apply_all_updates").json()["id"]
    first = _poll(client).json()
    assert first["remediation_enabled"] is True
    assert [(a["id"], a["action"]) for a in first["actions"]] == [(action_id, "apply_all_updates")]
    assert _poll(client, db=db).json()["actions"] == []
    db.expire_all()
    row = db.query(VmAgentAction).one()
    assert row.status == "dispatched" and row.dispatched_at is not None
    assert _audits(db, "vm_agent_action_dispatched")[0].details["action_id"] == action_id


def test_actions_come_one_per_poll_in_order(client, db):
    _enable(client)
    ids = [_queue(client, a).json()["id"] for a in ("apply_security_updates", "reboot_if_required")]
    got = [_poll(client, db=db).json()["actions"][0]["id"] for _ in ids]
    assert got == ids


def test_other_agent_never_receives_the_action(client, db):
    _enable(client)
    _enable(client, AGENT_OTHER)
    _queue(client)
    assert _poll(client, token=TOKEN_OTHER).json()["actions"] == []
    assert _poll(client).json()["actions"]


def test_expired_action_is_not_delivered(client, db):
    _enable(client)
    _queue(client, ttl_hours=1)
    db.query(VmAgentAction).update({"expires_at": utcnow() - timedelta(seconds=1)})
    db.commit()
    assert _poll(client).json()["actions"] == []
    [listed] = client.get(f"{API}/{AGENT_MINE}/actions", headers=ADMIN).json()
    assert listed["status"] == "expired"


def test_poll_interval_is_enforced(client):
    assert _poll(client).status_code == 200
    r = _poll(client)
    assert r.status_code == 429 and r.headers["retry-after"] == str(vm_agent.MIN_POLL_INTERVAL_S)


def test_poll_does_not_count_as_report(client, db):
    _poll(client)
    r = client.post(f"{API}/report", json={"scans": []}, headers=_agent_h())
    assert r.status_code == 200


def test_tampered_row_is_never_handed_out(client, db):
    _enable(client)
    db.add(VmAgentAction(agent_id=AGENT_MINE, action="restart_service:x; rm -rf /", status="queued",
                         created_at=utcnow(), expires_at=utcnow() + timedelta(hours=1)))
    db.commit()
    assert _poll(client).json()["actions"] == []
    db.expire_all()
    assert db.query(VmAgentAction).one().status == "rejected"


# ── results ─────────────────────────────────────────────────────────────────

def test_result_is_recorded_shown_and_audited(client, db):
    _enable(client)
    action_id = _queue(client, "restart_service:nginx").json()["id"]
    _poll(client)
    r = _result(client, action_id, status="failed", exit_code=5, output="Job for nginx.service failed")
    assert r.status_code == 200, r.text
    [listed] = client.get(f"{API}/{AGENT_MINE}/actions", headers=ADMIN).json()
    assert listed["status"] == "failed" and listed["exit_code"] == 5
    assert listed["output"] == "Job for nginx.service failed" and listed["completed_at"]
    [entry] = _audits(db, "vm_agent_action_result")
    assert entry.details["status"] == "failed" and entry.details["exit_code"] == 5


def test_result_accepted_once(client):
    _enable(client)
    action_id = _queue(client).json()["id"]
    _poll(client)
    assert _result(client, action_id).status_code == 200
    assert _result(client, action_id, status="failed").status_code == 409


def test_result_needs_a_dispatched_action_of_this_agent(client, db):
    _enable(client)
    action_id = _queue(client).json()["id"]
    assert _result(client, action_id).status_code == 409          # still queued
    _poll(client)
    assert _result(client, action_id, token=TOKEN_OTHER).status_code == 404
    assert _result(client, 9999).status_code == 404


@pytest.mark.parametrize("body", [
    {"status": "pwned"}, {"status": "queued"}, {"output": "x" * (vm_agent.MAX_ACTION_OUTPUT + 1)},
    {"exit_code": 10 ** 6}, {"extra": "field"},
])
def test_result_fields_are_validated(client, body):
    _enable(client)
    action_id = _queue(client).json()["id"]
    _poll(client)
    assert _result(client, action_id, **body).status_code == 422


def test_result_body_size_is_capped(client):
    blob = b'{"action_id": 1, "status": "succeeded", "output": "' + b"x" * vm_agent.ACTION_RESULT_BODY_LIMIT + b'"}'
    r = client.post(f"{API}/actions/result", content=blob,
                    headers={**_agent_h(), "Content-Type": "application/json"})
    assert r.status_code == 413


def test_cancel_only_while_queued(client, db):
    _enable(client)
    a1 = _queue(client).json()["id"]
    r = client.post(f"{API}/{AGENT_MINE}/actions/{a1}/cancel", headers=ADMIN)
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert _poll(client).json()["actions"] == []
    a2 = _queue(client).json()["id"]
    _poll(client, db=db)
    assert client.post(f"{API}/{AGENT_MINE}/actions/{a2}/cancel", headers=ADMIN).status_code == 409
    assert client.post(f"{API}/{AGENT_OTHER}/actions/{a2}/cancel", headers=ADMIN).status_code == 404


def test_deleting_agent_removes_its_actions(client, db):
    _enable(client)
    _queue(client)
    assert client.delete(f"{API}/{AGENT_MINE}", headers=ADMIN).status_code == 200
    db.expire_all()
    assert db.query(VmAgentAction).count() == 0


# ── per-host scoping ────────────────────────────────────────────────────────

# The routes are admin-only (admins reach every host). The scoping helpers
# stay in place so access can be widened later without exposing other hosts;
# they are exercised directly here.

def _user(db, uid):
    return db.query(User).filter(User.id == uid).one()


def test_admin_sees_every_agent(client):
    assert {a["id"] for a in client.get(f"{API}/", headers=ADMIN).json()} == {AGENT_MINE, AGENT_OTHER, AGENT_LOOSE}
    for agent_id in (AGENT_MINE, AGENT_OTHER, AGENT_LOOSE):
        for path in ("", "/scans", "/actions"):
            assert client.get(f"{API}/{agent_id}{path}", headers=ADMIN).status_code == 200


def test_list_helper_is_scoped_for_non_admins(db):
    assert [a.id for a in vm_agent.list_agents(db=db, current_user=_user(db, 2))] == [AGENT_MINE]


@pytest.mark.parametrize("agent_id", [AGENT_OTHER, AGENT_LOOSE])
def test_agent_lookup_refuses_other_hosts_for_non_admins(db, agent_id):
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        vm_agent._agent_for_user(agent_id, _user(db, 2), db)
    assert exc.value.status_code == 403 and exc.value.detail == DENIED
    assert vm_agent._agent_for_user(AGENT_MINE, _user(db, 2), db).id == AGENT_MINE
    assert vm_agent._agent_for_user(agent_id, _user(db, 1), db).id == agent_id


def test_new_routes_have_expected_roles():
    from tests.test_role_requirements import _min_role, _routes
    routes = _routes()
    expected = {
        ("PUT", "/vm-agent/{agent_id}/remediation"): "admin",
        ("POST", "/vm-agent/{agent_id}/actions"): "admin",
        ("POST", "/vm-agent/{agent_id}/actions/{action_id}/cancel"): "admin",
        ("GET", "/vm-agent/{agent_id}/actions"): "admin",
        ("GET", "/vm-agent/{agent_id}/scans"): "admin",
        ("GET", "/vm-agent/{agent_id}"): "admin",
        ("GET", "/vm-agent/"): "admin",
        # agent-token routes: no user login at all
        ("GET", "/vm-agent/actions/pending"): "none",
        ("POST", "/vm-agent/actions/result"): "none",
    }
    for key, role in expected.items():
        assert _min_role(routes[key]) == role, key


# ── install script ──────────────────────────────────────────────────────────

def test_install_script_adds_poll_timer(client):
    script = client.get(f"{API}/install.sh").text
    assert "depl0y-agent-poll.timer" in script and "agent.py --poll" in script
    assert f"OnUnitInactiveSec={vm_agent.POLL_INTERVAL_MIN}min" in script
    assert f'"agent_version": "{vm_agent.AGENT_VERSION}"' in script
    assert "__AGENT_VERSION__" not in script and "__DEPL0Y_HOST__" not in script


def test_agent_keeps_default_tls_verification():
    src = vm_agent._agent_py("https://depl0y.example")
    for weak in ("CERT_NONE", "_create_unverified_context", "check_hostname", "verify=False", "ssl."):
        assert weak not in src
    assert "shell=True" not in src and "os.system" not in src and "Popen" not in src


# ── the embedded agent, run with a fake subprocess layer ────────────────────

class FakeHost:
    """Stands in for execute()/have()/path_exists() inside the agent."""

    def __init__(self, tools=(), outputs=None, files=()):
        self.tools, self.outputs, self.files, self.calls = set(tools), outputs or {}, set(files), []

    def execute(self, argv, timeout=120, env=None, merge_stderr=False):
        assert isinstance(argv, list) and all(isinstance(a, str) for a in argv)
        self.calls.append((argv, env))
        for prefix, result in self.outputs.items():
            if tuple(argv[:len(prefix)]) == prefix:
                return result
        return 0, ""


def _agent(host=None, monkeypatch=None):
    ns = {"__name__": "depl0y_agent_under_test"}
    exec(compile(vm_agent._agent_py("https://depl0y.example"), "agent.py", "exec"), ns)
    if host is not None:
        ns["execute"] = host.execute
        ns["have"] = lambda cmd: cmd in host.tools
        ns["path_exists"] = lambda p: p in host.files
    return ns


@pytest.mark.parametrize("tools,pm", [
    ({"apt-get", "dnf"}, "apt"), ({"dnf", "yum"}, "dnf"), ({"yum"}, "yum"), ({"zypper"}, "zypper"), (set(), None),
])
def test_agent_detects_package_manager(tools, pm):
    assert _agent(FakeHost(tools))["detect_pm"]() == pm


def test_agent_allow_list_matches_server():
    check = _agent()["check_action"]
    for action in ALLOWED:
        check(action)
    for action in REFUSED + [None, 1]:
        with pytest.raises(Exception) as exc:
            check(action)
        assert type(exc.value).__name__ == "Refused", action


APT_LIST = """Listing... Done
openssl/jammy-updates,jammy-security 3.0.2-0ubuntu1.15 amd64 [upgradable from: 3.0.2-0ubuntu1.14]
libssl3/jammy-security 3.0.2-0ubuntu1.15 amd64 [upgradable from: 3.0.2-0ubuntu1.14]
vim/jammy-updates 2:8.2.3995-1ubuntu2.16 amd64 [upgradable from: 2:8.2.3995-1ubuntu2.15]
"""


def test_scan_apt_counts_security_updates():
    host = FakeHost({"apt-get"}, {("apt", "list"): (0, APT_LIST)}, files={"/var/run/reboot-required"})
    scan = _agent(host)["scan_os_updates"]()
    data = json.loads(scan["result_json"])
    assert data["package_manager"] == "apt" and data["count"] == 3
    assert data["security_count"] == 2 and set(data["security_packages"]) == {"openssl", "libssl3"}
    assert data["reboot_required"] is True and len(data["packages"]) == 3
    assert scan["severity"] == "critical" and scan["status"] == "completed"
    assert "2 security packages" in scan["summary"] and "reboot required" in scan["summary"]


DNF_CHECK = """
kernel.x86_64                     5.14.0-427.el9          baseos
openssl.x86_64                    1:3.0.7-27.el9          baseos
tzdata.noarch                     2024a-1.el9             appstream
"""
DNF_SEC = """RHSA-2024:1234 Important/Sec. kernel-5.14.0-427.el9.x86_64
RHSA-2024:1240 Moderate/Sec.  openssl-1:3.0.7-27.el9.x86_64
"""


@pytest.mark.parametrize("pm,sec_cmd", [("dnf", ("dnf", "-q", "updateinfo", "list", "--security")),
                                        ("yum", ("yum", "-q", "updateinfo", "list", "security"))])
def test_scan_rpm_counts_security_updates(pm, sec_cmd):
    host = FakeHost({pm, "needs-restarting"}, {(pm, "-q", "check-update"): (100, DNF_CHECK),
                                               sec_cmd: (0, DNF_SEC), ("needs-restarting",): (1, "")})
    data = json.loads(_agent(host)["scan_os_updates"]()["result_json"])
    assert data["package_manager"] == pm and data["count"] == 3 and data["security_count"] == 2
    assert data["reboot_required"] is True


ZYPPER_LU = """S | Repository | Name    | Current Version | Available Version | Arch
--+------------+---------+-----------------+-------------------+-------
v | Update     | openssl | 3.1.4-1         | 3.1.4-2           | x86_64
v | Update     | curl    | 8.6.0-1         | 8.6.0-2           | x86_64
"""
ZYPPER_LP = """Repository | Name                 | Category | Severity  | Interactive | Status | Summary
-----------+----------------------+----------+-----------+-------------+--------+--------
Update     | openSUSE-2024-123    | security | important | ---         | needed | openssl fix
Update     | openSUSE-2024-100    | security | moderate  | ---         | applied| old fix
"""


def test_scan_zypper_counts_security_patches():
    host = FakeHost({"zypper"}, {("zypper", "--non-interactive", "--quiet", "list-updates"): (0, ZYPPER_LU),
                                 ("zypper", "--non-interactive", "--quiet", "list-patches"): (0, ZYPPER_LP),
                                 ("zypper", "needs-rebooting"): (0, "")})
    data = json.loads(_agent(host)["scan_os_updates"]()["result_json"])
    assert data["package_manager"] == "zypper" and data["count"] == 2
    assert data["security_count"] == 1 and data["security_unit"] == "patches"
    assert data["reboot_required"] is False


def test_scan_without_package_manager_or_with_failing_check():
    scan = _agent(FakeHost())["scan_os_updates"]()
    assert scan["status"] == "completed" and "No supported package manager" in scan["summary"]
    failing = FakeHost({"dnf"}, {("dnf", "-q", "check-update"): (1, "Error: no network")})
    scan = _agent(failing)["scan_os_updates"]()
    assert scan["status"] == "failed" and "dnf" in scan["summary"]


def test_scan_report_stays_compatible_with_report_schema():
    host = FakeHost({"apt-get"}, {("apt", "list"): (0, APT_LIST)})
    agent = _agent(host)
    for scan in (agent["scan_os_updates"](), agent["scan_security"](), agent["scan_dependencies"]()):
        vm_agent.ScanResultItem(**scan)
    assert "count" in json.loads(agent["scan_os_updates"]()["result_json"])  # field older UIs read


def test_security_scan_findings():
    host = FakeHost({"apt-get"}, {("sshd", "-T"): (0, "permitrootlogin yes\npasswordauthentication yes\n"),
                                  ("systemctl", "--failed"): (0, "nginx.service loaded failed failed nginx\n")})
    scan = _agent(host)["scan_security"]()
    checks = {f["check"] for f in json.loads(scan["result_json"])["findings"]}
    assert checks == {"ssh_root_login", "ssh_password_auth", "firewall", "failed_units"}
    assert scan["severity"] == "warning"


def _run(action, host, monkeypatch=None):
    return _agent(host)["run_action"](action)


@pytest.mark.parametrize("tools,action,expected", [
    ({"dnf"}, "apply_security_updates", [["dnf", "-y", "upgrade", "--security"]]),
    ({"dnf"}, "apply_all_updates", [["dnf", "-y", "upgrade"]]),
    ({"yum"}, "apply_security_updates", [["yum", "-y", "update", "--security"]]),
    ({"yum"}, "apply_all_updates", [["yum", "-y", "update"]]),
    ({"zypper"}, "apply_security_updates", [["zypper", "--non-interactive", "patch", "--category", "security"]]),
    ({"zypper"}, "apply_all_updates", [["zypper", "--non-interactive", "update"]]),
    ({"apt-get"}, "apply_all_updates", [["apt-get", "update"], ["apt-get", "-y", "-o", "Dpkg::Options::=--force-confdef",
                                        "-o", "Dpkg::Options::=--force-confold", "upgrade"]]),
    (set(), "restart_service:nginx", [["systemctl", "restart", "nginx.service"]]),
    (set(), "restart_service:getty@tty1.service", [["systemctl", "restart", "getty@tty1.service"]]),
])
def test_action_maps_to_fixed_commands(tools, action, expected):
    host = FakeHost(tools)
    status, code, _ = _run(action, host)
    assert status == "succeeded" and code == 0
    assert [argv for argv, _ in host.calls] == expected


def test_apt_security_updates_install_only_security_packages():
    host = FakeHost({"apt-get"}, {("apt", "list"): (0, APT_LIST)})
    status, _, output = _run("apply_security_updates", host)
    assert status == "succeeded"
    argvs = [argv for argv, _ in host.calls]
    assert argvs[0] == ["apt-get", "update"] and argvs[1][:2] == ["apt", "list"]
    assert argvs[2][-4:] == ["install", "--only-upgrade", "libssl3", "openssl"]
    assert host.calls[2][1]["DEBIAN_FRONTEND"] == "noninteractive"
    assert "$ apt-get update" in output


def test_zypper_reboot_needed_exit_code_counts_as_success():
    host = FakeHost({"zypper"}, {("zypper", "--non-interactive", "patch"): (102, "reboot needed")})
    assert _run("apply_security_updates", host)[:2] == ("succeeded", 102)


def test_failed_step_stops_the_action():
    host = FakeHost({"apt-get"}, {("apt-get", "update"): (100, "E: Could not get lock")})
    status, code, output = _run("apply_all_updates", host)
    assert (status, code) == ("failed", 100) and "Could not get lock" in output
    assert len(host.calls) == 1


@pytest.mark.parametrize("action", ["restart_service:nginx; reboot", "restart_service:-H x", "rm -rf /",
                                    "restart_service:sshd.socket", None, 7])
def test_agent_refuses_off_list_actions_without_running_anything(action):
    host = FakeHost({"apt-get"})
    status, code, output = _run(action, host)
    assert status == "rejected" and code is None and "allow-list" in output
    assert host.calls == []


def test_reboot_only_when_required():
    host = FakeHost({"apt-get"})
    assert _run("reboot_if_required", host) == ("succeeded", 0, "no reboot required")
    assert host.calls == []
    host = FakeHost({"apt-get"}, files={"/var/run/reboot-required"})
    status, _, _ = _run("reboot_if_required", host)
    assert status == "succeeded" and host.calls[0][0][:3] == ["shutdown", "-r", "+1"]
    host = FakeHost({"yum"})  # no needs-restarting: cannot tell, so do nothing
    assert _run("reboot_if_required", host)[0] == "failed" and host.calls == []


def test_local_opt_out_refuses_everything(monkeypatch):
    monkeypatch.setenv("DEPL0Y_REMEDIATION", "off")
    host = FakeHost({"apt-get"})
    assert _run("apply_all_updates", host)[0] == "rejected" and host.calls == []


def test_execute_runs_argv_without_shell():
    agent = _agent()
    seen = {}

    def fake_run(argv, **kw):
        seen.update(argv=argv, **kw)
        return types.SimpleNamespace(returncode=3, stdout=b"caf\xe9 out")
    agent["subprocess"] = types.SimpleNamespace(run=fake_run, PIPE=subprocess.PIPE, STDOUT=subprocess.STDOUT,
                                                TimeoutExpired=subprocess.TimeoutExpired)
    rc, out = agent["execute"](["systemctl", "restart", "x.service"], merge_stderr=True)
    assert rc == 3 and out == "caf� out"
    assert seen["argv"] == ["systemctl", "restart", "x.service"] and "shell" not in seen
    assert seen["stderr"] == subprocess.STDOUT


def test_poll_runs_action_and_reports_truncated_result():
    host = FakeHost(set(), {("systemctl", "restart"): (0, "x" * 50000)})
    agent = _agent(host)
    sent = []

    def fake_api(method, path, body=None, timeout=30):
        sent.append((method, path, body))
        if path == "/actions/pending":
            return {"remediation_enabled": True, "actions": [{"id": 7, "action": "restart_service:nginx"}]}
        return {"recorded": 7}
    agent["api_request"] = fake_api
    agent["poll"]()
    assert [(m, p) for m, p, _ in sent] == [("GET", "/actions/pending"), ("POST", "/actions/result")]
    body = sent[1][2]
    assert body["action_id"] == 7 and body["status"] == "succeeded" and body["exit_code"] == 0
    assert len(body["output"]) == vm_agent.AGENT_MAX_ACTION_OUTPUT <= vm_agent.MAX_ACTION_OUTPUT
    vm_agent.ActionResultRequest(**body)  # what the agent sends passes the server's schema


def test_poll_with_nothing_queued_runs_nothing():
    host = FakeHost({"apt-get"})
    agent = _agent(host)
    agent["api_request"] = lambda *a, **k: {"remediation_enabled": False, "actions": []}
    agent["poll"]()
    assert host.calls == []


def test_registered_via_enrollment_then_remediated_end_to_end(client, db):
    e = client.post(f"{API}/enrollments", json={"vm_id": VM_MINE}, headers=ADMIN).json()
    token = client.post(f"{API}/register", json={"hostname": "new", "agent_version": vm_agent.AGENT_VERSION},
                        headers=_agent_h(e["token"])).json()["token"]
    agent_id = db.query(VmAgent).filter(VmAgent.token_hash == vm_agent._hash_token(token)).one().id
    assert db.query(VmAgentEnrollment).one().agent_id == agent_id
    _enable(client, agent_id)
    action_id = _queue(client, "reboot_if_required", agent_id=agent_id).json()["id"]
    item = _poll(client, token=token).json()["actions"][0]
    status, code, output = _agent(FakeHost({"apt-get"}))["run_action"](item["action"])
    assert _result(client, action_id, token=token, status=status, exit_code=code, output=output).status_code == 200
    [listed] = client.get(f"{API}/{agent_id}/actions", headers=ADMIN).json()
    assert listed["status"] == "succeeded" and listed["output"] == "no reboot required"

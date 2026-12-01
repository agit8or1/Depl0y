"""services/host_upgrade.py: installing updates on PVE nodes / PBS servers over SSH.

Proxmox VE and PBS have no API that installs updates, so depl0y runs apt-get
over SSH in a background job. These tests fake run_on_node and the Paramiko
client, so nothing reaches a real server. Covered: the exact command, package
validation and quoting, the job lifecycle (running -> ok / failed with output
tail), task-status/log routes answering for job ids, 409 while a run is
active, PBS refusals (no credentials, non-root), admin-only, and the node
detail route (pve-node .../apt/upgrade) sharing the same service.
"""
import threading

import pytest
from fastapi.testclient import TestClient

from app.core.database import SessionLocal, engine
from app.core.security import create_access_token, encrypt_data
from app.models.database import AuditLog, Base, PBSServer, ProxmoxHost, User, UserRole
from app.services import host_upgrade as hu
from tests.test_ha_failover import FakePVE

OK_OUT = "Reading package lists...\n0 upgraded, 0 newly installed\ndepl0y-apt-exit:0\n"
CLUSTER = [{"type": "node", "name": "pve1", "ip": "10.0.0.1", "online": 1, "local": 1},
           {"type": "node", "name": "pve2", "ip": "10.0.0.2", "online": 1}]
DIST_UPGRADE = ("export DEBIAN_FRONTEND=noninteractive APT_LISTCHANGES_FRONTEND=none; "
                "{ apt-get update && apt-get -y -o Dpkg::Options::=--force-confdef "
                "-o Dpkg::Options::=--force-confold -o DPkg::Lock::Timeout=120 dist-upgrade; } 2>&1; "
                "echo \"depl0y-apt-exit:$?\"")


@pytest.fixture(autouse=True)
def fresh_jobs(monkeypatch):
    from app.services.task_tracker import task_tracker
    monkeypatch.setattr(hu, "_jobs", {})
    monkeypatch.setattr(hu, "_active", {})
    monkeypatch.setattr(hu, "_done", {})
    tracked = {"registered": [], "finished": []}
    monkeypatch.setattr(task_tracker, "register", lambda upid, host_id, node, description, **kw:
                        tracked["registered"].append((upid, host_id, node, description, kw)))
    monkeypatch.setattr(task_tracker, "update_status", lambda upid, status, exit_status=None:
                        tracked["finished"].append((upid, status, exit_status)))
    return tracked


def _runner(output="", exc=None, gate=None, seen=None):
    def run(command, emit):
        if seen is not None:
            seen.append(command)
        if gate is not None:
            gate.wait(5)
        if exc:
            raise exc
        emit(output)
    return run


def _start(runner, key="pve:1:pve1", packages=None):
    return hu._start(key, {"kind": "pve", "host_id": 1, "node": "pve1"}, packages, runner,
                     {"host_id": 1, "node": "pve1", "description": "d", "user_id": 7})


# ── command & validation ─────────────────────────────────────────────────────

def test_dist_upgrade_command_is_exact():
    assert hu.build_command() == DIST_UPGRADE
    assert "reboot" not in hu.build_command()


def test_selected_packages_command_is_exact():
    assert hu.build_command(["pve-manager", "libc6:amd64", "g++"]) == (
        "export DEBIAN_FRONTEND=noninteractive APT_LISTCHANGES_FRONTEND=none; "
        "{ apt-get update && apt-get -y -o Dpkg::Options::=--force-confdef "
        "-o Dpkg::Options::=--force-confold -o DPkg::Lock::Timeout=120 "
        "install --only-upgrade pve-manager libc6:amd64 g++; } 2>&1; echo \"depl0y-apt-exit:$?\"")


@pytest.mark.parametrize("raw,expected", [
    (None, None), ([], None), ("pve-manager", None), ({"a": 1}, None),
    (["pve-manager", " proxmox-ve ", "pve-manager"], ["pve-manager", "proxmox-ve"]),
    (["libstdc++6", "python3.11", "zfsutils-linux"], ["libstdc++6", "python3.11", "zfsutils-linux"]),
])
def test_normalize_packages(raw, expected):
    assert hu.normalize_packages(raw) == expected


@pytest.mark.parametrize("bad", ["x", "-y", "--purge", "vim;reboot", "vim reboot", "$(id)", "`id`",
                                 "Vim", "vim\nreboot", "a/b", "vim'", "", None, 3, "a" * 200])
def test_invalid_package_names_are_refused(bad):
    with pytest.raises(hu.UpgradeError) as e:
        hu.normalize_packages(["vim", bad])
    assert e.value.status_code == 400
    with pytest.raises(hu.UpgradeError):
        hu.build_command(["vim", bad] if isinstance(bad, str) else ["vim", "-y"])


def test_build_command_rejects_trailing_newline_even_unnormalized():
    with pytest.raises(hu.UpgradeError):
        hu.build_command(["vim\n"])
    assert hu.normalize_packages(["vim\n"]) == ["vim"]       # normalize strips whitespace first


def test_too_many_packages_refused():
    with pytest.raises(hu.UpgradeError):
        hu.normalize_packages([f"pkg{i}" for i in range(hu.MAX_PACKAGES + 1)])


# ── job lifecycle ────────────────────────────────────────────────────────────

def test_job_running_then_ok(fresh_jobs):
    gate, seen = threading.Event(), []
    job = _start(_runner(OK_OUT, gate=gate, seen=seen))
    assert job["id"].startswith(hu.JOB_PREFIX) and job["status"] == "running"
    st = hu.job_task_status(hu.get_job(job["id"]))
    assert st["status"] == "running" and "exitstatus" not in st
    assert fresh_jobs["registered"] == [(job["id"], 1, "pve1", "d", {"user_id": 7, "task_type": "aptupgrade"})]
    gate.set()
    assert hu.wait(job["id"], 5)
    done = hu.get_job(job["id"])
    assert done["status"] == "ok" and done["exit_code"] == 0 and done["finished"] >= done["started"]
    assert seen == [DIST_UPGRADE]
    st = hu.job_task_status(done)
    assert st["status"] == "stopped" and st["exitstatus"] == "OK" and st["log"][-1] == "depl0y-apt-exit:0"
    assert fresh_jobs["finished"] == [(job["id"], "stopped", "OK")]
    assert hu.job_task_log(done, start=1, limit=1) == [{"n": 2, "t": "0 upgraded, 0 newly installed"}]


def test_job_failed_with_exit_code_keeps_output_tail():
    lines = "".join(f"line {i}\n" for i in range(hu.MAX_LOG_LINES + 50))
    job = _start(_runner(lines + "E: broken\ndepl0y-apt-exit:100\n"))
    hu.wait(job["id"], 5)
    done = hu.get_job(job["id"])
    assert done["status"] == "failed" and done["exit_code"] == 100
    assert done["error"] == "apt-get exited with code 100"
    assert len(done["output"]) == hu.MAX_LOG_LINES and done["output"][-2:] == ["E: broken", "depl0y-apt-exit:100"]
    assert hu.job_task_status(done)["exitstatus"] == "apt-get exited with code 100"


def test_job_failed_on_ssh_error():
    job = _start(_runner(exc=RuntimeError("ssh: connect to host 10.0.0.1 port 22: No route to host")))
    hu.wait(job["id"], 5)
    done = hu.get_job(job["id"])
    assert done["status"] == "failed" and done["exit_code"] is None
    assert "No route to host" in done["error"] and "No route to host" in done["output"][-1]


def test_job_without_exit_marker_is_failed():
    job = _start(_runner("Unpacking pve-manager ...\n"))
    hu.wait(job["id"], 5)
    assert hu.get_job(job["id"])["status"] == "failed"
    assert "without reporting an exit status" in hu.get_job(job["id"])["error"]


def test_second_job_on_same_target_is_409_until_first_finishes():
    gate = threading.Event()
    first = _start(_runner(OK_OUT, gate=gate))
    with pytest.raises(hu.UpgradeError) as e:
        _start(_runner(OK_OUT))
    assert e.value.status_code == 409
    with pytest.raises(hu.UpgradeError):
        hu.check_not_running("pve:1:pve1")
    hu.check_not_running("pve:1:pve2")          # other targets are free
    gate.set()
    hu.wait(first["id"], 5)
    hu.check_not_running("pve:1:pve1")
    hu.wait(_start(_runner(OK_OUT))["id"], 5)


def test_find_job_is_scoped_to_its_target():
    job = _start(_runner(OK_OUT))
    hu.wait(job["id"], 5)
    assert hu.find_job(job["id"], host_id=1, node="pve1")["id"] == job["id"]
    assert hu.find_job(job["id"], host_id=2, node="pve1") is None
    assert hu.find_job(job["id"], host_id=1, node="pve2") is None
    assert hu.find_job(job["id"], server_id=1) is None
    assert hu.find_job("depl0y-apt:missing", host_id=1) is None


# ── PVE start ────────────────────────────────────────────────────────────────

class _Host:
    id = 1
    name = "h1"


def test_start_pve_upgrade_sends_command_to_node_ip(monkeypatch):
    calls = []
    monkeypatch.setattr(hu, "ssh_address", lambda host: "10.0.0.1")
    monkeypatch.setattr(hu, "run_on_node", lambda ip, command, stdin=None, timeout=120, jump=None, once=False:
                        calls.append((ip, command, stdin, timeout, jump)) or OK_OUT)
    pve = FakePVE(replies={("GET", "cluster/status"): CLUSTER})
    job = hu.start_pve_upgrade(pve, _Host(), "pve2", ["pve-manager"])
    hu.wait(job["id"], 5)
    assert calls == [("10.0.0.2", hu.build_command(["pve-manager"]), None, hu.UPGRADE_TIMEOUT, "10.0.0.1")]
    assert hu.get_job(job["id"])["status"] == "ok"
    assert [c for c in pve._calls if c[0] != "GET"] == []


def test_start_pve_upgrade_standalone_node_without_ip_uses_api_address(monkeypatch):
    calls = []
    monkeypatch.setattr(hu, "ssh_address", lambda host: "192.0.2.5")
    monkeypatch.setattr(hu, "run_on_node", lambda ip, command, **kw: calls.append(ip) or OK_OUT)
    pve = FakePVE(replies={("GET", "cluster/status"): [{"type": "node", "name": "solo", "online": 1}]})
    hu.wait(hu.start_pve_upgrade(pve, _Host(), "solo")["id"], 5)
    assert calls == ["192.0.2.5"]


# ── HTTP: PBS, node detail route, pbs-mgmt route ─────────────────────────────

@pytest.fixture
def db_setup(monkeypatch):
    from app.api import pbs_mgmt, updates_mgmt
    from app.core.config import settings
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    monkeypatch.setattr(updates_mgmt, "_rate_limit_state", {})
    monkeypatch.setattr(pbs_mgmt, "_rate_limit_state", {})
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    for uid, name, role in ((1, "admin", UserRole.ADMIN), (2, "oper", UserRole.OPERATOR)):
        s.add(User(id=uid, username=name, email=f"{name}@example.com", hashed_password="x", role=role))
    s.add(ProxmoxHost(id=1, name="h1", hostname="h1.invalid", username="root@pam", is_active=True))
    s.add(PBSServer(id=1, name="pbs1", hostname="pbs1.invalid", username="root@pam",
                    password=encrypt_data("s3cret")))
    s.add(PBSServer(id=2, name="pbs2", hostname="pbs2.invalid", username="root@pam",
                    api_token_id="root@pam!t", api_token_secret=encrypt_data("tok")))
    s.add(PBSServer(id=3, name="pbs3", hostname="pbs3.invalid", username="backup@pbs",
                    password=encrypt_data("pw")))
    s.commit()
    s.close()


@pytest.fixture
def client(db_setup):
    from app.main import app
    return TestClient(app)


def _h(username="admin"):
    return {"Authorization": "Bearer " + create_access_token({"sub": username, "tv": 0})}


class FakeSSH:
    """Paramiko-like client: exec_command returns a stdout whose lines are `output`."""

    def __init__(self, output, rc=0):
        self.output, self.rc, self.commands, self.closed = output, rc, [], False

    def exec_command(self, command, timeout=None):
        import io
        self.commands.append((command, timeout))
        out = io.StringIO(self.output)
        out.channel = type("Chan", (), {"recv_exit_status": lambda _s: self.rc})()
        return None, out, None

    def close(self):
        self.closed = True


@pytest.fixture
def fake_ssh(monkeypatch):
    from app.services import ssh_hw
    made = []

    def get_ssh_client(hostname, username, password, port=22):
        c = FakeSSH(OK_OUT)
        made.append((hostname, username, password, port, c))
        return c
    monkeypatch.setattr(ssh_hw, "get_ssh_client", get_ssh_client)
    return made


def test_pbs_apply_runs_over_ssh_as_root(client, fake_ssh, fresh_jobs):
    r = client.post("/api/v1/updates-mgmt/pbs/1/apply", headers=_h(), json={"packages": ["proxmox-backup-server"]})
    assert r.status_code == 200, r.text
    upid = r.json()["upid"]
    assert upid.startswith("depl0y-apt:") and r.json()["packages"] == ["proxmox-backup-server"]
    hu.wait(upid, 5)
    (host, user, pw, port, c), = fake_ssh
    assert (host, user, pw, port) == ("pbs1.invalid", "root", "s3cret", 22)
    assert c.commands == [(hu.build_command(["proxmox-backup-server"]), hu.UPGRADE_TIMEOUT)] and c.closed
    st = client.get(f"/api/v1/updates-mgmt/pbs/1/task/{upid}", headers=_h("oper")).json()
    assert st["status"] == "stopped" and st["exitstatus"] == "OK"
    assert client.get(f"/api/v1/updates-mgmt/pbs/3/task/{upid}", headers=_h()).status_code == 404
    assert fresh_jobs["registered"][0][1:4] == (-1, "pbs:pbs1", "PBS APT upgrade 1 package(s) on pbs1")
    s = SessionLocal()
    try:
        a = s.query(AuditLog).filter(AuditLog.action == "apt_upgrade").one()
        assert (a.resource_type, a.resource_id, a.details["upid"]) == ("pbs", 1, upid)
    finally:
        s.close()


def test_pbs_apply_without_ssh_credentials_is_400(client, fake_ssh):
    r = client.post("/api/v1/updates-mgmt/pbs/2/apply", headers=_h())
    assert r.status_code == 400
    assert "no API to install updates" in r.json()["detail"] and "dist-upgrade" in r.json()["detail"]
    assert fake_ssh == []


def test_pbs_apply_with_non_root_user_is_400(client, fake_ssh):
    r = client.post("/api/v1/updates-mgmt/pbs/3/apply", headers=_h())
    assert r.status_code == 400 and "needs root" in r.json()["detail"] and "backup@pbs" in r.json()["detail"]
    assert fake_ssh == []


def test_pbs_apply_admin_only_and_409(client, fake_ssh, monkeypatch):
    assert client.post("/api/v1/updates-mgmt/pbs/1/apply", headers=_h("oper")).status_code == 403
    gate = threading.Event()
    from app.services import ssh_hw

    class SlowSSH(FakeSSH):
        def exec_command(self, command, timeout=None):
            gate.wait(5)
            return super().exec_command(command, timeout)
    monkeypatch.setattr(ssh_hw, "get_ssh_client", lambda *a, **k: SlowSSH(OK_OUT))
    first = client.post("/api/v1/updates-mgmt/pbs/1/apply", headers=_h())
    assert first.status_code == 200
    r = client.post("/api/v1/pbs-mgmt/1/updates/apply", headers=_h())   # duplicate route, same guard
    assert r.status_code == 409
    gate.set()
    hu.wait(first.json()["upid"], 5)


def test_pbs_mgmt_apply_route_uses_ssh_job(client, fake_ssh):
    r = client.post("/api/v1/pbs-mgmt/1/updates/apply", headers=_h())
    assert r.status_code == 200, r.text
    upid = r.json()["upid"]
    hu.wait(upid, 5)
    assert fake_ssh[0][4].commands[0][0] == DIST_UPGRADE
    st = client.get(f"/api/v1/pbs-mgmt/1/updates/task/{upid}", headers=_h()).json()
    assert st["exitstatus"] == "OK"
    assert client.post("/api/v1/pbs-mgmt/2/updates/apply", headers=_h()).status_code == 400


def test_pbs_service_has_no_dead_apt_upgrade():
    from app.services.pbs import PBSService
    assert not hasattr(PBSService, "apt_upgrade")


@pytest.fixture
def node_pve(monkeypatch):
    from app.api import node
    pve = FakePVE(replies={("GET", "cluster/status"): CLUSTER})
    monkeypatch.setattr(node, "_pve", lambda host: pve)
    monkeypatch.setattr(hu, "ssh_address", lambda host: "10.0.0.1")
    pve.ssh = []
    monkeypatch.setattr(hu, "run_on_node", lambda ip, command, **kw: pve.ssh.append((ip, command)) or OK_OUT)
    return pve


def test_node_detail_upgrade_route_uses_ssh_job_and_task_routes(client, node_pve):
    base = "/api/v1/pve-node/1/nodes/pve1"
    assert client.post(f"{base}/apt/upgrade", headers=_h("oper"), json={}).status_code == 403
    r = client.post(f"{base}/apt/upgrade", headers=_h(), json={"packages": ["pve-manager"]})
    assert r.status_code == 200, r.text
    upid = r.json()["upid"]
    hu.wait(upid, 5)
    assert node_pve.ssh == [("10.0.0.1", hu.build_command(["pve-manager"]))]
    assert [c for c in node_pve._calls if c[0] != "GET"] == []
    st = client.get(f"{base}/tasks/{upid}/status", headers=_h()).json()
    assert st["status"] == "stopped" and st["exitstatus"] == "OK"
    log = client.get(f"{base}/tasks/{upid}/log", headers=_h()).json()
    assert log["lines"][-1] == "depl0y-apt-exit:0"
    assert client.get(f"/api/v1/pve-node/1/nodes/pve2/tasks/{upid}/status", headers=_h()).status_code == 404
    bad = client.post(f"{base}/apt/upgrade", headers=_h(), json={"packages": ["x;reboot"]})
    assert bad.status_code == 400


def test_running_tasks_bar_answers_for_upgrade_jobs(client, node_pve):
    base = "/api/v1/pve-node/1/nodes/pve1"
    upid = client.post(f"{base}/apt/upgrade", headers=_h(), json={}).json()["upid"]
    hu.wait(upid, 5)
    st = client.get(f"/api/v1/tasks/1/pve1/{upid}/status", headers=_h())
    assert st.status_code == 200 and st.json()["exitstatus"] == "OK"
    log = client.get(f"/api/v1/tasks/1/pve1/{upid}/log", headers=_h()).json()
    assert log["lines"][-1] == "depl0y-apt-exit:0"
    # a package upgrade cannot be cancelled halfway; the task bar's Stop gets a clear refusal
    assert client.delete(f"/api/v1/tasks/1/pve1/{upid}", headers=_h()).status_code == 409
    # another node or host does not see it, and Proxmox is never asked about the job id
    assert client.get(f"/api/v1/tasks/1/pve2/{upid}/status", headers=_h()).status_code == 404
    assert not [c for c in node_pve._calls if upid in str(c)]


def test_task_tracker_poller_skips_upgrade_jobs(monkeypatch):
    from app.services.task_tracker import TaskTracker
    import app.services.proxmox as px
    monkeypatch.setattr(px, "ProxmoxService", lambda host: (_ for _ in ()).throw(AssertionError("asked Proxmox")))
    TaskTracker()._poll_one({"upid": "depl0y-apt:abc", "host_id": 1, "node": "pve1"})


def test_upgrade_is_never_retried_through_the_jump_host(monkeypatch):
    # ssh exits 255 both when it cannot connect and when an open connection drops; a dropped
    # upgrade must not start apt a second time through the jump host.
    from app.services import hazfs
    import app.services.ssh_trust as st
    import subprocess
    monkeypatch.setattr(st, "openssh_options", lambda *a, **k: [])
    monkeypatch.setattr(st, "proxy_command_options", lambda jump: ["-o", f"ProxyCommand=via {jump}"])
    runs = []

    def fake_run(argv, **kw):
        runs.append(argv)
        return subprocess.CompletedProcess(argv, 255, "", "Connection closed by remote host")
    monkeypatch.setattr(hazfs.subprocess, "run", fake_run)

    monkeypatch.setattr(hazfs, "_ssh_port_open", lambda ip, timeout=5.0: True)
    with pytest.raises(RuntimeError):
        hazfs.run_on_node("10.0.0.2", "apt-get -y dist-upgrade", jump="10.0.0.1", once=True)
    assert len(runs) == 1 and not any("ProxyCommand" in a for a in runs[0])

    runs.clear()
    monkeypatch.setattr(hazfs, "_ssh_port_open", lambda ip, timeout=5.0: False)
    with pytest.raises(RuntimeError):
        hazfs.run_on_node("10.0.0.2", "apt-get -y dist-upgrade", jump="10.0.0.1", once=True)
    assert len(runs) == 1 and any("ProxyCommand=via 10.0.0.1" in a for a in runs[0])

    runs.clear()   # read-only callers keep the fallback
    with pytest.raises(RuntimeError):
        hazfs.run_on_node("10.0.0.2", "true", jump="10.0.0.1")
    assert len(runs) == 2

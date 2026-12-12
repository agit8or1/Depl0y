"""Backups: ad-hoc vzdump, backup job CRUD, run-now and task history, against a
simulated Proxmox API."""
import re

import pytest

from tests.pve_route_harness import ADMIN, DENIED, MINE, OPER, OTHER, VIEWER, PVEError, env  # noqa: F401

API = f"/api/v1/pve-node/{MINE}"

JOB = {"id": "backup-nightly", "schedule": "02:00", "vmid": "101,102", "storage": "pbs", "mode": "snapshot",
       "compress": "zstd", "keep-last": 7, "mailto": "", "enabled": 1, "type": "vzdump", "notes-template": None}


def test_vzdump_posts_and_registers_task(env):
    env.pve.reply("POST", "nodes/pve1/vzdump", "UPID:pve1:vzdump")
    body = {"vmid": "101", "storage": "pbs", "mode": "snapshot", "compress": "zstd"}
    r = env.client.post(f"{API}/nodes/pve1/vzdump", headers=OPER, json=body)
    assert r.status_code == 200 and r.json() == {"upid": "UPID:pve1:vzdump"}
    assert env.pve.writes == [("POST", "nodes/pve1/vzdump", body)]
    [(args, kw)] = env.tracked
    assert args == ("UPID:pve1:vzdump", MINE, "pve1", "Backup VM 101")
    assert kw == {"user_id": 2, "vmid": 101, "task_type": "vzdump"}


def test_vzdump_all_guests_label(env):
    env.pve.reply("POST", "nodes/pve1/vzdump", "UPID:all")
    env.client.post(f"{API}/nodes/pve1/vzdump", headers=OPER, json={"all": 1, "storage": "pbs"})
    [(args, kw)] = env.tracked
    assert args[3] == "Backup" and kw["vmid"] is None


def test_vzdump_needs_operator_and_reports_errors(env):
    assert env.client.post(f"{API}/nodes/pve1/vzdump", headers=VIEWER, json={"vmid": "101"}).status_code == 403
    assert env.pve.calls == []
    env.pve.reply("POST", "nodes/pve1/vzdump", PVEError("storage 'pbs' is not online"))
    r = env.client.post(f"{API}/nodes/pve1/vzdump", headers=OPER, json={"vmid": "101"})
    assert r.status_code == 500 and "storage 'pbs' is not online" in r.json()["detail"] and re.search(r"\(ref [0-9a-f]{8}\)$", r.json()["detail"])
    assert env.tracked == []


def test_job_crud_exact_calls(env):
    env.pve.reply("GET", "cluster/backup", [JOB])
    assert env.client.get(f"{API}/cluster/backup", headers=VIEWER).json() == [JOB]
    new = {"schedule": "sat 03:00", "all": 1, "storage": "pbs", "mode": "snapshot"}
    assert env.client.post(f"{API}/cluster/backup", headers=ADMIN, json=new).json() == {"success": True}
    env.client.put(f"{API}/cluster/backup/backup-nightly", headers=ADMIN, json={"enabled": 0})
    env.client.delete(f"{API}/cluster/backup/backup-nightly", headers=ADMIN)
    assert env.pve.writes == [("POST", "cluster/backup", new),
                              ("PUT", "cluster/backup/backup-nightly", {"enabled": 0}),
                              ("DELETE", "cluster/backup/backup-nightly", {})]


@pytest.mark.parametrize("method,path,body", [
    ("POST", "/cluster/backup", {"schedule": "02:00"}),
    ("PUT", "/cluster/backup/j1", {"enabled": 0}),
    ("DELETE", "/cluster/backup/j1", None),
])
def test_job_changes_are_admin_only(env, method, path, body):
    kw = {"json": body} if body is not None else {}
    for who in (OPER, VIEWER):
        r = env.client.request(method, API + path, headers=who, **kw)
        assert r.status_code == 403 and r.json()["detail"] == "Admin privileges required"
    assert env.pve.calls == []


def test_job_error_is_500(env):
    env.pve.reply("POST", "cluster/backup", PVEError("invalid schedule"))
    r = env.client.post(f"{API}/cluster/backup", headers=ADMIN, json={"schedule": "never"})
    assert r.status_code == 500 and "invalid schedule" in r.json()["detail"] and re.search(r"\(ref [0-9a-f]{8}\)$", r.json()["detail"])


def test_run_now_builds_vzdump_from_job_with_overrides(env):
    env.pve.reply("GET", "cluster/backup", [{"id": "other"}, JOB])
    env.pve.reply("POST", "nodes/pve2/vzdump", "UPID:pve2:run")
    r = env.client.post(f"{API}/cluster/backup/backup-nightly/run", headers=OPER,
                        json={"node": "pve2", "mode": "stop"})
    assert r.status_code == 200 and r.json() == {"upid": "UPID:pve2:run"}
    # schedule/enabled/type/id are job metadata, not vzdump options; empty and None values are dropped
    assert env.pve.writes == [("POST", "nodes/pve2/vzdump", {
        "vmid": "101,102", "storage": "pbs", "mode": "stop", "compress": "zstd", "keep-last": 7})]
    [(args, kw)] = env.tracked
    assert args == ("UPID:pve2:run", MINE, "pve2", "Backup schedule backup-nightly on pve2")
    assert kw == {"user_id": 2, "task_type": "vzdump"}


def test_run_now_requires_node_and_existing_job(env):
    r = env.client.post(f"{API}/cluster/backup/backup-nightly/run", headers=OPER, json={})
    assert r.status_code == 400 and r.json()["detail"] == "'node' is required"
    assert env.pve.calls == []
    env.pve.reply("GET", "cluster/backup", [JOB])
    r = env.client.post(f"{API}/cluster/backup/missing/run", headers=OPER, json={"node": "pve1"})
    assert r.status_code == 404 and r.json()["detail"] == "Backup schedule 'missing' not found"
    assert env.pve.writes == [] and env.tracked == []


def test_run_now_needs_operator(env):
    r = env.client.post(f"{API}/cluster/backup/backup-nightly/run", headers=VIEWER, json={"node": "pve1"})
    assert r.status_code == 403 and env.pve.calls == []


def test_history_across_nodes_sorted_and_limited(env):
    env.pve.reply("GET", "cluster/resources", [{"node": "pve1"}, {"node": "pve2"}, {"id": "junk"}])
    env.pve.reply("GET", "nodes/pve1/tasks", lambda kw: [{"upid": "a", "starttime": 100},
                                                         {"upid": "c", "starttime": 300}])
    env.pve.reply("GET", "nodes/pve2/tasks", lambda kw: [{"upid": "b", "starttime": 200}])
    r = env.client.get(f"{API}/backup/history?limit=2", headers=VIEWER)
    assert r.json() == [{"upid": "c", "starttime": 300, "_node": "pve1"},
                        {"upid": "b", "starttime": 200, "_node": "pve2"}]
    assert env.pve.calls == [
        ("GET", "cluster/resources", {"type": "node"}),
        ("GET", "nodes/pve1/tasks", {"limit": 1000, "start": 0, "typefilter": "vzdump"}),
        ("GET", "nodes/pve2/tasks", {"limit": 1000, "start": 0, "typefilter": "vzdump"}),
    ]


def test_history_single_node_skips_failing_node(env):
    env.pve.reply("GET", "nodes/pve1/tasks", lambda kw: [{"upid": "a", "starttime": 1}])
    assert env.client.get(f"{API}/backup/history?node=pve1", headers=VIEWER).json() == [
        {"upid": "a", "starttime": 1, "_node": "pve1"}]
    assert env.pve.calls[0] == ("GET", "nodes/pve1/tasks", {"limit": 2000, "start": 0, "typefilter": "vzdump"})
    env.pve.reply("GET", "nodes/pve1/tasks", PVEError("node offline"))
    assert env.client.get(f"{API}/backup/history?node=pve1", headers=VIEWER).json() == []
    env.pve.reply("GET", "cluster/resources", PVEError("no quorum"))
    r = env.client.get(f"{API}/backup/history", headers=VIEWER)
    assert r.status_code == 500 and "no quorum" in r.json()["detail"] and re.search(r"\(ref [0-9a-f]{8}\)$", r.json()["detail"])


@pytest.mark.parametrize("method,path", [
    ("GET", "/cluster/backup"),
    ("GET", "/backup/history"),
    ("POST", "/nodes/pve1/vzdump"),
    ("POST", "/cluster/backup/j1/run"),
])
def test_other_host_is_refused(env, method, path):
    r = env.client.request(method, f"/api/v1/pve-node/{OTHER}{path}", headers=OPER, json={"node": "pve1"})
    assert r.status_code == 403 and r.json()["detail"] == DENIED
    assert env.pve.calls == []

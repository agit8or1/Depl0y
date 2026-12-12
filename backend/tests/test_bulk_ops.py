"""Bulk guest operations (/pve-vm/bulk/*, /pve-vm/scripts/*) and VM groups (/vm-groups).

Each active host gets a recording fake Proxmox client (FakePVE): tests assert the
exact proxmoxer paths and parameters sent, per-VM error handling when Proxmox
fails, validation, role requirements and per-host scoping. No network, no sleeps.
"""
import time
import types

import re

import pytest
import requests
from tests.pve_errors import pve_error
from fastapi.testclient import TestClient

from app.api import bulk_ops
from app.core.cache import pve_cache
from app.core.database import SessionLocal, engine
from app.core.security import create_access_token
from app.models.database import Base, ProxmoxHost, User, UserHostPermission, UserRole, VMGroup
from tests.test_ha_failover import FakePVE

API = "/api/v1"
MINE, OTHER, DOWN = 1, 2, 3   # DOWN is inactive: _get_host answers 404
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
    for hid, active in ((MINE, True), (OTHER, True), (DOWN, False)):
        s.add(ProxmoxHost(id=hid, name=f"h{hid}", hostname=f"h{hid}.invalid", username="root@pam",
                          is_active=active))
    s.flush()
    s.add_all([UserHostPermission(user_id=2, host_id=MINE, can_view=True),
               UserHostPermission(user_id=3, host_id=MINE, can_view=True)])
    s.commit()
    yield s
    s.close()


@pytest.fixture
def pves(monkeypatch):
    """host_id -> FakePVE; bulk_ops._pve hands out the one for the host it is given."""
    fakes = {MINE: FakePVE(), OTHER: FakePVE()}
    monkeypatch.setattr(bulk_ops, "_pve", lambda host: fakes[host.id])
    return fakes


@pytest.fixture
def sleeps(monkeypatch):
    slept = []
    monkeypatch.setattr(bulk_ops, "_time", types.SimpleNamespace(sleep=slept.append, time=time.time))
    return slept


@pytest.fixture
def client():
    from app.main import app
    return TestClient(app)


def _h(username):
    return {"Authorization": "Bearer " + create_access_token({"sub": username, "tv": 0})}


def post(client, path, body, user="oper"):
    return client.post(f"{API}/pve-vm{path}", json=body, headers=_h(user))


def writes(fake):
    return [c for c in fake._calls if c[0] != "GET"]


def vm(vmid, host=MINE, node="pve-a"):
    return {"host_id": host, "node": node, "vmid": vmid}


# ── bulk power ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("action, mode, endpoint", [
    ("start", "graceful", "start"),
    ("reboot", "graceful", "reboot"),
    ("reset", "graceful", "reset"),
    ("shutdown", "graceful", "shutdown"),
    ("shutdown", "force", "stop"),
    ("stop", "graceful", "shutdown"),   # graceful stop is an ACPI shutdown
    ("stop", "force", "stop"),
])
def test_bulk_power_sends_the_matching_status_call(client, pves, action, mode, endpoint):
    pves[MINE]._replies[("POST", f"nodes/pve-a/qemu/101/status/{endpoint}")] = "UPID:101"
    r = post(client, "/bulk/power", {"vms": [vm(101), vm(102, node="pve-b")], "action": action,
                                     "shutdown_mode": mode})
    assert r.status_code == 200
    assert writes(pves[MINE]) == [("POST", f"nodes/pve-a/qemu/101/status/{endpoint}", {}),
                                  ("POST", f"nodes/pve-b/qemu/102/status/{endpoint}", {})]
    res = r.json()["results"]
    assert res[0] == {"host_id": MINE, "node": "pve-a", "vmid": 101, "upid": "UPID:101", "error": None}
    assert [e["vmid"] for e in res] == [101, 102]


def test_bulk_power_rejects_unknown_action_before_any_call(client, pves):
    r = post(client, "/bulk/power", {"vms": [vm(101)], "action": "destroy"})
    assert r.status_code == 400 and "Invalid action" in r.json()["detail"]
    assert pves[MINE]._calls == []


def test_bulk_power_reports_per_vm_failures_and_keeps_going(client, pves, db):
    pves[MINE]._replies[("POST", "nodes/pve-a/qemu/101/status/start")] = pve_error("VM 101 locked")
    pves[MINE]._replies[("POST", "nodes/pve-a/qemu/103/status/start")] = "UPID:103"
    r = post(client, "/bulk/power", {"vms": [vm(101), vm(9, host=DOWN), vm(103)], "action": "start"},
             user="admin")
    res = r.json()["results"]
    assert r.status_code == 200
    assert "VM 101 locked" in res[0]["error"] and re.search(r"\(ref [0-9a-f]{8}\)$", res[0]["error"]) and res[0]["upid"] is None
    assert res[1]["error"] == f"Proxmox host {DOWN} not found"
    assert res[2] == {"host_id": MINE, "node": "pve-a", "vmid": 103, "upid": "UPID:103", "error": None}


def test_bulk_power_spans_hosts_and_clears_their_cache(client, pves):
    pve_cache.set(f"pve:{OTHER}:vms", [1])
    pve_cache.set("pve:99:vms", [1])
    r = post(client, "/bulk/power", {"vms": [vm(101), vm(201, host=OTHER, node="pve-x")], "action": "reboot"},
             user="admin")
    assert r.status_code == 200
    assert writes(pves[MINE]) == [("POST", "nodes/pve-a/qemu/101/status/reboot", {})]
    assert writes(pves[OTHER]) == [("POST", "nodes/pve-x/qemu/201/status/reboot", {})]
    assert pve_cache.get(f"pve:{OTHER}:vms") is None
    assert pve_cache.get("pve:99:vms") == [1]
    pve_cache.clear_prefix("pve:99:")


# ── rolling restart ───────────────────────────────────────────────────────

def test_rolling_restart_shuts_down_waits_starts_then_pauses(client, pves, sleeps):
    states = iter(["running", "running", "stopped"])
    pves[MINE]._replies.update({
        ("POST", "nodes/pve-a/qemu/101/status/shutdown"): "UPID:sd101",
        ("POST", "nodes/pve-a/qemu/101/status/start"): "UPID:st101",
        ("GET", "nodes/pve-a/qemu/101/status/current"): lambda kw: {"status": next(states)},
        ("GET", "nodes/pve-a/qemu/102/status/current"): {"status": "stopped"},
    })
    r = post(client, "/bulk/rolling-restart", {"vms": [vm(101), vm(102)], "delay_seconds": 45})
    assert r.status_code == 200
    calls = [c[:2] for c in pves[MINE]._calls]
    assert calls == [
        ("POST", "nodes/pve-a/qemu/101/status/shutdown"),
        ("GET", "nodes/pve-a/qemu/101/status/current"),
        ("GET", "nodes/pve-a/qemu/101/status/current"),
        ("GET", "nodes/pve-a/qemu/101/status/current"),
        ("POST", "nodes/pve-a/qemu/101/status/start"),
        ("POST", "nodes/pve-a/qemu/102/status/shutdown"),
        ("GET", "nodes/pve-a/qemu/102/status/current"),
        ("POST", "nodes/pve-a/qemu/102/status/start"),
    ]
    # three 3 s polls, the 45 s gap, one poll for the last VM and no trailing delay
    assert sleeps == [3, 3, 3, 45, 3]
    res = r.json()["results"]
    assert res[0] == {"host_id": MINE, "node": "pve-a", "vmid": 101, "shutdown_upid": "UPID:sd101",
                      "start_upid": "UPID:st101", "error": None, "status": "restarted"}
    assert res[1]["status"] == "restarted"


def test_rolling_restart_force_uses_stop_and_gives_up_waiting_after_120s(client, pves, sleeps):
    pves[MINE]._replies[("GET", "nodes/pve-a/qemu/101/status/current")] = RuntimeError("timeout")
    r = post(client, "/bulk/rolling-restart", {"vms": [vm(101)], "shutdown_mode": "force"})
    assert r.status_code == 200
    assert writes(pves[MINE]) == [("POST", "nodes/pve-a/qemu/101/status/stop", {}),
                                  ("POST", "nodes/pve-a/qemu/101/status/start", {})]
    assert sleeps == [3] * 40


def test_rolling_restart_failure_marks_vm_failed_and_continues(client, pves, sleeps):
    pves[MINE]._replies.update({
        ("POST", "nodes/pve-a/qemu/101/status/shutdown"): pve_error("no such VM"),
        ("GET", "nodes/pve-a/qemu/102/status/current"): {"status": "stopped"},
    })
    r = post(client, "/bulk/rolling-restart", {"vms": [vm(101), vm(102)], "delay_seconds": 0})
    res = r.json()["results"]
    assert res[0]["status"] == "failed" and "no such VM" in res[0]["error"]
    assert res[0]["start_upid"] is None
    assert res[1]["status"] == "restarted"
    assert ("POST", "nodes/pve-a/qemu/101/status/start", {}) not in pves[MINE]._calls


# ── bulk snapshot ─────────────────────────────────────────────────────────

def test_bulk_snapshot_expands_template_and_sends_params(client, pves):
    pves[MINE]._replies[("GET", "nodes/pve-a/qemu/101/config")] = {"name": "web1"}
    pves[MINE]._replies[("GET", "nodes/pve-a/qemu/102/config")] = RuntimeError("down")
    today = time.strftime("%Y%m%d", time.gmtime())
    r = post(client, "/bulk/snapshot", {"vms": [vm(101), vm(102)], "snapname_template": "pre_{name}_{vmid}_{date}",
                                        "description": "before upgrade", "vmstate": True})
    assert r.status_code == 200
    assert writes(pves[MINE]) == [
        ("POST", "nodes/pve-a/qemu/101/snapshot",
         {"snapname": f"pre_web1_101_{today}", "description": "before upgrade", "vmstate": 1}),
        # config lookup failed: the VMID stands in for the name
        ("POST", "nodes/pve-a/qemu/102/snapshot",
         {"snapname": f"pre_102_102_{today}", "description": "before upgrade", "vmstate": 1}),
    ]
    assert [e["snapname"] for e in r.json()["results"]] == [f"pre_web1_101_{today}", f"pre_102_102_{today}"]


def test_bulk_snapshot_defaults_truncation_and_errors(client, pves):
    pves[MINE]._replies[("GET", "nodes/pve-a/qemu/101/config")] = {"name": "x" * 60}
    pves[MINE]._replies[("POST", "nodes/pve-a/qemu/102/snapshot")] = pve_error("snapshot feature not available")
    r = post(client, "/bulk/snapshot", {"vms": [vm(101), vm(102)], "snapname_template": "{name}"})
    first, second = r.json()["results"]
    assert first["snapname"] == "x" * 40 and first["error"] is None
    assert writes(pves[MINE])[0][2] == {"snapname": "x" * 40, "description": "Bulk snapshot", "vmstate": 0}
    assert "snapshot feature not available" in second["error"] and second["upid"] is None


def test_bulk_delete_snapshots_removes_only_old_ones(client, pves):
    now = time.time()
    pves[MINE]._replies[("GET", "nodes/pve-a/qemu/101/snapshot")] = [
        {"name": "old", "snaptime": now - 10 * 86400},
        {"name": "stuck", "snaptime": now - 20 * 86400},
        {"name": "new", "snaptime": now - 86400},
        {"name": "nodate"},
        {"name": "current"},
    ]
    pves[MINE]._replies[("DELETE", "nodes/pve-a/qemu/101/snapshot/stuck")] = pve_error("locked")
    pves[MINE]._replies[("GET", "nodes/pve-a/qemu/102/snapshot")] = pve_error("no such VM")
    r = post(client, "/bulk/delete-snapshots", {"vms": [vm(101), vm(102)], "older_than_days": 7})
    assert writes(pves[MINE]) == [("DELETE", "nodes/pve-a/qemu/101/snapshot/old", {}),
                                  ("DELETE", "nodes/pve-a/qemu/101/snapshot/stuck", {})]
    a, b = r.json()["results"]
    assert a["deleted"] == ["old"] and [e["snap"] for e in a["errors"]] == ["stuck"]
    assert "locked" in a["errors"][0]["error"] and re.search(r"\(ref [0-9a-f]{8}\)$", a["errors"][0]["error"])
    assert b["deleted"] == [] and [e["snap"] for e in b["errors"]] == ["*"] and "no such VM" in b["errors"][0]["error"]


# ── bulk config ───────────────────────────────────────────────────────────

def test_bulk_config_merges_tags_and_puts_payload(client, pves):
    pves[MINE]._replies[("GET", "nodes/pve-a/qemu/101/config")] = {"tags": "prod;old"}
    r = post(client, "/bulk/config", {"vms": [vm(101)], "cores": 4, "memory": 4096, "onboot": True,
                                      "tags_add": [" Web ", "prod"], "tags_remove": ["OLD"]})
    want = {"cores": 4, "memory": 4096, "onboot": 1, "tags": "prod;web"}
    assert writes(pves[MINE]) == [("PUT", "nodes/pve-a/qemu/101/config", want)]
    assert r.json()["results"][0]["changes_applied"] == want


def test_bulk_config_dry_run_and_nothing_to_update(client, pves):
    r = post(client, "/bulk/config", {"vms": [vm(101)], "cores": 2, "dry_run": True})
    assert writes(pves[MINE]) == [] and r.json()["results"][0]["changes_applied"] == {"cores": 2}
    r = post(client, "/bulk/config", {"vms": [vm(101)]})
    assert r.json()["results"][0]["error"] == "Nothing to update" and writes(pves[MINE]) == []


def test_bulk_config_preview_diffs_only_changes(client, pves):
    pves[MINE]._replies[("GET", "nodes/pve-a/qemu/101/config")] = {"name": "db", "cores": 2, "memory": 2048,
                                                                      "tags": "a"}
    r = post(client, "/bulk/config/preview", {"vms": [vm(101)], "cores": 2, "memory": 8192, "tags_add": ["b"]})
    e = r.json()["results"][0]
    assert e["vm_name"] == "db"
    assert e["diff"] == {"memory": {"from": 2048, "to": 8192}, "tags": {"from": ["a"], "to": ["a", "b"]}}
    assert writes(pves[MINE]) == []


# ── bulk migrate ──────────────────────────────────────────────────────────

def test_bulk_migrate_sends_target_and_flags(client, pves):
    pves[MINE]._replies[("POST", "nodes/pve-b/qemu/102/migrate")] = pve_error("storage 'local-lvm' not available")
    r = post(client, "/bulk/migrate", {"vms": [vm(101), vm(102, node="pve-b")], "target_node": "pve-c",
                                       "with_local_disks": True})
    assert writes(pves[MINE]) == [
        ("POST", "nodes/pve-a/qemu/101/migrate", {"target": "pve-c", "online": 1, "with_local_disks": 1}),
        ("POST", "nodes/pve-b/qemu/102/migrate", {"target": "pve-c", "online": 1, "with_local_disks": 1}),
    ]
    a, b = r.json()["results"]
    assert a["error"] is None and "storage 'local-lvm' not available" in b["error"]
    post(client, "/bulk/migrate", {"vms": [vm(103)], "target_node": "pve-c", "online": False})
    assert writes(pves[MINE])[-1][2] == {"target": "pve-c", "online": 0, "with_local_disks": 0}


# ── validation, roles, scoping ────────────────────────────────────────────

@pytest.mark.parametrize("path, body", [
    ("/bulk/power", {"vms": [{"host_id": MINE, "node": "pve-a"}], "action": "start"}),
    ("/bulk/power", {"vms": [vm(101)]}),
    ("/bulk/power", {"vms": [{"host_id": MINE, "node": "pve-a", "vmid": "abc"}], "action": "start"}),
    ("/bulk/migrate", {"vms": [vm(101)]}),
    ("/bulk/delete-snapshots", {"vms": [vm(101)]}),
    ("/scripts/tag-compliance", {"host_id": MINE}),
])
def test_malformed_bodies_are_422(client, pves, path, body):
    assert post(client, path, body).status_code == 422
    assert pves[MINE]._calls == []


BULK_BODIES = [
    ("/bulk/power", {"action": "start"}),
    ("/bulk/rolling-restart", {}),
    ("/bulk/snapshot", {}),
    ("/bulk/delete-snapshots", {"older_than_days": 1}),
    ("/bulk/config", {"cores": 2}),
    ("/bulk/config/preview", {"cores": 2}),
    ("/bulk/migrate", {"target_node": "pve-c"}),
]
SCRIPTS = ["cleanup-snapshots", "resource-audit", "nightly-snapshot", "vm-health-check", "resource-rebalancer",
           "config-standardizer"]


@pytest.mark.parametrize("path, extra", BULK_BODIES)
def test_viewer_is_refused_bulk_operations(client, pves, path, extra):
    r = post(client, path, {"vms": [vm(101)], **extra}, user="viewer")
    assert r.status_code == 403 and r.json()["detail"] == "Operator privileges required"
    assert pves[MINE]._calls == []


@pytest.mark.parametrize("path, extra", BULK_BODIES)
def test_one_ungranted_host_refuses_the_whole_bulk_request(client, pves, sleeps, path, extra):
    r = post(client, path, {"vms": [vm(101), vm(201, host=OTHER)], **extra})
    assert r.status_code == 403 and r.json()["detail"] == DENIED
    assert pves[MINE]._calls == [] and pves[OTHER]._calls == []


@pytest.mark.parametrize("name", SCRIPTS + ["tag-compliance", "bulk-tag-updater"])
def test_scripts_are_host_scoped_and_operator_only(client, pves, name):
    body = {"host_id": OTHER, "required_tags": ["x"], "tags_add": ["x"]}
    r = post(client, f"/scripts/{name}", body)
    assert r.status_code == 403 and r.json()["detail"] == DENIED
    r = post(client, f"/scripts/{name}", dict(body, host_id=MINE), user="viewer")
    assert r.status_code == 403 and r.json()["detail"] == "Operator privileges required"
    assert pves[MINE]._calls == [] and pves[OTHER]._calls == []


def test_orphaned_disks_is_host_scoped(client, pves):
    r = client.get(f"{API}/pve-vm/orphaned-disks/{OTHER}", headers=_h("oper"))
    assert r.status_code == 403 and r.json()["detail"] == DENIED
    r = client.get(f"{API}/pve-vm/orphaned-disks/{MINE}", headers=_h("viewer"))
    assert r.status_code == 403
    r = client.get(f"{API}/pve-vm/orphaned-disks/{DOWN}", headers=_h("admin"))
    assert r.status_code == 404


def test_unauthenticated_bulk_request_is_rejected(client, pves):
    r = client.post(f"{API}/pve-vm/bulk/power", json={"vms": [vm(101)], "action": "start"})
    assert r.status_code == 401 and pves[MINE]._calls == []


# ── scripts ───────────────────────────────────────────────────────────────

def _cluster(fake, vms, configs=None):
    fake._replies[("GET", "nodes")] = [{"node": "pve-a"}, {"node": "pve-b"}]
    for n in ("pve-a", "pve-b"):
        fake._replies[("GET", f"nodes/{n}/qemu")] = [v for v in vms if v["node"] == n]
    fake._replies[("GET", "cluster/resources")] = vms
    for vmid, cfg in (configs or {}).items():
        node = next(v["node"] for v in vms if v["vmid"] == vmid)
        fake._replies[("GET", f"nodes/{node}/qemu/{vmid}/config")] = cfg


def test_script_cleanup_snapshots_dry_run_then_delete(client, pves):
    old = time.time() - 40 * 86400
    _cluster(pves[MINE], [{"vmid": 101, "node": "pve-a", "name": "a"}, {"vmid": 201, "node": "pve-b"}])
    pves[MINE]._replies[("GET", "nodes/pve-a/qemu/101/snapshot")] = [
        {"name": "ancient", "snaptime": old}, {"name": "fresh", "snaptime": time.time()}, {"name": "current"}]
    pves[MINE]._replies[("GET", "nodes/pve-b/qemu/201/snapshot")] = RuntimeError("down")
    r = post(client, "/scripts/cleanup-snapshots", {"host_id": MINE})
    assert r.json()["total_found"] == 1 and r.json()["dry_run"] is True
    assert writes(pves[MINE]) == []
    r = post(client, "/scripts/cleanup-snapshots", {"host_id": MINE, "dry_run": False})
    assert writes(pves[MINE]) == [("DELETE", "nodes/pve-a/qemu/101/snapshot/ancient", {})]
    assert r.json()["findings"][0]["deleted"] is True


def test_script_nightly_snapshot_only_running_and_counts(client, pves):
    _cluster(pves[MINE], [{"vmid": 101, "node": "pve-a", "name": "web", "status": "running"},
                          {"vmid": 102, "node": "pve-a", "name": "off", "status": "stopped"},
                          {"vmid": 201, "node": "pve-b", "name": "db", "status": "running"}])
    pves[MINE]._replies[("POST", "nodes/pve-b/qemu/201/snapshot")] = pve_error("locked")
    today = time.strftime("%Y%m%d", time.gmtime())
    r = post(client, "/scripts/nightly-snapshot", {"host_id": MINE, "dry_run": False,
                                                   "snapname_template": "n_{name}_{date}"})
    assert writes(pves[MINE]) == [
        ("POST", "nodes/pve-a/qemu/101/snapshot",
         {"snapname": f"n_web_{today}", "description": "Nightly automated snapshot", "vmstate": 0}),
        ("POST", "nodes/pve-b/qemu/201/snapshot",
         {"snapname": f"n_db_{today}", "description": "Nightly automated snapshot", "vmstate": 0}),
    ]
    body = r.json()
    assert (body["total_vms"], body["total_ok"], body["total_errors"]) == (2, 1, 1)


def test_script_tag_compliance_and_bulk_tag_updater(client, pves):
    vms = [{"vmid": 101, "node": "pve-a", "tags": "prod;web"}, {"vmid": 102, "node": "pve-a", "tags": "web"}]
    _cluster(pves[MINE], vms, {101: {"tags": "prod;web"}, 102: {"tags": "web"}})
    r = post(client, "/scripts/tag-compliance", {"host_id": MINE, "required_tags": ["Prod"], "dry_run": False})
    assert r.json()["non_compliant_count"] == 1
    assert writes(pves[MINE]) == [("PUT", "nodes/pve-a/qemu/102/config", {"tags": "web;prod"})]
    assert pves[MINE]._calls[0] == ("GET", "cluster/resources", {"type": "vm"})

    pves[MINE]._calls.clear()
    r = post(client, "/scripts/bulk-tag-updater", {"host_id": MINE, "vmids": [101], "tags_remove": ["WEB"],
                                                   "dry_run": False})
    assert writes(pves[MINE]) == [("PUT", "nodes/pve-a/qemu/101/config", {"tags": "prod"})]
    assert r.json()["changed_count"] == 1
    r = post(client, "/scripts/bulk-tag-updater", {"host_id": MINE})
    assert r.status_code == 400 and r.json()["detail"] == "Provide tags_add or tags_remove"


def test_script_config_standardizer_fixes_drift(client, pves):
    _cluster(pves[MINE], [{"vmid": 101, "node": "pve-a"}, {"vmid": 102, "node": "pve-a"}],
             {101: {"agent": "0", "onboot": 0, "tags": "web"}, 102: {"agent": "1", "onboot": 1, "tags": "backup"}})
    r = post(client, "/scripts/config-standardizer", {"host_id": MINE, "required_tags": ["Backup"]})
    assert writes(pves[MINE]) == []          # dry run by default
    r = post(client, "/scripts/config-standardizer", {"host_id": MINE, "required_tags": ["Backup"],
                                                      "dry_run": False})
    assert writes(pves[MINE]) == [("PUT", "nodes/pve-a/qemu/101/config",
                                   {"agent": "enabled=1", "onboot": 1, "tags": "web;backup"})]
    body = r.json()
    assert (body["compliant_count"], body["non_compliant_count"], body["error_count"]) == (1, 1, 0)


def test_script_health_check_audit_and_rebalancer(client, pves):
    GiB = 1 << 30
    _cluster(pves[MINE], [
        {"vmid": 101, "node": "pve-a", "name": "a", "status": "running", "maxcpu": 4, "maxmem": 4 * GiB},
        {"vmid": 102, "node": "pve-a", "name": "b", "status": "stopped"},
        {"vmid": 201, "node": "pve-b", "name": "c", "status": "paused"},
    ])
    r = post(client, "/scripts/vm-health-check", {"host_id": MINE}).json()
    assert (r["running"], r["stopped"], r["paused"], r["alert_count"]) == (1, 1, 1, 2)
    r = post(client, "/scripts/vm-health-check", {"host_id": MINE, "expected_running_vmids": [102]}).json()
    assert r["total_vms"] == 1 and r["alerts"][0]["message"] == "VM 102 (b) is stopped"

    pves[MINE]._replies[("GET", "nodes/pve-a/qemu/101/rrddata")] = [
        {"cpu": 0.05, "mem": GiB, "maxmem": 4 * GiB}, {"cpu": 0.15, "mem": GiB, "maxmem": 4 * GiB}]
    r = post(client, "/scripts/resource-audit", {"host_id": MINE}).json()
    assert ("GET", "nodes/pve-a/qemu/101/rrddata", {"timeframe": "hour", "cf": "AVERAGE"}) in pves[MINE]._calls
    assert r["report"] == [{"node": "pve-a", "vmid": 101, "vm_name": "a", "allocated_cores": 4,
                            "allocated_memory_mb": 4096, "cpu_avg_pct": 10.0, "mem_avg_pct": 25.0,
                            "over_provisioned_cpu": True, "over_provisioned_ram": False}]

    pves[MINE]._replies[("GET", "nodes")] = [
        {"node": "pve-a", "maxcpu": 10, "cpu": 9, "maxmem": 100, "mem": 90},
        {"node": "pve-b", "maxcpu": 10, "cpu": 1, "maxmem": 100, "mem": 10}]
    r = post(client, "/scripts/resource-rebalancer", {"host_id": MINE}).json()
    assert r["overloaded_nodes"] == ["pve-a"] and r["underloaded_nodes"] == ["pve-b"]
    assert [(s["from_node"], s["to_node"], s["vmid"]) for s in r["suggestions"]] == [("pve-a", "pve-b", 101)]
    assert writes(pves[MINE]) == []          # read-only scripts never write


def test_script_proxmox_listing_failure_is_500(client, pves):
    pves[MINE]._replies[("GET", "cluster/resources")] = pve_error("Unauthorized", 401)
    r = post(client, "/scripts/vm-health-check", {"host_id": MINE})
    assert r.status_code == 500 and "401 Unauthorized" in r.json()["detail"]
    pves[MINE]._replies[("GET", "nodes")] = requests.exceptions.ConnectionError("connection refused")
    r = post(client, "/scripts/nightly-snapshot", {"host_id": MINE, "dry_run": False})
    assert r.status_code == 500 and writes(pves[MINE]) == []


def test_orphaned_disks_lists_unreferenced_volumes(client, pves):
    f = pves[MINE]
    f._replies.update({
        ("GET", "nodes"): [{"node": "pve-a"}],
        ("GET", "nodes/pve-a/qemu"): [{"vmid": 101}],
        ("GET", "nodes/pve-a/qemu/101/config"): {"scsi0": "local-lvm:vm-101-disk-0,size=8G",
                                                 "unused0": "local-lvm:vm-101-disk-1",
                                                 "ide2": "none,media=cdrom"},
        ("GET", "nodes/pve-a/lxc"): [{"vmid": 150}],
        ("GET", "nodes/pve-a/lxc/150/config"): {"rootfs": "local-lvm:vm-150-disk-0,size=4G"},
        ("GET", "nodes/pve-a/storage"): [{"storage": "local-lvm"}],
        ("GET", "nodes/pve-a/storage/local-lvm/content"): [
            {"volid": "local-lvm:vm-101-disk-0", "content": "images"},
            {"volid": "local-lvm:vm-101-disk-1", "content": "images"},
            {"volid": "local-lvm:vm-150-disk-0", "content": "rootdir"},
            {"volid": "local-lvm:vm-999-disk-0", "content": "images", "size": 5},
            {"volid": "local:iso/x.iso", "content": "iso"},
        ],
    })
    r = client.get(f"{API}/pve-vm/orphaned-disks/{MINE}", headers=_h("oper")).json()
    assert r["count"] == 1 and r["orphans"][0]["volid"] == "local-lvm:vm-999-disk-0"
    assert writes(f) == []


# ── VM groups ─────────────────────────────────────────────────────────────

def grp(client, body, user="oper"):
    return client.post(f"{API}/vm-groups/", json=body, headers=_h(user))


def test_vm_group_crud_and_membership(client, db):
    r = grp(client, {"name": "web", "host_id": MINE, "vmids": ["101", "102", "101"]})
    assert r.status_code == 201
    g = r.json()
    assert g["vmids"] == ["101", "102"] and g["color"] == "#3b82f6" and g["host_id"] == MINE
    gid = g["id"]
    h = _h("oper")
    assert client.post(f"{API}/vm-groups/{gid}/add-vm", json={"vmid": "103"}, headers=h).json()["vmids"] == \
        ["101", "102", "103"]
    assert client.post(f"{API}/vm-groups/{gid}/add-vm", json={"vmid": "103"}, headers=h).json()["vmids"] == \
        ["101", "102", "103"]
    assert client.delete(f"{API}/vm-groups/{gid}/remove-vm/101", headers=h).json()["vmids"] == ["102", "103"]
    r = client.put(f"{API}/vm-groups/{gid}", json={"name": "web2", "color": "#ff0000"}, headers=h)
    assert r.json()["name"] == "web2" and r.json()["color"] == "#ff0000" and r.json()["vmids"] == ["102", "103"]
    assert client.get(f"{API}/vm-groups/{gid}", headers=_h("viewer")).json()["name"] == "web2"
    assert client.delete(f"{API}/vm-groups/{gid}", headers=h).status_code == 204
    assert client.get(f"{API}/vm-groups/{gid}", headers=h).status_code == 404
    db.expire_all()
    assert db.query(VMGroup).count() == 0


def test_vm_group_validation(client):
    assert grp(client, {"name": "a"}).status_code == 201
    r = grp(client, {"name": "a"})
    assert r.status_code == 400 and "already exists" in r.json()["detail"]
    assert grp(client, {"name": "x" * 101}).status_code == 422
    assert grp(client, {"name": "b", "color": "#12345678"}).status_code == 422
    gid = grp(client, {"name": "b"}).json()["id"]
    r = client.put(f"{API}/vm-groups/{gid}", json={"name": "a"}, headers=_h("oper"))
    assert r.status_code == 400
    for method, path in (("PUT", "/999"), ("DELETE", "/999"), ("POST", "/999/add-vm"),
                         ("DELETE", "/999/remove-vm/1")):
        r = client.request(method, f"{API}/vm-groups{path}", json={"vmid": "1"}, headers=_h("oper"))
        assert r.status_code == 404, (method, path)


def test_vm_group_roles(client):
    gid = grp(client, {"name": "g", "host_id": MINE}, user="admin").json()["id"]
    v = _h("viewer")
    assert grp(client, {"name": "v"}, user="viewer").status_code == 403
    assert client.put(f"{API}/vm-groups/{gid}", json={"name": "z"}, headers=v).status_code == 403
    assert client.delete(f"{API}/vm-groups/{gid}", headers=v).status_code == 403
    assert client.post(f"{API}/vm-groups/{gid}/add-vm", json={"vmid": "1"}, headers=v).status_code == 403
    assert client.delete(f"{API}/vm-groups/{gid}/remove-vm/1", headers=v).status_code == 403
    assert client.get(f"{API}/vm-groups/", headers=v).status_code == 200


def test_vm_group_host_scoping(client, db):
    other = grp(client, {"name": "other", "host_id": OTHER}, user="admin").json()["id"]
    mine = grp(client, {"name": "mine", "host_id": MINE}, user="admin").json()["id"]
    grp(client, {"name": "loose"}, user="admin")
    h = _h("oper")
    assert sorted(g["name"] for g in client.get(f"{API}/vm-groups/", headers=h).json()) == ["loose", "mine"]
    assert len(client.get(f"{API}/vm-groups/", headers=_h("admin")).json()) == 3
    for method, path, body in (("GET", f"/{other}", None), ("PUT", f"/{other}", {"name": "x"}),
                               ("DELETE", f"/{other}", None), ("POST", f"/{other}/add-vm", {"vmid": "1"}),
                               ("DELETE", f"/{other}/remove-vm/1", None)):
        r = client.request(method, f"{API}/vm-groups{path}", json=body, headers=h)
        assert r.status_code == 403 and r.json()["detail"] == DENIED, (method, path)
    assert grp(client, {"name": "new", "host_id": OTHER}).status_code == 403
    # moving a group you can see onto a host you cannot is refused, and nothing changes
    r = client.put(f"{API}/vm-groups/{mine}", json={"host_id": OTHER}, headers=h)
    assert r.status_code == 403
    db.expire_all()
    assert db.get(VMGroup, mine).host_id == MINE and db.get(VMGroup, other).name == "other"

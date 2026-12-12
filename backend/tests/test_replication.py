"""Replication jobs: the cluster-wide Replication page routes (app.api.cluster) and the
per-VM wrappers on the VM page (app.api.vm_config), against a simulated Proxmox API."""
import inspect
import types

import pytest
from tests.pve_errors import pve_error
from fastapi import HTTPException

from app.api import cluster, vm_config
from app.api.auth import get_current_user, require_operator
from tests.test_ha_failover import FakePVE

USER = types.SimpleNamespace(id=1)

# What GET /cluster/replication returns on a three-node cluster
JOBS = [
    {"id": "100-0", "guest": 100, "type": "local", "target": "pve2", "schedule": "*/15", "jobnum": 0,
     "source": "pve1"},
    {"id": "100-1", "guest": 100, "type": "local", "target": "pve3", "schedule": "*/30", "jobnum": 1,
     "source": "pve1"},
    {"id": "205-0", "guest": 205, "type": "local", "target": "pve1", "schedule": "*/15", "jobnum": 0,
     "source": "pve2", "rate": 50},
]
RESOURCES = [
    {"id": "qemu/100", "vmid": 100, "node": "pve1", "type": "qemu"},
    {"id": "lxc/205", "vmid": 205, "node": "pve3", "type": "lxc"},   # migrated since the job last ran
]


@pytest.fixture
def pve(monkeypatch):
    fake = FakePVE(replies={
        ("GET", "cluster/replication"): JOBS,
        ("GET", "cluster/resources"): RESOURCES,
        ("GET", "cluster/replication/100-0"): JOBS[0],
        ("GET", "cluster/replication/205-0"): JOBS[2],
        ("POST", "nodes/pve1/replication/100-0/schedule_now"): "UPID:pve1:0001:replicate:100-0:root@pam:",
        ("POST", "nodes/pve3/replication/205-0/schedule_now"): "UPID:pve3:0002:replicate:205-0:root@pam:",
        ("GET", "nodes/pve1/replication/100-0/log"): [
            {"n": 1, "t": "2026-12-01 10:15:00 100-0: start replication job"},
            {"n": 2, "t": "2026-12-01 10:15:03 100-0: end replication job"},
        ],
    })
    monkeypatch.setattr(cluster, "_get_host", lambda host_id, db: object())
    monkeypatch.setattr(cluster, "_pve", lambda host: fake)
    monkeypatch.setattr(vm_config, "_get_host", lambda host_id, db: object())
    monkeypatch.setattr(vm_config, "_svc", lambda host: object())
    monkeypatch.setattr(vm_config, "_pve", lambda svc: fake)
    return fake


def writes(fake):
    return [c for c in fake._calls if c[0] != "GET"]


# ── cluster-wide routes (Replication page) ──────────────────────────────────

def test_list_returns_proxmox_jobs_and_empty_on_error(pve):
    assert cluster.list_replication(1, db=None, current_user=USER) == JOBS
    pve._replies[("GET", "cluster/replication")] = ConnectionError("host down")
    assert cluster.list_replication(1, db=None, current_user=USER) == []


def test_create_passes_a_valid_job_through_unchanged(pve):
    body = {"id": "300-0", "type": "local", "target": "pve2", "guest": 300, "schedule": "*/10", "rate": 20}
    assert cluster.create_replication(1, dict(body), db=None, current_user=USER) == {"success": True, "id": "300-0"}
    assert writes(pve) == [("POST", "cluster/replication", body)]


def test_create_rewrites_the_page_style_id_to_the_next_free_job_number(pve):
    # The Replication page sends "<vmid>-<target>-0"; Proxmox only accepts "<vmid>-<n>".
    body = {"id": "100-pve2-0", "type": "local", "target": "pve2", "guest": 100, "compress": 1}
    res = cluster.create_replication(1, body, db=None, current_user=USER)
    assert res == {"success": True, "id": "100-2"}           # 100-0 and 100-1 are taken
    assert writes(pve) == [("POST", "cluster/replication", {**body, "id": "100-2"})]


def test_create_error_from_proxmox_is_a_500_with_its_message(pve):
    pve._replies[("POST", "cluster/replication")] = pve_error(
        "Parameter verification failed.", 400, errors={"target": "target node 'pve1' is the source node"})
    with pytest.raises(HTTPException) as e:
        cluster.create_replication(1, {"id": "100-2", "type": "local", "target": "pve1", "guest": 100},
                                   db=None, current_user=USER)
    assert e.value.status_code == 500 and "is the source node" in e.value.detail


def test_update_and_delete_address_the_job(pve):
    cluster.update_replication(1, "100-0", {"schedule": "*/5", "rate": 10}, db=None, current_user=USER)
    cluster.delete_replication(1, "100-1", db=None, current_user=USER)
    assert writes(pve) == [("PUT", "cluster/replication/100-0", {"schedule": "*/5", "rate": 10}),
                           ("DELETE", "cluster/replication/100-1", {})]
    pve._replies[("DELETE", "cluster/replication/999-0")] = pve_error("no such replication job")
    with pytest.raises(HTTPException) as e:
        cluster.delete_replication(1, "999-0", db=None, current_user=USER)
    assert e.value.status_code == 500 and "no such replication job" in e.value.detail


def test_force_sync_runs_on_the_node_holding_the_guest(pve):
    res = cluster.force_replication(1, "100-0", db=None, current_user=USER)
    assert res == {"success": True, "upid": "UPID:pve1:0001:replicate:100-0:root@pam:", "node": "pve1"}
    assert writes(pve) == [("POST", "nodes/pve1/replication/100-0/schedule_now", {})]


def test_force_sync_follows_a_migrated_guest_not_the_stale_source(pve):
    res = cluster.force_replication(1, "205-0", db=None, current_user=USER)
    assert res["node"] == "pve3"
    assert writes(pve) == [("POST", "nodes/pve3/replication/205-0/schedule_now", {})]


def test_force_sync_falls_back_to_the_job_source_and_404s_when_unknown(pve):
    pve._replies[("GET", "cluster/resources")] = []
    assert cluster.force_replication(1, "100-0", db=None, current_user=USER)["node"] == "pve1"
    pve._replies[("GET", "cluster/replication/400-0")] = {"id": "400-0", "guest": 400, "target": "pve2"}
    with pytest.raises(HTTPException) as e:
        cluster.force_replication(1, "400-0", db=None, current_user=USER)
    assert e.value.status_code == 404
    assert not any(p.endswith("400-0/schedule_now") for _, p, _ in pve._calls)


def test_job_log_reads_the_node_log(pve):
    lines = cluster.replication_job_log(1, "100-0", limit=50, db=None, current_user=USER)
    assert [l["t"] for l in lines] == ["2026-12-01 10:15:00 100-0: start replication job",
                                       "2026-12-01 10:15:03 100-0: end replication job"]
    assert ("GET", "nodes/pve1/replication/100-0/log", {"limit": 50}) in pve._calls


# ── per-VM routes (VM page → Replication tab) ───────────────────────────────

def test_vm_list_filters_by_guest(pve):
    jobs = vm_config.list_vm_replication(1, "pve1", 100, db=None, current_user=USER)
    assert [j["id"] for j in jobs] == ["100-0", "100-1"]
    assert vm_config.list_vm_replication(1, "pve1", 999, db=None, current_user=USER) == []
    pve._replies[("GET", "cluster/replication")] = pve_error("Unauthorized", 401)
    with pytest.raises(HTTPException) as e:
        vm_config.list_vm_replication(1, "pve1", 100, db=None, current_user=USER)
    assert e.value.status_code == 500


def test_vm_create_picks_the_next_free_index_and_builds_params(pve):
    req = vm_config.ReplicationCreate(target="pve2", schedule="*/5", rate=25.5, comment="nightly", disable=True)
    assert vm_config.create_vm_replication(1, "pve1", 100, req, db=None, current_user=USER) == \
        {"success": True, "id": "100-2"}
    assert writes(pve) == [("POST", "cluster/replication", {
        "id": "100-2", "type": "local", "target": "pve2", "schedule": "*/5",
        "rate": 25.5, "comment": "nightly", "disable": 1})]


def test_vm_create_first_job_uses_defaults_and_drops_zero_rate(pve):
    req = vm_config.ReplicationCreate(target="pve3", rate=0)
    assert vm_config.create_vm_replication(1, "pve1", 300, req, db=None, current_user=USER)["id"] == "300-0"
    assert writes(pve) == [("POST", "cluster/replication",
                            {"id": "300-0", "type": "local", "target": "pve3", "schedule": "*/15"})]


def test_vm_create_reuses_a_gap_in_job_numbers(pve):
    pve._replies[("GET", "cluster/replication")] = [{"id": "100-0", "guest": 100}, {"id": "100-2", "guest": 100}]
    req = vm_config.ReplicationCreate(target="pve3")
    assert vm_config.create_vm_replication(1, "pve1", 100, req, db=None, current_user=USER)["id"] == "100-1"


def test_vm_update_sends_only_given_fields_and_refuses_empty(pve):
    req = vm_config.ReplicationUpdate(schedule="*/30", disable=False, comment="")
    vm_config.update_vm_replication(1, "pve1", 100, "100-0", req, db=None, current_user=USER)
    assert writes(pve) == [("PUT", "cluster/replication/100-0", {"schedule": "*/30", "comment": "", "disable": 0})]
    with pytest.raises(HTTPException) as e:
        vm_config.update_vm_replication(1, "pve1", 100, "100-0", vm_config.ReplicationUpdate(),
                                        db=None, current_user=USER)
    assert e.value.status_code == 400
    assert len(writes(pve)) == 1


def test_vm_delete_and_run_now(pve):
    vm_config.delete_vm_replication(1, "pve1", 100, "100-1", db=None, current_user=USER)
    res = vm_config.run_vm_replication(1, "pve1", 100, "100-0", db=None, current_user=USER)
    assert res == {"success": True, "result": "UPID:pve1:0001:replicate:100-0:root@pam:"}
    assert writes(pve) == [("DELETE", "cluster/replication/100-1", {}),
                           ("POST", "nodes/pve1/replication/100-0/schedule_now", {})]


def test_vm_run_now_error_is_a_500(pve):
    pve._replies[("POST", "nodes/pve1/replication/100-0/schedule_now")] = pve_error("job is disabled")
    with pytest.raises(HTTPException) as e:
        vm_config.run_vm_replication(1, "pve1", 100, "100-0", db=None, current_user=USER)
    assert e.value.status_code == 500 and "disabled" in e.value.detail


# ── roles and routing ───────────────────────────────────────────────────────

def _dependency(fn):
    return inspect.signature(fn).parameters["current_user"].default.dependency


def test_reads_need_a_login_and_changes_need_an_operator():
    for fn in (cluster.list_replication, cluster.replication_job_log, vm_config.list_vm_replication):
        assert _dependency(fn) is get_current_user
    for fn in (cluster.create_replication, cluster.update_replication, cluster.delete_replication,
               cluster.force_replication, vm_config.create_vm_replication, vm_config.update_vm_replication,
               vm_config.delete_vm_replication, vm_config.run_vm_replication):
        assert _dependency(fn) is require_operator


def test_routes_are_mounted_where_the_frontend_calls_them():
    from app.main import app
    paths = app.openapi()["paths"]
    c, v = "/api/v1/cluster/{host_id}/replication", "/api/v1/pve-vm/{host_id}/{node}/{vmid}/replication"
    assert set(paths[c]) == {"get", "post"}
    assert set(paths[c + "/{job_id}"]) == {"put", "delete"}
    assert set(paths[c + "/{job_id}/schedule_now"]) == {"post"}
    assert set(paths[c + "/{job_id}/log"]) == {"get"}
    assert set(paths[v]) == {"get", "post"}
    assert set(paths[v + "/{job_id}"]) == {"put", "delete"}
    assert set(paths[v + "/{job_id}/run"]) == {"post"}


def test_an_unknown_host_is_a_404(monkeypatch):
    class _Q:
        def filter(self, *a):
            return self

        def first(self):
            return None
    db = types.SimpleNamespace(query=lambda model: _Q())
    with pytest.raises(HTTPException) as e:
        cluster.force_replication(77, "100-0", db=db, current_user=USER)
    assert e.value.status_code == 404

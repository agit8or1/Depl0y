"""Records of VMs that no longer exist in Proxmox are marked and then ignored."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.database import SessionLocal, engine
from app.models.database import Base
from app.models.database import (
    LLMDeployment, OSType, ProxmoxHost, User, UserRole, VirtualMachine, VMStatus,
)
from app.services import vm_reconcile
from app.services.vm_reconcile import reconcile_all, reconcile_host, stale_record_ids

NOW = datetime(2026, 12, 1, 12, 0, 0)
RUNNING, ERROR, CREATING = VMStatus.RUNNING, VMStatus.ERROR, VMStatus.CREATING


def rec(id, vmid, name, status=RUNNING, days_ago=100):
    return SimpleNamespace(id=id, vmid=vmid, name=name, status=status,
                           created_at=NOW - timedelta(days=days_ago))


# ── decision rules (cases taken from the production install) ────────────────

def test_records_of_deleted_vms_are_stale():
    assert stale_record_ids([rec(1, 500, "gone")], {113: "x"}, NOW) == {1}


def test_reused_vmid_keeps_only_the_record_with_the_live_name():
    records = [rec(111, 113, "llm", days_ago=270), rec(112, 113, "llm", days_ago=270),
               rec(114, 113, "llmtest", days_ago=270), rec(121, 113, "earthbornroots", days_ago=215)]
    assert stale_record_ids(records, {113: "earthbornroots"}, NOW) == {111, 112, 114}


def test_renamed_vm_keeps_its_newest_successful_record():
    # huduglue was renamed clientst0r in Proxmox; dozens of failed attempts share VMID 109
    records = [rec(7, 109, "xyz", days_ago=380), rec(8, 109, "zxzxz", ERROR, days_ago=380),
               rec(96, 109, "huduglue", days_ago=326), rec(150, 109, "retry", ERROR, days_ago=300)]
    assert stale_record_ids(records, {109: "clientst0r"}, NOW) == {7, 8, 150}


def test_one_record_per_vm_the_newest_that_did_not_fail():
    # mt0.agit8or.net: nine attempts under one name, the last one worked
    records = [rec(i, 115, "mt0.agit8or.net", ERROR, days_ago=200 - i) for i in range(79, 87)]
    records += [rec(88, 115, "mt0.agit8or.net", RUNNING, days_ago=100), rec(78, 115, "mt0.agit8or.net", days_ago=201)]
    assert stale_record_ids(records, {115: "MT0.agit8or.net"}, NOW) == set(range(78, 87))


def test_a_vm_created_after_the_record_proves_the_vmid_was_reused():
    # Office Unbound created northstar-demo-meet on VMID 131 a year after mailthreatzero.com
    records = [rec(92, 131, "mailthreatzero.com", days_ago=372)]
    ctimes = {131: NOW - timedelta(days=10)}
    assert stale_record_ids(records, {131: "northstar-demo-meet"}, NOW, ctimes) == {92}
    # an older creation time (a clone copies its source's) does not prove anything
    assert stale_record_ids(records, {131: "renamed"}, NOW, {131: NOW - timedelta(days=500)}) == set()


def test_ctime_is_only_needed_when_no_record_has_the_live_name():
    from app.services.vm_reconcile import vmids_needing_ctime
    records = [rec(1, 113, "earthbornroots"), rec(2, 113, "llm"), rec(3, 109, "huduglue"), rec(4, 7, "gone")]
    assert vmids_needing_ctime(records, {113: "earthbornroots", 109: "clientst0r"}) == {109}


def test_recent_deployments_in_progress_are_left_alone():
    records = [rec(1, 200, "new", CREATING, days_ago=0), rec(2, 201, "stuck", CREATING, days_ago=30)]
    assert stale_record_ids(records, {}, NOW) == {2}


def test_records_without_a_vmid_are_ignored():
    assert stale_record_ids([rec(1, None, "never-created", ERROR)], {}, NOW) == set()


# ── database: marking, clearing, consumers ──────────────────────────────────

@pytest.fixture
def db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    s.add(User(id=1, username="admin", email="a@example.invalid", hashed_password="x", role=UserRole.ADMIN))
    s.add(ProxmoxHost(id=1, name="cluster", hostname="pve.invalid", username="root@pam", is_active=True))
    s.flush()
    for vid, vmid, name, ip in ((110, 113, "llm", "192.0.2.86"), (121, 113, "earthbornroots", "192.0.2.10"),
                                (130, 999, "deleted", "192.0.2.99")):
        s.add(VirtualMachine(id=vid, vmid=vmid, name=name, hostname=name, proxmox_host_id=1, ip_address=ip,
                             os_type=OSType.UBUNTU, cpu_cores=1, memory=512, disk_size=8, username="u",
                             password="p", created_by=1, status=RUNNING,
                             created_at=NOW - timedelta(days=200 if vid == 110 else 100)))
    s.add(LLMDeployment(id=1, vm_id=110, engine="ollama", model="llama3.2:1b", ui_type="api-only", os_variant="ubuntu2404", created_by=1))
    s.commit()
    yield s
    s.close()


LIVE = {113: "earthbornroots"}


def _missing(db):
    db.expire_all()
    return {v.id for v in db.query(VirtualMachine).filter(VirtualMachine.missing_since.isnot(None))}


def test_reconcile_marks_and_later_clears(db):
    host = db.get(ProxmoxHost, 1)
    assert reconcile_host(db, host, LIVE, NOW) == {"marked": 2, "cleared": 0, "missing": 2}
    assert _missing(db) == {110, 130}
    # running again does not move the timestamp
    reconcile_host(db, host, LIVE, NOW + timedelta(hours=1))
    assert db.get(VirtualMachine, 130).missing_since == NOW
    # a VM that comes back (restored with its VMID and name) is found again
    assert reconcile_host(db, host, {**LIVE, 999: "deleted"}, NOW)["cleared"] == 1
    assert _missing(db) == {110}


def test_hosts_whose_vm_list_fails_are_not_touched(db, monkeypatch):
    def boom(host):
        raise ConnectionError("host down")
    monkeypatch.setattr(vm_reconcile, "_live_vms", boom)
    assert reconcile_all(db, NOW) == {}
    assert _missing(db) == set()


def test_scheduled_update_checks_skip_missing_vms(db, monkeypatch):
    from app.services import scheduler, updates
    reconcile_host(db, db.get(ProxmoxHost, 1), LIVE, NOW)
    checked = []

    class _Svc:
        def __init__(self, _db):
            pass

        def check_updates(self, vm_id):
            checked.append(vm_id)
            return None

    monkeypatch.setattr(updates, "UpdateService", _Svc)
    monkeypatch.setattr(scheduler, "_get_setting", lambda db_, key, default=None: "true")
    scheduler.run_auto_update_checks()
    assert checked == [121]


def test_llm_lookups_ignore_records_of_deleted_vms(db):
    from app.api import llm
    reconcile_host(db, db.get(ProxmoxHost, 1), LIVE, NOW)
    assert llm._current_vm_record(db, 1, 113).id == 121
    assert llm._current_vm_record(db, 1, 999) is None
    assert llm.list_llm_deployments(db=db, current_user=db.get(User, 1))[0]["status"] == "missing"
    dep = llm.list_llm_deployments(db=db, current_user=db.get(User, 1))[0]
    assert dep["access_url"] is None and dep["ip_address"] is None

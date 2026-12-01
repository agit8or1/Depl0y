"""Scheduled VM scans: run_auto_update_checks / run_auto_security_scans in
app.services.scheduler and the scan they call (UpdateService.scan_security), over a
simulated SSH layer, with results stored in vm_scan_cache."""
import json

import pytest

from app.models.database import SystemSettings, VirtualMachine, VmScanCache
from app.services import scheduler, updates
from app.services.updates import UpdateService
from tests.test_vm_os_updates import APT_LIST, FakeSSH, db  # noqa: F401  (db is a fixture)

UBU, ROCKY, CENTOS, NOIP = 10, 11, 12, 13          # rows created by the shared db fixture

SEC_LIST = """libssl3/jammy-updates,jammy-security 3.0.2-0ubuntu1.18 amd64 [upgradable from: 3.0.2-0ubuntu1.15]
openssl/jammy-updates,jammy-security 3.0.2-0ubuntu1.18 amd64 [upgradable from: 3.0.2-0ubuntu1.15]
tzdata/jammy-updates 2024a-0ubuntu0.22.04.1 all [upgradable from: 2024a-0ubuntu0.22.04]
"""
SS = """LISTEN 0 4096 0.0.0.0:22   0.0.0.0:* users:(("sshd",pid=812,fd=3))
LISTEN 0 511  0.0.0.0:80   0.0.0.0:* users:(("nginx",pid=990,fd=6))
"""
PIP = "requests   2.25.1 2.32.3 wheel\nurllib3    1.26.5 2.2.3  wheel\n"
NPM = "/usr/lib/node_modules/npm:npm@10.9.2:npm@10.2.4:npm@10.9.2:global\n"


def scan_replies(failed="3"):
    return {"apt list --upgradable": (SEC_LIST,), "ss -tlnp": (SS,), "Failed password": (failed,),
            "pip3 list": (PIP,), "npm outdated": (NPM,)}


@pytest.fixture
def fleet(db, monkeypatch):  # noqa: F811
    """SSH per IP: each address gets its own FakeSSH; addresses in `down` refuse to connect."""
    state = {"clients": {}, "down": set(), "connects": []}

    def connect(**kw):
        ip = kw["hostname"]
        state["connects"].append(ip)
        if ip in state["down"]:
            raise OSError("timed out")
        return state["clients"].setdefault(ip, FakeSSH(scan_replies()))

    monkeypatch.setattr(updates, "ssh_connect", connect)
    return state


def enable(db, **flags):  # noqa: F811
    for key, val in flags.items():
        db.add(SystemSettings(key=key, value=val))
    db.commit()


def cache(db, scan_type):  # noqa: F811
    db.expire_all()
    return {r.vm_id: r for r in db.query(VmScanCache).filter_by(scan_type=scan_type)}


# ── the scan itself ─────────────────────────────────────────────────────────

def test_security_scan_parses_every_section(db, fleet):  # noqa: F811
    res = UpdateService(db).scan_security(UBU)
    assert res["os_updates"] == {"total_upgradable": 3, "security_updates": 2,
                                 "security_packages": SEC_LIST.strip().splitlines()[:2]}
    assert len(res["open_ports"]) == 2 and "nginx" in res["open_ports"][1]
    assert res["failed_ssh_attempts"] == 3
    assert res["python_outdated"]["count"] == 2 and res["npm_outdated"]["count"] == 1
    assert res["severity"] == "warning" and res["scanned_at"]
    cmds = fleet["clients"]["192.0.2.10"].commands
    assert cmds[1] == "apt list --upgradable 2>/dev/null | tail -n +2"
    assert all(not c.startswith("sudo") for c in cmds)     # read-only scan, no sudo


@pytest.mark.parametrize("sec_lines, failed, severity", [
    ("", "0", "ok"), ("", "11", "warning"), ("", "101", "critical"),
    ("x/jammy-security 1 amd64\n" * 11, "0", "critical"),
])
def test_security_scan_severity(db, fleet, sec_lines, failed, severity):  # noqa: F811
    fleet["clients"]["192.0.2.10"] = FakeSSH({**scan_replies(failed), "apt list --upgradable": (sec_lines,)})
    assert UpdateService(db).scan_security(UBU)["severity"] == severity


def test_security_scan_tolerates_garbage_and_broken_commands(db, fleet):  # noqa: F811
    fleet["clients"]["192.0.2.10"] = FakeSSH({"Failed password": ("grep: /var/log/auth.log: Permission denied",),
                                              "ss -tlnp": OSError("channel closed")})
    res = UpdateService(db).scan_security(UBU)
    assert res["failed_ssh_attempts"] == 0 and res["open_ports"] == [] and res["severity"] == "ok"


def test_security_scan_errors(db, fleet):  # noqa: F811
    assert UpdateService(db).scan_security(9999) == {"error": "VM not found"}
    fleet["down"].add("192.0.2.10")
    assert "SSH connection failed" in UpdateService(db).scan_security(UBU)["error"]


# ── scheduled jobs ──────────────────────────────────────────────────────────

def test_nothing_runs_when_settings_are_off_or_missing(db, fleet):  # noqa: F811
    scheduler.run_auto_update_checks()
    scheduler.run_auto_security_scans()
    enable(db, auto_update_check_enabled="false", auto_security_scan_enabled="no")
    scheduler.run_auto_update_checks()
    scheduler.run_auto_security_scans()
    assert fleet["connects"] == [] and cache(db, "updates") == {} and cache(db, "security") == {}


def test_update_checks_store_results_for_every_vm_with_credentials(db, fleet):  # noqa: F811
    enable(db, auto_update_check_enabled="true")
    for ip in ("192.0.2.10", "192.0.2.11", "192.0.2.12"):
        fleet["clients"][ip] = FakeSSH({"apt list --upgradable": (APT_LIST,), "list updates": ("",)})
    scheduler.run_auto_update_checks()
    # the VM without an IP (13) is never contacted
    assert sorted(fleet["connects"]) == ["192.0.2.10", "192.0.2.11", "192.0.2.12"]
    rows = cache(db, "updates")
    assert set(rows) == {UBU, ROCKY, CENTOS}
    assert rows[UBU].severity == "warning" and rows[UBU].summary == "3 update(s) available"
    assert json.loads(rows[UBU].result_json)["updates_available"] == 3
    assert rows[ROCKY].severity == "ok" and rows[ROCKY].summary == "0 update(s) available"
    assert cache(db, "security") == {}


def test_one_unreachable_vm_does_not_stop_the_rest(db, fleet):  # noqa: F811
    enable(db, auto_update_check_enabled="true", auto_security_scan_enabled="true")
    fleet["down"].add("192.0.2.10")
    scheduler.run_auto_update_checks()
    scheduler.run_auto_security_scans()
    assert set(cache(db, "updates")) == {ROCKY, CENTOS}
    assert set(cache(db, "security")) == {ROCKY, CENTOS}


def test_one_vm_raising_does_not_stop_the_rest(db, fleet, monkeypatch):  # noqa: F811
    enable(db, auto_update_check_enabled="true")
    real = UpdateService.check_updates

    def flaky(self, vm_id, *a, **kw):
        if vm_id == ROCKY:
            raise RuntimeError("unexpected")
        return real(self, vm_id, *a, **kw)
    monkeypatch.setattr(UpdateService, "check_updates", flaky)
    scheduler.run_auto_update_checks()
    assert set(cache(db, "updates")) == {UBU, CENTOS}


def test_security_scans_store_and_then_update_in_place(db, fleet):  # noqa: F811
    enable(db, auto_security_scan_enabled="true")
    scheduler.run_auto_security_scans()
    row = cache(db, "security")[UBU]
    assert row.severity == "warning" and row.summary == "2 security updates, 3 failed SSH logins"
    assert json.loads(row.result_json)["open_ports"][0].startswith("LISTEN")
    first_at = row.scanned_at
    fleet["clients"]["192.0.2.10"] = FakeSSH(scan_replies(failed="250"))
    scheduler.run_auto_security_scans()
    db.expire_all()
    rows = db.query(VmScanCache).filter_by(vm_id=UBU, scan_type="security").all()
    assert len(rows) == 1                               # one row per VM and scan type
    assert rows[0].severity == "critical" and "250 failed SSH logins" in rows[0].summary
    assert rows[0].scanned_at >= first_at


def test_failed_scan_keeps_the_previous_result(db, fleet):  # noqa: F811
    enable(db, auto_security_scan_enabled="true")
    scheduler.run_auto_security_scans()
    before = cache(db, "security")[UBU].summary
    fleet["down"].add("192.0.2.10")
    scheduler.run_auto_security_scans()
    assert cache(db, "security")[UBU].summary == before


def test_vms_marked_missing_are_skipped(db, fleet):  # noqa: F811
    from datetime import datetime
    enable(db, auto_security_scan_enabled="true")
    db.get(VirtualMachine, UBU).missing_since = datetime(2026, 11, 30)
    db.commit()
    scheduler.run_auto_security_scans()
    assert "192.0.2.10" not in fleet["connects"] and UBU not in cache(db, "security")


# ── schedule registration ───────────────────────────────────────────────────

class _FakeScheduler:
    def __init__(self):
        self.jobs, self.removed, self.started = {}, [], False

    def add_job(self, fn, trigger, id, **kw):
        self.jobs[id] = (fn, trigger)

    def remove_job(self, job_id):
        self.removed.append(job_id)
        self.jobs.pop(job_id, None)

    def start(self):
        self.started = True


def test_jobs_are_registered_at_the_configured_intervals(monkeypatch):
    fake = _FakeScheduler()
    monkeypatch.setattr(scheduler, "_scheduler", fake)
    monkeypatch.setattr(scheduler, "_started", False)
    monkeypatch.setattr(scheduler, "_restore_bmc_cache", lambda: None)
    monkeypatch.setattr(scheduler, "_get_bmc_poll_minutes", lambda: 2)
    monkeypatch.setattr(scheduler, "_get_influxdb_interval_seconds", lambda: 60)
    scheduler.start_scheduler(update_hours=6, scan_hours=12)
    assert fake.started
    fn, trig = fake.jobs["auto_update_checks"]
    assert fn is scheduler.run_auto_update_checks and trig.interval.total_seconds() == 6 * 3600
    fn, trig = fake.jobs["auto_security_scans"]
    assert fn is scheduler.run_auto_security_scans and trig.interval.total_seconds() == 12 * 3600
    scheduler.reschedule(48, 1)
    assert fake.removed == ["auto_update_checks", "auto_security_scans"]
    assert fake.jobs["auto_update_checks"][1].interval.total_seconds() == 48 * 3600
    assert fake.jobs["auto_security_scans"][1].interval.total_seconds() == 3600

"""Time sync (app.services.time_sync + app.api.time_sync): clock/NTP probes over SSH,
the Proxmox API and Redfish, fix / fix-all, and the hourly drift alert job — all simulated."""
import asyncio
import inspect
from datetime import datetime, timezone

import errno
import os
import subprocess

import pytest
import requests
from fastapi import HTTPException

import app.models.alert_models  # noqa: F401  (registers alert tables)
from app.core.database import SessionLocal, engine
from app.core.security import encrypt_data
from app.models.alert_models import AlertEvent
from app.models.database import (
    Base, PBSServer, ProxmoxHost, ProxmoxNode, StandaloneBMC, SystemSettings, User, UserRole,
)
from app.services import hazfs, host_ssh, idrac, scheduler, ssh_hw
from app.services import time_sync as ts
from app.services.alert_engine import alert_engine
from app.services.time_sync import TimeTarget
from tests.test_ha_failover import FakePVE
from tests.test_vm_os_updates import FakeSSH

NOW = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc).timestamp()

TIMEDATECTL_SYNCED = """               Local time: Tue 2026-12-01 07:00:00 EST
           Universal time: Tue 2026-12-01 12:00:00 UTC
                 RTC time: Tue 2026-12-01 12:00:00
                Time zone: America/New_York (EST, -0500)
System clock synchronized: yes
              NTP service: active
          RTC in local TZ: no
"""
TIMEDATECTL_OFF = """                Time zone: Etc/UTC (UTC, +0000)
System clock synchronized: no
              NTP service: inactive
"""
TIMEDATECTL_NOT_YET_SYNCED = """                Time zone: Etc/UTC (UTC, +0000)
System clock synchronized: no
              NTP service: active
"""
TIMEDATECTL_OLD = """      Local time: Tue 2026-12-01 12:00:00 UTC
       Time zone: Europe/Berlin (CET, +0100)
     NTP enabled: yes
NTP synchronized: no
"""
CHRONY_SOURCES = """MS Name/IP address         Stratum Poll Reach LastRx Last sample
===============================================================================
^* ntp1.example.net              2   6   377    34   +120us[ +180us] +/-   12ms
^+ 192.0.2.123                   2   6   377    35   -210us[ -150us] +/-   18ms
^? error: unrecognized         0   6     0     -     +0ns[   +0ns] +/-    0ns
"""


def linux_ssh(epoch, tdctl=TIMEDATECTL_SYNCED, sources=CHRONY_SOURCES, conf="", timesyncd=""):
    return FakeSSH({"date +%s": (str(int(epoch)),),
                    "date -u": (datetime.fromtimestamp(int(epoch), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),),
                    "timedatectl status": (tdctl,), "chronyc sources": (sources,),
                    "chronyc tracking": ("Reference ID    : C0000201 (ntp1.example.net)\n",),
                    "chrony.conf": (conf,), "timesyncd.conf": (timesyncd,)})



def node_probe(epoch, tdctl=TIMEDATECTL_SYNCED, sources=CHRONY_SOURCES):
    """What _node_collect_time's script prints on a Linux node."""
    sections = {"epoch": str(int(epoch)),
                "iso": datetime.fromtimestamp(int(epoch), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "tdctl": tdctl, "chrony_sources": sources, "chrony_tracking": "", "chrony_conf_servers": "",
                "timesyncd_servers": ""}
    return "".join(f"{ts._PROBE_MARK}{k}\n{v}\n" for k, v in sections.items())


def _redfish_http_error(status, message_id, message):
    """A requests.HTTPError carrying a Redfish error body, as a BMC returns it."""
    resp = requests.Response()
    resp.status_code = status
    resp.reason = "Bad Request"
    resp._content = (b'{"error": {"code": "Base.1.12.GeneralError", "message": "A general error has occurred.", '
                     b'"@Message.ExtendedInfo": [{"MessageId": "' + message_id.encode() +
                     b'", "Message": "' + message.encode() + b'"}]}}')
    return requests.HTTPError(f"{status} Client Error", response=resp)


@pytest.fixture
def ssh(monkeypatch):
    """get_ssh_client(host, user, pw, port) -> the FakeSSH registered for that host."""
    state = {"clients": {}, "connects": []}

    def get(hostname, username, password, port=22):
        state["connects"].append((hostname, username, password))
        c = state["clients"].get(hostname)
        if c is None:
            raise OSError(errno.EHOSTUNREACH, "No route to host")
        return c
    monkeypatch.setattr(ssh_hw, "get_ssh_client", get)
    return state


@pytest.fixture
def node_ssh(monkeypatch):
    """hazfs.run_on_node(ip, command, ...) -> the reply registered for that ip (str, callable or exception)."""
    state = {"replies": {}, "calls": []}

    def run(ip, command, stdin=None, timeout=120, jump=None, once=False):
        state["calls"].append({"ip": ip, "command": command, "stdin": stdin, "jump": jump, "once": once})
        r = state["replies"].get(ip)
        if r is None:
            raise RuntimeError("ssh: connect to host port 22: No route to host")
        if isinstance(r, Exception):
            raise r
        return r(command, stdin) if callable(r) else r
    monkeypatch.setattr(hazfs, "run_on_node", run)
    return state


@pytest.fixture(autouse=True)
def fresh_route_caches(monkeypatch):
    monkeypatch.setattr(ts, "_route_cache", {}, raising=False)
    monkeypatch.setattr(host_ssh, "_cache", {})


class FakeRedfish:
    replies = {}          # path -> dict or Exception
    instances = []

    def __init__(self, hostname, username, password, port, bmc_type, timeout):
        self.args = dict(hostname=hostname, username=username, password=password, port=port, bmc_type=bmc_type)
        self.paths = idrac._PATHS[bmc_type]
        self.patches = []
        FakeRedfish.instances.append(self)

    def _get(self, path):
        r = self.replies.get((self.args["hostname"], path))
        if isinstance(r, Exception) or r is None:
            raise r or RuntimeError(f"404 {path}")
        return r

    def _patch(self, path, body):
        r = self.replies.get((self.args["hostname"], "PATCH " + path))
        if isinstance(r, Exception):
            raise r
        self.patches.append((path, body))


@pytest.fixture
def redfish(monkeypatch):
    FakeRedfish.replies, FakeRedfish.instances = {}, []
    monkeypatch.setattr(idrac, "RedfishClient", FakeRedfish)
    return FakeRedfish


@pytest.fixture
def pve(monkeypatch):
    fake = FakePVE(replies={("GET", "nodes/pve1/time"): {"time": int(NOW) + 2, "timezone": "Europe/London",
                                                          "localtime": int(NOW) + 2},
                            ("GET", "cluster/status"): [
                                {"type": "cluster", "name": "lab"},
                                {"type": "node", "name": "pve1", "ip": "192.0.2.51", "online": 1, "local": 1},
                                {"type": "node", "name": "pve2", "ip": "192.0.2.52", "online": 1}]})

    class _Svc:
        def __init__(self, host):
            self.proxmox = fake
    import app.services.proxmox as proxmox_mod
    monkeypatch.setattr(proxmox_mod, "ProxmoxService", _Svc)
    return fake


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    monkeypatch.setattr(ts, "_now_epoch", lambda: NOW)


@pytest.fixture
def db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    s.add(User(id=1, username="admin", email="a@example.invalid", hashed_password="x", role=UserRole.ADMIN))
    s.add(ProxmoxHost(id=1, name="cluster", hostname="pve.invalid", username="root@pam", is_active=True))
    s.flush()
    s.add(ProxmoxNode(id=1, host_id=1, node_name="pve1", idrac_hostname="192.0.2.21", idrac_username="root",
                      idrac_password=encrypt_data("os-pw"), idrac_use_ssh=True))
    s.add(ProxmoxNode(id=2, host_id=1, node_name="pve2"))     # no SSH, no BMC
    s.add(PBSServer(id=1, name="pbs1", hostname="192.0.2.8", port=8007, username="root@pam",
                    password=encrypt_data("pbs-pw"), is_active=True,
                    idrac_hostname="192.0.2.14", idrac_username="root", idrac_password=encrypt_data("bmc-pw"),
                    idrac_type="idrac"))
    s.add(StandaloneBMC(id=1, name="fw-ilo", idrac_hostname="192.0.2.30", idrac_port=443, idrac_username="admin",
                        idrac_password=encrypt_data("ilo-pw"), idrac_type="ilo", is_active=True))
    s.commit()
    yield s
    s.close()


# ── parsing ─────────────────────────────────────────────────────────────────

def test_parse_timedatectl_variants():
    assert ts._parse_timedatectl(TIMEDATECTL_SYNCED) == {
        "ntp_enabled": True, "ntp_active": True, "timezone": "America/New_York"}
    assert ts._parse_timedatectl(TIMEDATECTL_OFF) == {"ntp_enabled": False, "ntp_active": False, "timezone": "Etc/UTC"}
    old = ts._parse_timedatectl(TIMEDATECTL_OLD)
    assert old["ntp_enabled"] is True and old["timezone"] == "Europe/Berlin"   # "synchronized: no" doesn't undo it


def test_parse_chrony_ignores_headers_and_cli_errors():
    assert ts._parse_chrony_sources(CHRONY_SOURCES) == ["ntp1.example.net", "192.0.2.123"]
    assert ts._parse_chronyc_tracking("Reference ID    : C0000201 (ntp1.example.net)\n") == "ntp1.example.net"


# ── SSH probe ───────────────────────────────────────────────────────────────

def test_ssh_probe_reads_clock_ntp_and_servers(ssh):
    ssh["clients"]["h"] = linux_ssh(NOW - 7)
    res = ts._ssh_collect_host_time("h", "root", "pw")
    assert res == {"reported_iso": "2026-12-01T11:59:53+00:00", "reported_epoch": int(NOW) - 7,
                   "ntp_enabled": True, "ntp_servers": ["ntp1.example.net", "192.0.2.123"],
                   "timezone": "America/New_York"}
    assert ssh["clients"]["h"].closed


def test_ssh_probe_falls_back_to_config_files(ssh):
    ssh["clients"]["a"] = linux_ssh(NOW, sources="", conf="2.debian.pool.ntp.org\nntp.lan\n")
    assert ts._ssh_collect_host_time("a", "root", "pw")["ntp_servers"] == ["2.debian.pool.ntp.org", "ntp.lan"]
    ssh["clients"]["b"] = linux_ssh(NOW, sources="", timesyncd="time.cloudflare.com time.google.com")
    assert ts._ssh_collect_host_time("b", "root", "pw")["ntp_servers"] == ["time.cloudflare.com", "time.google.com"]


def test_ssh_probe_ntp_off_and_ntp_on_but_not_yet_synced(ssh):
    ssh["clients"]["off"] = linux_ssh(NOW, tdctl=TIMEDATECTL_OFF)
    assert ts._ssh_collect_host_time("off", "root", "pw")["ntp_enabled"] is False
    ssh["clients"]["on"] = linux_ssh(NOW, tdctl=TIMEDATECTL_NOT_YET_SYNCED)
    assert ts._ssh_collect_host_time("on", "root", "pw")["ntp_enabled"] is True


def test_ssh_probe_of_an_idrac_cli_is_not_a_linux_shell(ssh):
    ssh["clients"]["bmc"] = FakeSSH({"date": ("COMMAND NOT RECOGNIZED",), "timedatectl": ("ERROR: invalid",)})
    res = ts._ssh_collect_host_time("bmc", "root", "pw")
    assert res["not_unix_shell"] is True and res["ntp_enabled"] is None


# ── per-target collectors ───────────────────────────────────────────────────

def test_pve_node_reads_ntp_state_from_the_node_os_not_the_bmc(db, ssh, node_ssh, pve):
    # Node 1 has a BMC with "SSH" ticked: that address must not be used for the OS probe.
    node_ssh["replies"]["192.0.2.51"] = node_probe(NOW + 400, tdctl=TIMEDATECTL_OFF)
    t = ts._collect_pve_node(db, db.get(ProxmoxNode, 1), db.get(ProxmoxHost, 1))
    assert ("GET", "nodes/pve1/time", {}) in pve._calls
    assert t.drift_seconds == 2.0                         # API clock wins over the SSH one
    assert t.reported_time_utc == "2026-12-01T12:00:02+00:00" and t.timezone == "Europe/London"
    assert t.ntp_enabled is False and t.ntp_servers == ["ntp1.example.net", "192.0.2.123"]
    assert t.error is None and t.ntp_note is None and t.address == "192.0.2.51"
    assert ssh["connects"] == []                          # no password SSH, and nothing to the BMC
    [call] = node_ssh["calls"]
    assert call["ip"] == "192.0.2.51" and call["jump"] == "192.0.2.51" and call["command"] == "sh -s"
    assert "192.0.2.21" not in str(node_ssh["calls"])


def test_pve_node_without_a_bmc_still_gets_ntp_state(db, ssh, node_ssh, pve):
    pve._replies[("GET", "nodes/pve2/time")] = {"time": int(NOW) - 30}
    node_ssh["replies"]["192.0.2.52"] = node_probe(NOW - 30)
    t = ts._collect_pve_node(db, db.get(ProxmoxNode, 2), db.get(ProxmoxHost, 1))
    assert t.drift_seconds == -30.0 and t.ntp_enabled is True and t.address == "192.0.2.52"
    assert node_ssh["calls"][0]["jump"] == "192.0.2.51"   # the node serving the API


def test_pve_node_ssh_failure_keeps_error_empty_so_drift_alerts_can_resolve(db, node_ssh, pve):
    pve._replies[("GET", "nodes/pve2/time")] = {"time": int(NOW) - 30}
    node_ssh["replies"]["192.0.2.52"] = RuntimeError("root@192.0.2.52: Permission denied (publickey).")
    t = ts._collect_pve_node(db, db.get(ProxmoxNode, 2), db.get(ProxmoxHost, 1))
    assert t.drift_seconds == -30.0 and t.ntp_enabled is None and t.error is None
    assert t.ntp_note == "Could not read NTP state over SSH: depl0y's SSH key was not accepted for root on the node"


def test_pve_node_api_failure_falls_back_to_the_ssh_clock(db, node_ssh, pve):
    t = ts._collect_pve_node(db, db.get(ProxmoxNode, 1), db.get(ProxmoxHost, 1))   # warms the route cache
    pve._replies[("GET", "nodes/pve1/time")] = RuntimeError("595 Errors during connection establishment")
    pve._replies[("GET", "cluster/status")] = RuntimeError("595 Errors during connection establishment")
    ts._route_cache[1] = (0, ts._route_cache[1][1])                                # expired, API now down
    node_ssh["replies"]["192.0.2.51"] = node_probe(NOW + 900)
    t = ts._collect_pve_node(db, db.get(ProxmoxNode, 1), db.get(ProxmoxHost, 1))
    assert t.drift_seconds == 900.0 and t.error is None and t.address == "192.0.2.51"


def test_pve_node_with_nothing_readable_reports_both_failures(db, node_ssh, pve):
    pve._replies[("GET", "nodes/pve1/time")] = RuntimeError("595 Errors during connection establishment")
    pve._replies[("GET", "cluster/status")] = RuntimeError("595 Errors during connection establishment")
    t = ts._collect_pve_node(db, db.get(ProxmoxNode, 1), db.get(ProxmoxHost, 1))
    assert t.error.startswith("Proxmox API time query failed") and "Could not read NTP state" in t.error
    assert node_ssh["calls"] == []


def test_pbs_strips_realm_and_reports_ssh_failure(db, ssh):
    ssh["clients"]["192.0.2.8"] = linux_ssh(NOW - 5)
    t = ts._collect_pbs(db.get(PBSServer, 1))
    assert ssh["connects"] == [("192.0.2.8", "root", "pbs-pw")] and t.drift_seconds == -5.0
    del ssh["clients"]["192.0.2.8"]
    t = ts._collect_pbs(db.get(PBSServer, 1))
    assert t.error.startswith("SSH probe failed") and t.drift_seconds is None


def test_idrac_redfish_clock_and_ntp_attributes(redfish):
    mgr = "/redfish/v1/Managers/iDRAC.Embedded.1"
    redfish.replies = {
        ("bmc", mgr): {"DateTime": "2026-12-01T07:01:00-05:00", "DateTimeLocalOffset": "-05:00"},
        ("bmc", mgr + "/Attributes"): {"Attributes": {"NTPConfigGroup.1.NTPEnable": "Disabled",
                                                      "NTPConfigGroup.1.NTP1": "ntp.lan",
                                                      "NTPConfigGroup.1.NTP2": "", "NTPConfigGroup.1.NTP3": None}},
    }
    t = ts._collect_bmc("bmc_node", 1, "pve1 iDRAC", "bmc", "root", encrypt_data("pw"), 443, "idrac")
    assert t.drift_seconds == 60.0 and t.reported_time_utc == "2026-12-01T12:01:00+00:00"
    assert t.timezone == "-05:00" and t.ntp_enabled is False and t.ntp_servers == ["ntp.lan"]
    assert redfish.instances[0].args["password"] == "pw"


def test_ilo_reads_ntp_servers_from_datetime(redfish):
    redfish.replies = {("ilo", "/redfish/v1/Managers/1"): {"DateTime": "2026-12-01T11:50:00Z"},
                       ("ilo", "/redfish/v1/Managers/1/DateTime"): {"NTPServers": ["10.0.0.1", ""]}}
    t = ts._collect_bmc("bmc_standalone", 1, "fw-ilo", "ilo", "admin", encrypt_data("pw"), 443, "ilo")
    assert t.drift_seconds == -600.0 and t.ntp_enabled is True and t.ntp_servers == ["10.0.0.1"]


def test_bmc_without_credentials_or_unreachable(redfish):
    t = ts._collect_bmc("bmc_node", 1, "x", "bmc", "", "", 443, "idrac")
    assert t.error == "BMC credentials not configured" and redfish.instances == []
    t = ts._collect_bmc("bmc_node", 1, "x", "bmc", "root", encrypt_data("pw"), 443, "idrac")
    assert t.error.startswith("Manager endpoint read failed") and t.drift_seconds is None


def test_collect_all_covers_every_target_kind(db, ssh, node_ssh, pve, redfish):
    ssh["clients"]["192.0.2.8"] = linux_ssh(NOW)
    node_ssh["replies"]["192.0.2.51"] = node_ssh["replies"]["192.0.2.52"] = node_probe(NOW)
    pve._replies[("GET", "nodes/pve2/time")] = {"time": int(NOW)}
    kinds = sorted((t.kind, t.id) for t in ts.collect_all(db))
    assert kinds == [("bmc_node", 1), ("bmc_pbs", 1), ("bmc_standalone", 1), ("pbs", 1),
                     ("pve_node", 1), ("pve_node", 2)]
    # /cluster/status is read per host, not per node (route cache + ssh_address's own cache)
    assert sum(1 for c in pve._calls if c[1] == "cluster/status") <= 2
    assert ssh["connects"] == [("192.0.2.8", "root", "pbs-pw")]    # the only password SSH is PBS


# ── fix ─────────────────────────────────────────────────────────────────────

def _step(command):
    """The fix step inside the "( step ) 2>&1; echo rc" wrapper."""
    assert command.startswith("( ") and command.endswith(f' ) 2>&1; echo "{ts._RC_MARK}$?"')
    return command[2:-len(f' ) 2>&1; echo "{ts._RC_MARK}$?"')]


def test_fix_pve_node_runs_on_the_node_os_once_with_a_sanitised_override(db, ssh, node_ssh, pve):
    node_ssh["replies"]["192.0.2.51"] = lambda command, stdin: f"done\n{ts._RC_MARK}0\n"
    res = ts.fix_target(db, "pve_node", 1, ntp_server="ntp.lan; rm -rf /")
    assert res["status"] == "ok" and res["target"] == "pve1" and res["error"] is None
    assert ssh["connects"] == []                                     # not the BMC, no password
    calls = node_ssh["calls"]
    assert {c["ip"] for c in calls} == {"192.0.2.51"} and all(c["once"] for c in calls)
    steps = [_step(c["command"]) for c in calls]
    assert steps[0] == "timedatectl set-ntp true"
    assert steps[1].startswith("systemctl restart chrony")
    assert "echo 'server ntp.lanrm-rf iburst' > /etc/chrony/conf.d/depl0y-ntp.conf" in steps[2]
    assert not any(";" in st or "rm -rf" in st for st in steps)
    assert steps[-1] == "chronyc -a makestep 2>/dev/null || true"
    assert res["actions"][0] == "timedatectl set-ntp true (rc=0): done" and len(res["actions"]) == 4


def test_fix_with_the_default_server_writes_no_override(db, ssh):
    client = ssh["clients"]["192.0.2.8"] = FakeSSH()
    res = ts.fix_target(db, "pbs", 1)
    assert res["status"] == "ok" and ssh["connects"] == [("192.0.2.8", "root", "pbs-pw")]
    assert len(client.commands) == 3 and not any("depl0y-ntp.conf" in c for c in client.commands)


def test_fix_idrac_and_ilo_patch_redfish(db, redfish):
    res = ts.fix_target(db, "bmc_pbs", 1, ntp_server="ntp.lan")
    assert res["status"] == "ok" and res["target"] == "pbs1 iDRAC"
    assert redfish.instances[0].patches == [("/redfish/v1/Managers/iDRAC.Embedded.1/Attributes", {
        "Attributes": {"NTPConfigGroup.1.NTPEnable": "Enabled", "NTPConfigGroup.1.NTP1": "ntp.lan"}})]
    res = ts.fix_target(db, "bmc_standalone", 1, ntp_server="ntp.lan")
    assert res["status"] == "ok"
    assert redfish.instances[1].patches == [("/redfish/v1/Managers/1/DateTime", {"StaticNTPServers": ["ntp.lan", ""]})]


@pytest.mark.parametrize("kind, tid, message", [
    ("pve_node", 99, "PVE node not found"),
    ("bmc_node", 2, "BMC node not found"), ("pbs", 42, "PBS server not found"),
    ("bmc_standalone", 9, "Standalone BMC not found"), ("router", 1, "Unknown target kind"),
])
def test_fix_refusals(db, ssh, redfish, kind, tid, message):
    res = ts.fix_target(db, kind, tid)
    assert res["status"] == "error" and message in res["error"]
    assert ssh["connects"] == [] and redfish.instances == []


def test_fix_pve_node_refuses_unknown_or_offline_nodes(db, node_ssh, pve):
    pve._replies[("GET", "cluster/status")] = [
        {"type": "node", "name": "pve1", "ip": "192.0.2.51", "online": 0, "local": 1}]
    res = ts.fix_target(db, "pve_node", 1)
    assert res["status"] == "error" and "is offline" in res["error"]
    ts._route_cache.clear()
    assert "not part of this Proxmox host's cluster" in ts.fix_target(db, "pve_node", 2)["error"]
    assert node_ssh["calls"] == []


def test_fix_reports_ssh_and_redfish_failures(db, ssh, node_ssh, pve, redfish):
    res = ts.fix_target(db, "pve_node", 1)
    assert res["status"] == "error" and "No route to host" in res["error"]
    assert len(node_ssh["calls"]) == 1                                # stops at the first step
    redfish.replies = {("192.0.2.14", "PATCH /redfish/v1/Managers/iDRAC.Embedded.1/Attributes"):
                       _redfish_http_error(400, "IDRAC.2.8.SYS011",
                                           "Pending configuration values are already committed.")}
    res = ts.fix_target(db, "bmc_pbs", 1)
    assert res["status"] == "error" and "SYS011" in res["error"]


# ── API: fix and fix-all ────────────────────────────────────────────────────

def _t(kind, id, drift=None, ntp=None, label=None, error=None):
    return TimeTarget(kind=kind, id=id, label=label or f"{kind}-{id}", address="x", drift_seconds=drift,
                      ntp_enabled=ntp, error=error, reported_time_utc=None if error else "t")


@pytest.fixture
def api(db, monkeypatch):
    from app.api import time_sync as api
    calls = []

    def fake_fix(db_, kind, tid, ntp_server=None):
        calls.append((kind, tid, ntp_server))
        ok = not (kind == "bmc_node" and tid == 7)
        return {"kind": kind, "id": tid, "status": "ok" if ok else "error", "error": None if ok else "boom"}
    monkeypatch.setattr(api.time_sync_service, "fix_target", fake_fix)
    monkeypatch.setattr(api.time_sync_service, "collect_all", lambda db_: [
        _t("pve_node", 1, drift=2.0, ntp=True), _t("pve_node", 2, drift=-400.0, ntp=True),
        _t("pbs", 1, drift=1.0, ntp=False), _t("bmc_node", 7, drift=4000.0),
        _t("bmc_standalone", 1, error="Redfish connect failed"),
    ])
    api._invalidate_cache()
    monkeypatch.setattr(api, "calls", calls, raising=False)
    yield api
    api._invalidate_cache()


def test_fix_all_fixes_only_drifting_or_ntp_off_targets(db, api):
    db.add(SystemSettings(key="time_sync.ntp_server", value="ntp.lan"))
    db.commit()
    res = asyncio.run(api.fix_all(api.FixAllRequest(), current_user=None, db=db))
    assert api.calls == [("pve_node", 2, "ntp.lan"), ("pbs", 1, "ntp.lan"), ("bmc_node", 7, "ntp.lan")]
    assert res["status"] == "partial" and res["considered"] == 5
    assert res["attempted"] == 3 and res["succeeded"] == 2 and res["drift_threshold_seconds"] == 300


def test_fix_all_threshold_override_and_noop(db, api, monkeypatch):
    res = asyncio.run(api.fix_all(api.FixAllRequest(max_drift_seconds=5000, ntp_server="time.lan"),
                                  current_user=None, db=db))
    assert api.calls == [("pbs", 1, "time.lan")] and res["status"] == "ok"
    monkeypatch.setattr(api.time_sync_service, "collect_all", lambda db_: [_t("pve_node", 1, drift=0.5, ntp=True)])
    res = asyncio.run(api.fix_all(api.FixAllRequest(), current_user=None, db=db))
    assert res["status"] == "noop" and res["attempted"] == 0


def test_fix_requires_targets_and_reports_per_target(db, api):
    with pytest.raises(HTTPException) as e:
        asyncio.run(api.fix_targets(api.FixRequest(targets=[]), current_user=None, db=db))
    assert e.value.status_code == 400
    req = api.FixRequest(targets=[{"kind": "pbs", "id": 1}, {"kind": "bmc_node", "id": 7}])
    res = asyncio.run(api.fix_targets(req, current_user=None, db=db))
    assert res["status"] == "partial" and res["ntp_server"] == "pool.ntp.org"
    assert [r["status"] for r in res["results"]] == ["ok", "error"]


def test_status_summary_counts(db, api):
    res = asyncio.run(api.get_status(refresh=True, current_user=db.get(User, 1), db=db))
    assert res["summary"] == {"total": 5, "ok": 2, "drifting": 2, "unreachable": 1,
                              "ntp_enabled_count": 2, "ntp_disabled_count": 1, "ntp_unknown_count": 1}


def test_time_sync_roles():
    from app.api import time_sync as api
    from app.api.auth import require_admin, require_operator

    def dep(fn):
        return inspect.signature(fn).parameters["current_user"].default.dependency
    assert dep(api.get_status) is require_operator
    for fn in (api.fix_targets, api.fix_all, api.get_settings, api.update_settings):
        assert dep(fn) is require_admin


# ── hourly drift alerts ─────────────────────────────────────────────────────

@pytest.fixture
def alerts(monkeypatch):
    fired, resolved = [], []
    monkeypatch.setattr(alert_engine, "_alert_states", {})
    monkeypatch.setattr(alert_engine, "_dispatch_alert_fired", lambda *a, **k: fired.append(a))
    monkeypatch.setattr(alert_engine, "dispatch_alert_resolved", lambda key, *a, **k: resolved.append(key))
    return fired, resolved


def _open(db):
    db.expire_all()
    return {e.rule_key: e for e in db.query(AlertEvent).filter(AlertEvent.acknowledged == False)}  # noqa: E712


def test_drift_check_fires_alerts_by_severity(db, alerts, monkeypatch):
    monkeypatch.setattr(ts, "collect_all", lambda db_: [
        _t("pve_node", 1, drift=2.0, ntp=True), _t("pve_node", 2, drift=-400.0, ntp=True, label="pve2"),
        _t("pbs", 1, drift=1.0, ntp=False, label="pbs1"), _t("bmc_node", 7, drift=4000.0, label="r740"),
    ])
    summary = ts.check_drift_and_alert(db)
    assert summary == {"total": 4, "drifting": 2, "ntp_off": 1, "alerts": 3, "resolved": 0}
    ev = _open(db)
    assert set(ev) == {"time_sync:pve_node:2", "time_sync:pbs:1", "time_sync:bmc_node:7"}
    assert ev["time_sync:pve_node:2"].severity == "warning" and ev["time_sync:pve_node:2"].title == "Time drift on pve2"
    assert "Drift: -400.0s (threshold 300s)" in ev["time_sync:pve_node:2"].message
    assert ev["time_sync:pbs:1"].title == "NTP disabled on pbs1" and ev["time_sync:pbs:1"].severity == "warning"
    assert ev["time_sync:bmc_node:7"].severity == "critical"
    # the next hour does not duplicate open alerts
    alert_engine._alert_states.clear()
    ts.check_drift_and_alert(db)
    assert db.query(AlertEvent).count() == 3


def test_drift_threshold_comes_from_settings(db, alerts, monkeypatch):
    db.add(SystemSettings(key="time_sync.drift_threshold_seconds", value="500"))
    db.commit()
    monkeypatch.setattr(ts, "collect_all", lambda db_: [_t("pve_node", 2, drift=-400.0, ntp=True)])
    assert ts.check_drift_and_alert(db)["alerts"] == 0


def test_recovery_resolves_but_unknown_readings_do_not(db, alerts, monkeypatch):
    fired, resolved = alerts
    monkeypatch.setattr(ts, "collect_all", lambda db_: [
        _t("pve_node", 2, drift=-400.0, ntp=True), _t("pbs", 1, drift=1.0, ntp=False)])
    ts.check_drift_and_alert(db)
    # pve2 is unreachable this hour, PBS NTP state is unknown: both stay open
    monkeypatch.setattr(ts, "collect_all", lambda db_: [
        _t("pve_node", 2, error="SSH probe failed"), _t("pbs", 1, drift=1.0, ntp=None)])
    assert ts.check_drift_and_alert(db)["resolved"] == 0
    assert set(_open(db)) == {"time_sync:pve_node:2", "time_sync:pbs:1"}
    # good readings: both resolve and alert.resolved is dispatched once per rule
    monkeypatch.setattr(ts, "collect_all", lambda db_: [
        _t("pve_node", 2, drift=3.0, ntp=None), _t("pbs", 1, drift=1.0, ntp=True)])
    assert ts.check_drift_and_alert(db)["resolved"] == 2
    assert _open(db) == {} and sorted(resolved) == ["time_sync:pbs:1", "time_sync:pve_node:2"]


def test_hourly_job_is_registered_and_never_raises(monkeypatch):
    from tests.test_vm_scans import _FakeScheduler
    fake = _FakeScheduler()
    monkeypatch.setattr(scheduler, "_scheduler", fake)
    monkeypatch.setattr(scheduler, "_started", False)
    monkeypatch.setattr(scheduler, "_restore_bmc_cache", lambda: None)
    monkeypatch.setattr(scheduler, "_get_bmc_poll_minutes", lambda: 2)
    monkeypatch.setattr(scheduler, "_get_influxdb_interval_seconds", lambda: 60)
    scheduler.start_scheduler()
    fn, trig = fake.jobs["time_sync_drift_check"]
    assert fn is scheduler.run_time_sync_drift_check and trig.interval.total_seconds() == 3600

    def boom(db_):
        raise RuntimeError("db locked")
    monkeypatch.setattr(ts, "check_drift_and_alert", boom)
    scheduler.run_time_sync_drift_check()      # logs, does not raise


# ── PVE node OS SSH: failure reasons and real shell execution ───────────────

@pytest.mark.parametrize("exc, phrase", [
    (RuntimeError("root@192.0.2.52: Permission denied (publickey)."), "SSH key was not accepted for root"),
    (RuntimeError("ssh: connect to host 192.0.2.52 port 22: Connection timed out"), "connection timed out"),
    (RuntimeError("Host key verification failed."), "host key could not be verified"),
    (RuntimeError("bash: /secret/path: some internal detail"), "SSH failed"),
    (subprocess.TimeoutExpired(["ssh"], 60), "timed out"),
])
def test_ssh_failure_reasons_are_fixed_phrases(exc, phrase):
    reason = ts._ssh_failure(exc)
    assert phrase in reason
    assert "192.0.2.52" not in reason and "/secret/path" not in reason


def test_ssh_failure_reports_unapproved_host_keys():
    from app.services.ssh_trust import HostKeyChangedError, HostKeyError
    assert "changed" in ts._ssh_failure(HostKeyChangedError("x", "192.0.2.5", 22, "SHA256:x"))
    assert "not approved" in ts._ssh_failure(HostKeyError("x", "192.0.2.5", 22, "SHA256:x"))


STUBS = {
    "timedatectl": 'echo "timedatectl $*" >> "$STUB_LOG"\n[ "$1" = status ] && printf "%s" "$TDCTL"\nexit 0\n',
    "chronyc": 'echo "chronyc $*" >> "$STUB_LOG"\n[ "$1" = sources ] && printf "%s" "$SOURCES"\nexit 0\n',
    "systemctl": 'echo "systemctl $*" >> "$STUB_LOG"\n[ "$2" = chrony ] && exit 0\nexit 5\n',
}


@pytest.fixture
def real_shell(tmp_path, node_ssh):
    """run_on_node that really runs the command (or `sh -s` script) with stub tools first on PATH."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in STUBS.items():
        (bin_dir / name).write_text("#!/bin/sh\n" + body)
        (bin_dir / name).chmod(0o755)
    log = tmp_path / "stub.log"
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "STUB_LOG": str(log),
           "TDCTL": TIMEDATECTL_OFF, "SOURCES": CHRONY_SOURCES}

    def run(command, stdin):
        p = subprocess.run(["sh", "-c", command], input=stdin, capture_output=True, text=True, env=env,
                           timeout=30, check=True)
        return p.stdout
    node_ssh["replies"]["192.0.2.51"] = run
    return log


def test_node_probe_script_runs_in_a_real_shell(db, real_shell, pve):
    t = ts._collect_pve_node(db, db.get(ProxmoxNode, 1), db.get(ProxmoxHost, 1))
    assert t.error is None and t.ntp_note is None
    assert t.ntp_enabled is False and t.ntp_servers == ["ntp1.example.net", "192.0.2.123"]
    assert "timedatectl status" in real_shell.read_text() and "chronyc sources" in real_shell.read_text()


def test_node_fix_steps_run_in_a_real_shell_and_log_each_exit_status(db, real_shell, pve):
    res = ts.fix_target(db, "pve_node", 1)
    assert res["status"] == "ok", res
    assert res["actions"] == ["timedatectl set-ntp true (rc=0): ok", "restart ntp daemon (rc=0): ok",
                              "chronyc makestep (rc=0): ok"]
    assert real_shell.read_text().splitlines() == [
        "timedatectl set-ntp true", "systemctl restart chrony", "chronyc -a makestep"]


def test_node_fix_step_that_fails_is_logged_and_the_fix_continues(db, real_shell, pve):
    STUB = real_shell.parent / "bin" / "timedatectl"
    STUB.write_text('#!/bin/sh\necho "Failed to set ntp: NTP not supported" >&2\nexit 1\n')
    res = ts.fix_target(db, "pve_node", 1)
    assert res["status"] == "ok"
    assert res["actions"][0] == "timedatectl set-ntp true (rc=1): Failed to set ntp: NTP not supported"
    assert len(res["actions"]) == 3

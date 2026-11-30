"""HPE iLO 4/5/6 over Redfish, against recorded-shape fixtures.

No network: the client's requests session is replaced by a router that
serves fixture JSON by URI and records every request. Dell iDRAC regression
checks at the bottom pin the URLs and bodies production iDRAC 7/9 rely on.
"""
import copy
import json
from pathlib import Path

import pytest

from app.services.idrac import BmcNotSupported, RedfishClient, ilo_generation, server_generation

FIXTURES = Path(__file__).parent / "fixtures"
ILO5 = json.loads((FIXTURES / "ilo5_dl380_gen10.json").read_text())


class _Resp:
    def __init__(self, status, body=None):
        self.status_code = status
        self._body = body
        self.text = json.dumps(body) if body is not None else ""

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)


class FakeSession:
    """Serves GETs from a {uri: body} map; records POST/PATCH calls."""

    def __init__(self, resources, post_status=None, patch_status=None):
        self.resources = resources
        self.calls = []
        self.post_status = post_status or {}
        self.patch_status = list(patch_status or [])   # status per successive PATCH

    @staticmethod
    def _key(url):
        path = url.split("://", 1)[-1]
        path = "/" + path.split("/", 1)[1] if "/" in path else "/"
        path = path.split("?", 1)[0].rstrip("/")
        return path or "/"

    def get(self, url, timeout=None):
        self.calls.append(("GET", url, None))
        body = self.resources.get(self._key(url))
        return _Resp(200, copy.deepcopy(body)) if body is not None else _Resp(404, {"error": "missing"})

    def post(self, url, json=None, timeout=None):
        self.calls.append(("POST", url, json))
        return _Resp(self.post_status.get(self._key(url), 200), {})

    def patch(self, url, json=None, timeout=None):
        self.calls.append(("PATCH", url, json))
        status = self.patch_status.pop(0) if self.patch_status else 200
        return _Resp(status, {"error": "rejected"} if status >= 400 else {})

    def writes(self):
        return [(m, self._key(u), b) for m, u, b in self.calls if m != "GET"]


def _client(resources, bmc_type="ilo", **kw):
    c = RedfishClient("bmc.invalid", "u", "p", bmc_type=bmc_type)
    c.session = FakeSession(resources, **kw)
    return c


@pytest.fixture
def ilo5():
    return _client(copy.deepcopy(ILO5))


# ── iLO 4 (Gen9) shapes: Oem.Hp, CurrentReading, top-level Power, HpMemory ──

def _ilo4_resources():
    r = {
        "/redfish/v1/Systems/1": {
            "Id": "1", "Manufacturer": "HP", "Model": "ProLiant DL360 Gen9", "SerialNumber": "MXQ0000TEST",
            "PowerState": "Off", "BiosVersion": "P89 v2.80 (10/16/2020)",
            "Status": {"Health": "OK", "State": "Enabled"},
            "Actions": {"#ComputerSystem.Reset": {
                "ResetType@Redfish.AllowableValues": ["On", "ForceOff", "ForceRestart", "Nmi", "PushPowerButton"],
                "target": "/redfish/v1/Systems/1/Actions/ComputerSystem.Reset/"}},
            "Oem": {"Hp": {"PostState": "PowerOff", "Links": {"SmartStorage": {"@odata.id": "/redfish/v1/Systems/1/SmartStorage/"}}}},
        },
        "/redfish/v1/Managers/1": {"Id": "1", "Model": "iLO 4", "FirmwareVersion": "iLO 4 v2.80",
                                   "Oem": {"Hp": {"Firmware": {"Current": {"VersionString": "iLO 4 v2.80", "Date": "Jan 25 2022"}}}}},
        "/redfish/v1/Chassis/1/Thermal": {
            "Temperatures": [{"Name": "01-Inlet Ambient", "CurrentReading": 19, "Units": "Celsius",
                              "LowerThresholdNonCritical": 42, "LowerThresholdCritical": 46,
                              "Status": {"Health": "OK", "State": "Enabled"}}],
            "Fans": [{"FanName": "Fan 1", "CurrentReading": 18, "Units": "Percent",
                      "Status": {"Health": "OK", "State": "Enabled"}}],
        },
        "/redfish/v1/Chassis/1/Power": {"Name": "PowerMetrics", "PowerConsumedWatts": 96, "PowerCapacityWatts": 1000},
        "/redfish/v1/Systems/1/Memory": {"Members": [{"@odata.id": "/redfish/v1/Systems/1/Memory/proc1dimm1/"},
                                                     {"@odata.id": "/redfish/v1/Systems/1/Memory/proc1dimm2/"}]},
        "/redfish/v1/Systems/1/Memory/proc1dimm1": {"Id": "proc1dimm1", "Name": "proc1dimm1", "SocketLocator": "PROC  1 DIMM  1",
                                                    "DIMMStatus": "GoodInUse", "DIMMType": "DDR4", "SizeMB": 16384,
                                                    "MaximumFrequencyMHz": 2400, "Manufacturer": "HP     ", "PartNumber": "809081-081  "},
        "/redfish/v1/Systems/1/Memory/proc1dimm2": {"Id": "proc1dimm2", "Name": "proc1dimm2", "DIMMStatus": "NotPresent", "SizeMB": 0},
        "/redfish/v1/Systems/1/FirmwareInventory": {"Current": {
            "SystemRomActive": [{"Name": "System ROM", "VersionString": "P89 v2.80 (10/16/2020)", "Location": "System Board"}],
            "SystemBMC": [{"Name": "iLO", "VersionString": "2.80 Jan 25 2022", "Location": "System Board"}],
        }},
        "/redfish/v1/Systems/1/SmartStorage/ArrayControllers": {"Members": [{"href": "/redfish/v1/Systems/1/SmartStorage/ArrayControllers/0/"}]},
        "/redfish/v1/Systems/1/SmartStorage/ArrayControllers/0": {
            "Id": "0", "Model": "Smart Array P440ar Controller", "Location": "Slot 0", "Status": {"Health": "OK"},
            "Links": {"PhysicalDrives": {"href": "/redfish/v1/Systems/1/SmartStorage/ArrayControllers/0/DiskDrives/"}}},
        "/redfish/v1/Systems/1/SmartStorage/ArrayControllers/0/DiskDrives": {
            "Members": [{"@odata.id": "/redfish/v1/Systems/1/SmartStorage/ArrayControllers/0/DiskDrives/0/"}]},
        "/redfish/v1/Systems/1/SmartStorage/ArrayControllers/0/DiskDrives/0": {
            "Id": "0", "CapacityMiB": 286102, "InterfaceType": "SAS", "Location": "1I:1:1", "MediaType": "HDD",
            "Model": "EG0300FCSPH", "RotationalSpeedRpm": 10000, "SerialNumber": "S0K0TEST",
            "Status": {"Health": "OK", "State": "Enabled"}},
    }
    return r


# ── model / generation detection ─────────────────────────────────────────

def test_ilo5_system_info_model_and_hpe_oem(ilo5):
    info = ilo5.get_system_info()
    assert info["manufacturer"] == "HPE"
    assert info["model"] == "ProLiant DL380 Gen10"
    assert info["serial_number"] == "CZJ0000TEST"
    assert info["power_state"] == "On"
    assert info["bmc_generation"] == "iLO 5"
    assert info["server_generation"] == "Gen10"
    assert info["post_state"] == "FinishedPost"
    assert info["sku"] == "868703-B21"
    assert info["aggregate_health"]["Storage"] == "Warning"
    assert info["aggregate_health"]["FanRedundancy"] == "Redundant"
    assert info["memory_total_gb"] == 64


def test_ilo4_system_info_reads_oem_hp():
    c = _client(_ilo4_resources())
    info = c.get_system_info()
    assert info["model"] == "ProLiant DL360 Gen9"
    assert info["manufacturer"] == "HP"
    assert info["bmc_generation"] == "iLO 4"
    assert info["server_generation"] == "Gen9"
    assert info["post_state"] == "PowerOff"


def test_blank_model_falls_back_to_ilo_generation():
    r = copy.deepcopy(ILO5)
    r["/redfish/v1/Systems/1"]["Model"] = ""
    r["/redfish/v1/Managers/1"]["Model"] = "iLO 6"
    info = _client(r).get_system_info()
    assert info["model"] == "HPE ProLiant (Gen11)"
    assert info["server_generation"] == "Gen11"


@pytest.mark.parametrize("mgr,gen", [
    ({"Model": "iLO 5"}, "iLO 5"),
    ({"Model": "", "FirmwareVersion": "iLO 6 v1.55"}, "iLO 6"),
    ({"Oem": {"Hp": {"Firmware": {"Current": {"VersionString": "iLO 4 v2.82"}}}}}, "iLO 4"),
    ({"Model": "14G Monolithic"}, ""),
    (None, ""),
])
def test_ilo_generation(mgr, gen):
    assert ilo_generation(mgr) == gen


def test_server_generation():
    assert server_generation("ProLiant DL360 Gen10 Plus") == "Gen10 Plus"
    assert server_generation("ProLiant ML350 Gen9") == "Gen9"
    assert server_generation("PowerEdge R740") == ""


def test_manager_info_has_generation_and_firmware(ilo5):
    m = ilo5.get_manager_info()
    assert m["firmware_version"] == "iLO 5 v2.72"
    assert m["firmware_date"] == "Sep 04 2022"
    assert m["generation"] == "iLO 5"


def test_dell_system_id_is_empty_for_ilo(ilo5):
    assert ilo5.get_dell_system_id() == ""


# ── health ───────────────────────────────────────────────────────────────

def test_ilo5_current_health_uses_aggregate_health(ilo5):
    h = ilo5.compute_current_health()
    assert h["health"] == "Warning"
    assert h["reasons"] == ["Storage: Warning"]


def test_ilo5_current_health_ok_when_everything_ok():
    r = copy.deepcopy(ILO5)
    r["/redfish/v1/Systems/1"]["Oem"]["Hpe"]["AggregateHealthStatus"]["Storage"]["Status"]["Health"] = "OK"
    assert _client(r).compute_current_health() == {"health": "OK", "reasons": []}


def test_ilo5_psu_failure_is_reported():
    r = copy.deepcopy(ILO5)
    r["/redfish/v1/Chassis/1/Power"]["PowerSupplies"][1]["Status"]["Health"] = "Critical"
    h = _client(r).compute_current_health()
    assert h["health"] == "Critical"
    assert "HpeServerPowerSupply: Critical" in h["reasons"]


# ── power and thermal ────────────────────────────────────────────────────

def test_ilo5_power_usage(ilo5):
    assert ilo5.get_power_usage()["power_control"] == [
        {"name": "", "consumed_watts": 182, "capacity_watts": 1000}]


def test_ilo4_power_usage_top_level():
    p = _client(_ilo4_resources()).get_power_usage()
    assert p["power_control"][0]["consumed_watts"] == 96
    assert p["power_control"][0]["capacity_watts"] == 1000


def test_ilo5_thermal_fans_are_percent_and_absent_sensors_skipped(ilo5):
    t = ilo5.get_thermal()
    assert [x["name"] for x in t["temperatures"]] == ["01-Inlet Ambient", "02-CPU 1"]
    assert t["temperatures"][0]["reading_celsius"] == 21
    assert t["temperatures"][0]["upper_threshold_critical"] == 42
    assert [f["name"] for f in t["fans"]] == ["Fan 1", "Fan 2"]
    assert t["fans"][0]["reading_rpm"] is None
    assert t["fans"][0]["reading_percent"] == 27


def test_ilo4_thermal_current_reading_and_thresholds():
    t = _client(_ilo4_resources()).get_thermal()
    assert t["temperatures"][0]["reading_celsius"] == 19
    assert t["temperatures"][0]["upper_threshold_critical"] == 42
    assert t["fans"][0]["name"] == "Fan 1"
    assert t["fans"][0]["reading_percent"] == 18


def test_ilo5_sensors(ilo5):
    s = {x["name"]: x for x in ilo5.get_sensors()["sensors"]}
    assert s["Fan 1"]["unit"] == "%" and s["Fan 1"]["reading"] == 27
    assert "Fan 3" not in s
    assert s["Power Supply 1"]["reading"] == 95 and s["Power Supply 1"]["type"] == "Power Supply"
    assert s["Power Supply 2"]["upper_critical"] == 800
    assert s["01-Inlet Ambient"]["upper_critical"] == 42
    assert "13-P/S 1 Inlet" not in s


# ── inventory ────────────────────────────────────────────────────────────

def test_ilo5_processors(ilo5):
    procs = ilo5.get_processors()["processors"]
    assert [p["socket"] for p in procs] == ["Proc 1", "Proc 2"]
    assert procs[0]["cores"] == 12


def test_ilo5_memory_skips_empty_slots(ilo5):
    mods = ilo5.get_memory_modules()["modules"]
    assert [m["id"] for m in mods] == ["proc1dimm1", "proc2dimm1"]
    assert mods[0]["capacity_mib"] == 32768 and mods[0]["type"] == "DDR4"


def test_ilo4_memory_hpmemory_fields():
    mods = _client(_ilo4_resources()).get_memory_modules()["modules"]
    assert mods == [{
        "id": "proc1dimm1", "name": "PROC  1 DIMM  1", "manufacturer": "HP", "capacity_mib": 16384,
        "speed_mhz": 2400, "type": "DDR4", "part_number": "809081-081", "health": "OK",
    }]


def test_ilo5_storage_reads_smart_array_when_dmtf_storage_empty(ilo5):
    ctrls = ilo5.get_storage()["controllers"]
    assert len(ctrls) == 1
    c = ctrls[0]
    assert c["model"] == "HPE Smart Array P408i-a SR Gen10"
    assert c["name"] == "HPE Smart Array P408i-a SR Gen10 (Slot 0)"
    assert c["health"] == "Warning"
    d0, d1 = c["drives"]
    assert d0["name"] == "Drive 1I:1:1" and d0["media_type"] == "SSD" and d0["protocol"] == "SATA"
    assert d0["capacity_gb"] == round(915715 * 1048576 / 1e9, 1)
    assert d1["rpm"] == 10000 and d1["health"] == "Warning"


def test_ilo4_storage_without_dmtf_storage_uses_href_links():
    ctrls = _client(_ilo4_resources()).get_storage()["controllers"]
    assert [c["model"] for c in ctrls] == ["Smart Array P440ar Controller"]
    assert ctrls[0]["drives"][0]["serial"] == "S0K0TEST"


def test_ilo5_firmware_inventory(ilo5):
    fw = {f["name"]: f["version"] for f in ilo5.get_firmware_inventory()["firmware"]}
    assert fw["iLO 5"] == "2.72 Sep 04 2022"
    assert fw["System ROM"].startswith("U30")


def test_ilo4_firmware_inventory_from_systems_resource():
    fw = _client(_ilo4_resources()).get_firmware_inventory()["firmware"]
    assert {f["name"]: f["version"] for f in fw} == {"System ROM": "P89 v2.80 (10/16/2020)", "iLO": "2.80 Jan 25 2022"}


def test_ilo5_bmc_nics(ilo5):
    nics = ilo5.get_network_interfaces()["interfaces"]
    assert nics[0]["name"] == "Manager Dedicated Network Interface"
    assert nics[0]["ipv4"][0]["Address"] == "192.0.2.21"


# ── event log ────────────────────────────────────────────────────────────

def test_ilo5_event_log_reads_iml_expanded_newest_first(ilo5):
    entries = ilo5.get_event_log(limit=50)
    gets = [u for m, u, _ in ilo5.session.calls if m == "GET"]
    assert gets == ["https://bmc.invalid:443/redfish/v1/Systems/1/LogServices/IML/Entries?$expand=."]
    assert [e["id"] for e in entries] == ["3", "2", "1"]
    assert entries[1]["severity"] == "Warning"
    assert entries[1]["sensor_type"] == "Drive Array"
    assert entries[2]["repaired"] is True and entries[2]["oem_severity"] == "Repaired"


def test_ilo_event_log_link_only_members_are_fetched_and_limited():
    r = copy.deepcopy(ILO5)
    full = r["/redfish/v1/Systems/1/LogServices/IML/Entries"]["Members"]
    for m in full:
        r["/redfish/v1/Systems/1/LogServices/IML/Entries/" + m["Id"]] = m
    r["/redfish/v1/Systems/1/LogServices/IML/Entries"]["Members"] = [{"@odata.id": m["@odata.id"]} for m in full]
    c = _client(r)
    entries = c.get_event_log(limit=2)
    assert [e["id"] for e in entries] == ["3", "2"]
    fetched = {u for m, u, _ in c.session.calls if m == "GET"}
    assert not any(u.endswith("/Entries/1/") for u in fetched)


def test_ilo_event_log_follows_next_link():
    r = copy.deepcopy(ILO5)
    col = r["/redfish/v1/Systems/1/LogServices/IML/Entries"]
    members = col["Members"]
    col["Members"] = members[:2]
    col["Members@odata.nextLink"] = "/redfish/v1/Systems/1/LogServices/IML/Entries/?page=2"
    # The fake strips the query, so serve page 2 under a distinct key.
    col2 = {"Members": members[2:]}
    c = _client(r)
    orig = c.session.get

    def get(url, timeout=None):
        if "page=2" in url:
            c.session.calls.append(("GET", url, None))
            return _Resp(200, copy.deepcopy(col2))
        return orig(url, timeout=timeout)
    c.session.get = get
    assert [e["id"] for e in c.get_event_log()] == ["3", "2", "1"]


# ── log clear ────────────────────────────────────────────────────────────

def test_ilo5_clear_log_posts_to_iml_clearlog_target(ilo5):
    res = ilo5.clear_sel()
    assert res["status"] == "ok" and res["log"] == "IML"
    assert ilo5.session.writes() == [
        ("POST", "/redfish/v1/Systems/1/LogServices/IML/Actions/LogService.ClearLog", {"Action": "LogService.ClearLog"})]
    assert not any("Sel" in u or "Dell" in u or "IEL" in u for _, u, _ in ilo5.session.calls)


def test_ilo_clear_log_falls_back_to_documented_uri_without_logservice():
    r = copy.deepcopy(ILO5)
    del r["/redfish/v1/Systems/1/LogServices/IML"]
    c = _client(r)
    assert c.clear_sel()["target"] == "/redfish/v1/Systems/1/LogServices/IML/Actions/LogService.ClearLog"


def test_ilo_clear_log_failure_raises_with_reason():
    c = _client(copy.deepcopy(ILO5),
                post_status={"/redfish/v1/Systems/1/LogServices/IML/Actions/LogService.ClearLog": 403})
    with pytest.raises(RuntimeError, match="iLO IML clear failed.*HTTP 403"):
        c.clear_sel()


# ── power actions ────────────────────────────────────────────────────────

RESET = "/redfish/v1/Systems/1/Actions/ComputerSystem.Reset"


@pytest.mark.parametrize("action,reset_type", [
    ("on", "On"), ("off", "ForceOff"), ("graceful_off", "GracefulShutdown"), ("reset", "ForceRestart"),
])
def test_ilo5_power_actions(ilo5, action, reset_type):
    res = ilo5.power_action(action)
    assert res["reset_type"] == reset_type
    assert ilo5.session.writes() == [("POST", RESET, {"Action": "ComputerSystem.Reset", "ResetType": reset_type})]


@pytest.mark.parametrize("action", ["graceful_reset", "power_cycle"])
def test_ilo5_unsupported_power_actions_are_refused_without_a_call(ilo5, action):
    with pytest.raises(BmcNotSupported, match="not supported on this iLO"):
        ilo5.power_action(action)
    assert ilo5.session.writes() == []


def test_graceful_restart_used_when_ilo_lists_it():
    r = copy.deepcopy(ILO5)
    r["/redfish/v1/Systems/1"]["Actions"]["#ComputerSystem.Reset"]["ResetType@Redfish.AllowableValues"].append("GracefulRestart")
    c = _client(r)
    c.power_action("graceful_reset")
    assert c.session.writes()[0][2]["ResetType"] == "GracefulRestart"


def test_ilo5_pxe_sets_one_time_boot_then_restarts(ilo5):
    res = ilo5.power_action("pxe")
    assert res["reset_type"] == "ForceRestart"
    assert ilo5.session.writes() == [
        ("PATCH", "/redfish/v1/Systems/1", {"Boot": {"BootSourceOverrideTarget": "Pxe", "BootSourceOverrideEnabled": "Once"}}),
        ("POST", RESET, {"Action": "ComputerSystem.Reset", "ResetType": "ForceRestart"}),
    ]


def test_ilo_pxe_on_powered_off_server_powers_on():
    c = _client(_ilo4_resources())
    assert c.power_action("pxe")["reset_type"] == "On"


def test_ilo_pxe_refused_when_not_an_allowed_target():
    r = copy.deepcopy(ILO5)
    r["/redfish/v1/Systems/1"]["Boot"]["BootSourceOverrideTarget@Redfish.AllowableValues"] = ["None", "Hdd"]
    c = _client(r)
    with pytest.raises(BmcNotSupported):
        c.power_action("pxe")
    assert c.session.writes() == []


def test_ilo4_graceful_off_uses_power_button_only_when_on():
    r = _ilo4_resources()
    c = _client(r)
    assert c.power_action("graceful_off")["status"] == "noop"   # server is Off
    assert c.session.writes() == []
    r["/redfish/v1/Systems/1"]["PowerState"] = "On"
    c = _client(r)
    c.power_action("graceful_off")
    assert c.session.writes() == [("POST", RESET, {"Action": "ComputerSystem.Reset", "ResetType": "PushPowerButton"})]


def test_unknown_action_still_rejected(ilo5):
    with pytest.raises(ValueError):
        ilo5.power_action("explode")


# ── API maps "not supported" to 400 ──────────────────────────────────────

def test_api_returns_400_for_unsupported_ilo_action(monkeypatch):
    from fastapi.testclient import TestClient
    from app.api import idrac as api
    from app.api.auth import get_current_user, require_admin
    from app.core.database import SessionLocal, engine
    from app.core.security import encrypt_data
    from app.main import app
    from app.models.database import Base, ProxmoxHost, ProxmoxNode, User, UserRole

    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    s.add(User(id=1, username="admin", email="a@example.com", hashed_password="x", role=UserRole.ADMIN))
    s.add(ProxmoxHost(id=1, name="h", hostname="h.invalid", username="root@pam", is_active=False))
    s.flush()
    s.add(ProxmoxNode(id=5, host_id=1, node_name="pve-hpe", idrac_hostname="ilo.invalid", idrac_type="ilo",
                      idrac_username="u", idrac_password=encrypt_data("p")))
    s.commit()
    admin = s.query(User).get(1)
    resources = copy.deepcopy(ILO5)
    monkeypatch.setattr(api, "RedfishClient", lambda **kw: _client(resources))
    app.dependency_overrides[require_admin] = lambda: admin
    app.dependency_overrides[get_current_user] = lambda: admin
    try:
        r = TestClient(app).post("/api/v1/idrac/node/5/power/power_cycle")
        assert r.status_code == 400 and "not supported on this iLO" in r.json()["detail"]
    finally:
        app.dependency_overrides.clear()
        s.close()


# ── Dell iDRAC regression: these URLs/bodies must not change ─────────────

DELL = {
    "/redfish/v1/Systems/System.Embedded.1": {
        "Id": "System.Embedded.1", "Manufacturer": "Dell Inc.", "Model": " ", "PowerState": "On",
        "SerialNumber": "ABC1234", "Status": {"Health": "OK", "State": "Enabled"},
        "MemorySummary": {"TotalSystemMemoryGiB": 256, "Status": {"HealthRollup": "OK"}},
        "Oem": {"Dell": {"DellSystem": {"SystemPID": "R730xd", "SystemID": 1575}}},
    },
    "/redfish/v1/Managers/iDRAC.Embedded.1": {"Model": "13G Monolithic", "FirmwareVersion": "2.86.86.86"},
    "/redfish/v1/Chassis/System.Embedded.1/Thermal": {
        "Temperatures": [{"Name": "Inlet Temp", "ReadingCelsius": 22, "UpperThresholdCritical": 47,
                          "Status": {"Health": "OK", "State": "Enabled"}}],
        "Fans": [{"Name": "System Board Fan1A", "Reading": 8400, "ReadingUnits": "RPM",
                  "Status": {"Health": "OK", "State": "Enabled"}}],
    },
    "/redfish/v1/Managers/iDRAC.Embedded.1/LogServices/Sel/Entries": {"Members": [
        {"Id": "1", "Created": "2026-01-01T00:00:00Z", "Message": "Log cleared.", "Severity": "OK", "SensorType": "Event Log"},
        {"Id": "2", "Created": "2026-01-02T00:00:00Z", "Message": "PSU 2 lost.", "Severity": "Critical", "SensorType": "Power Supply"},
    ]},
}


def test_dell_system_info_unchanged():
    info = _client(copy.deepcopy(DELL), bmc_type="idrac").get_system_info()
    assert info["model"] == "Dell PowerEdge R730xd"
    assert "bmc_generation" not in info and "aggregate_health" not in info


DELL_RESET = "/redfish/v1/Systems/System.Embedded.1/Actions/ComputerSystem.Reset"
DELL_SYS = "/redfish/v1/Systems/System.Embedded.1"


@pytest.mark.parametrize("action,reset_type", [
    ("on", "On"), ("off", "ForceOff"), ("graceful_off", "GracefulShutdown"), ("reset", "ForceRestart"),
    ("graceful_reset", "GracefulRestart"), ("power_cycle", "PowerCycle"),
])
def test_dell_power_action_body_and_url_unchanged(action, reset_type):
    # Everything except PXE: one POST, no GET, body {"ResetType": ...}.
    c = _client(copy.deepcopy(DELL), bmc_type="idrac")
    c.power_action(action)
    assert c.session.writes() == [("POST", DELL_RESET, {"ResetType": reset_type})]
    assert not any(m == "GET" for m, _, _ in c.session.calls)


def _dell_pxe(power_state="On", targets=("None", "Pxe", "Cd", "Hdd", "BiosSetup", "UefiTarget"),
              resets=("On", "ForceOff", "ForceRestart", "GracefulRestart", "GracefulShutdown",
                      "PushPowerButton", "Nmi", "PowerCycle")):
    """iDRAC 9 style System resource (Boot + Reset AllowableValues)."""
    r = copy.deepcopy(DELL)
    sys_ = r[DELL_SYS]
    sys_["PowerState"] = power_state
    if targets is not None:
        sys_["Boot"] = {"BootSourceOverrideEnabled": "Disabled", "BootSourceOverrideMode": "UEFI",
                        "BootSourceOverrideTarget": "None",
                        "BootSourceOverrideTarget@Redfish.AllowableValues": list(targets)}
    reset = {"target": DELL_RESET}
    if resets is not None:
        reset["ResetType@Redfish.AllowableValues"] = list(resets)
    sys_["Actions"] = {"#ComputerSystem.Reset": reset}
    return r


PXE_PATCH = {"Boot": {"BootSourceOverrideTarget": "Pxe", "BootSourceOverrideEnabled": "Once"}}


@pytest.mark.parametrize("state,reset_type", [("On", "ForceRestart"), ("Off", "On")])
def test_dell_pxe_patches_boot_override_then_resets(state, reset_type):
    c = _client(_dell_pxe(power_state=state), bmc_type="idrac")
    res = c.power_action("pxe")
    assert res["reset_type"] == reset_type
    assert c.session.writes() == [
        ("PATCH", DELL_SYS, PXE_PATCH),
        ("POST", DELL_RESET, {"ResetType": reset_type}),
    ]
    assert "BootSourceOverrideMode" not in json.dumps(c.session.writes())


def test_dell_pxe_uses_graceful_restart_when_force_restart_not_offered():
    c = _client(_dell_pxe(resets=("On", "ForceOff", "GracefulRestart")), bmc_type="idrac")
    assert c.power_action("pxe")["reset_type"] == "GracefulRestart"


@pytest.mark.parametrize("targets", [("None", "Cd", "Hdd"), None, ()])
def test_dell_pxe_refused_when_pxe_not_advertised(targets):
    c = _client(_dell_pxe(targets=targets), bmc_type="idrac")
    with pytest.raises(BmcNotSupported, match="not supported on this BMC"):
        c.power_action("pxe")
    assert c.session.writes() == []


def test_dell_pxe_refused_when_no_usable_reset_type():
    c = _client(_dell_pxe(resets=("On", "ForceOff")), bmc_type="idrac")
    with pytest.raises(BmcNotSupported):
        c.power_action("pxe")
    assert c.session.writes() == []


def test_dell_pxe_no_reset_after_failed_patch():
    c = _client(_dell_pxe(), bmc_type="idrac", patch_status=[500])
    with pytest.raises(Exception):
        c.power_action("pxe")
    assert c.session.writes() == [("PATCH", DELL_SYS, PXE_PATCH)]


def test_dell_pxe_retries_target_only_after_400_and_never_resets_on_second_failure():
    c = _client(_dell_pxe(), bmc_type="idrac", patch_status=[400])
    assert c.power_action("pxe")["patch"] == {"BootSourceOverrideTarget": "Pxe"}
    assert c.session.writes() == [
        ("PATCH", DELL_SYS, PXE_PATCH),
        ("PATCH", DELL_SYS, {"Boot": {"BootSourceOverrideTarget": "Pxe"}}),
        ("POST", DELL_RESET, {"ResetType": "ForceRestart"}),
    ]
    c = _client(_dell_pxe(), bmc_type="idrac", patch_status=[400, 400])
    with pytest.raises(Exception):
        c.power_action("pxe")
    assert [m for m, _, _ in c.session.writes()] == ["PATCH", "PATCH"]


def test_dell_pxe_without_reset_allowable_values_uses_standard_types():
    c = _client(_dell_pxe(power_state="Off", resets=None), bmc_type="idrac")
    assert c.power_action("pxe")["reset_type"] == "On"


def test_dell_clear_sel_urls_unchanged():
    sel = "/redfish/v1/Managers/iDRAC.Embedded.1/LogServices/Sel/Actions/LogService.ClearLog"
    c = _client(copy.deepcopy(DELL), bmc_type="idrac", post_status={sel: 404})
    assert c.clear_sel()["method"] == "redfish-oem"
    assert c.session.writes() == [
        ("POST", sel, {}),
        ("POST", "/redfish/v1/Managers/iDRAC.Embedded.1/LogServices/Sel/Actions/Oem/DellLogService.ClearLog", {}),
    ]


def test_dell_thermal_and_log_unchanged():
    c = _client(copy.deepcopy(DELL), bmc_type="idrac")
    t = c.get_thermal()
    assert t["fans"] == [{"name": "System Board Fan1A", "reading_rpm": 8400, "health": "OK"}]
    assert t["temperatures"][0]["reading_celsius"] == 22
    log = c.get_event_log()
    assert [e["id"] for e in log] == ["2", "1"]
    assert set(log[0]) == {"id", "created", "message", "severity", "sensor_type"}
    assert all("$expand" not in u for _, u, _ in c.session.calls)
    sensors = c.get_sensors()["sensors"]
    assert sensors[1]["unit"] == "RPM" and sensors[1]["reading"] == 8400


# ── time sync: iLO keeps NTP in Managers/1/DateTime, not Dell Attributes ──

def test_time_sync_reads_and_sets_ilo_ntp(monkeypatch):
    from types import SimpleNamespace
    from app.core.security import encrypt_data
    from app.services import idrac as svc, time_sync

    made = []

    def factory(**kw):
        c = _client(copy.deepcopy(ILO5))
        made.append(c)
        return c
    monkeypatch.setattr(svc, "RedfishClient", factory)

    tgt = time_sync._collect_bmc("bmc_node", 1, "n", "ilo.invalid", "u", encrypt_data("p"), 443, "ilo")
    assert tgt.ntp_enabled is True and tgt.ntp_servers == ["192.0.2.123"]
    assert not any("Attributes" in u for _, u, _ in made[-1].session.calls)

    obj = SimpleNamespace(idrac_password=encrypt_data("p"), idrac_hostname="ilo.invalid", idrac_username="u",
                          idrac_port=443, idrac_type="ilo")
    actions = time_sync._bmc_enable_ntp("bmc_node", obj, "192.0.2.5")
    assert made[-1].session.writes() == [("PATCH", "/redfish/v1/Managers/1/DateTime",
                                          {"StaticNTPServers": ["192.0.2.5", ""]})]
    assert any("DHCP" in a for a in actions)

"""iDRAC / iLO out-of-band management via Redfish API."""
import ssl
from app.core.path_segments import REDFISH_ID, path_segment
from app.core.errors import PublicError
import requests
from app.services.tls_trust import LegacyPinningAdapter, install as _install_tls_pinning
import logging
from typing import Optional, Dict, Any
from concurrent.futures import ThreadPoolExecutor, as_completed

logger = logging.getLogger(__name__)

# BMC certificates are self-signed; they are pinned instead (tls_trust), so
# urllib3's "unverified HTTPS" warning is noise here.
import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
_install_tls_pinning()


# ── Dell PCI subsystem device ID → PowerEdge model name ──────────────────
# Source: PCI IDs database + Dell product datasheets. Used to identify server
# model when iDRAC Redfish Model field is blank (common on 13G / iDRAC 8).
_DELL_PCI_SUBSYS_MODEL = {
    "0x048c": "PowerEdge R910",
    "0x04de": "PowerEdge R720",
    "0x04f7": "PowerEdge R720xd",
    "0x0503": "PowerEdge R420",
    "0x0505": "PowerEdge R620",
    "0x0511": "PowerEdge T320",
    "0x0512": "PowerEdge T420",
    "0x051f": "PowerEdge R520",
    "0x052c": "PowerEdge M620",
    "0x0539": "PowerEdge R820",
    "0x053b": "PowerEdge R320",
    "0x0554": "PowerEdge R220",
    "0x05d2": "PowerEdge R430",
    "0x05d3": "PowerEdge R530",
    "0x0601": "PowerEdge R230",
    "0x0602": "PowerEdge R330",
    "0x0617": "PowerEdge R630",
    "0x0618": "PowerEdge R730",
    "0x0619": "PowerEdge R930",
    "0x0627": "PowerEdge R730xd",
    "0x0628": "PowerEdge M630",
    "0x0640": "PowerEdge R230",
    "0x06b7": "PowerEdge R440",
    "0x06bb": "PowerEdge R540",
    "0x06ba": "PowerEdge R640",
    "0x06b9": "PowerEdge R740",
    "0x06bc": "PowerEdge R740xd",
    "0x06c8": "PowerEdge R940",
    "0x0704": "PowerEdge R650",
    "0x0705": "PowerEdge R750",
    "0x0706": "PowerEdge R750xs",
    "0x0738": "PowerEdge R660",
    "0x073a": "PowerEdge R760",
}


def lookup_dell_model_from_pci(subsys_device_id: str) -> str:
    """Return PowerEdge model name for a Dell PCI subsystem device ID, or ''."""
    return _DELL_PCI_SUBSYS_MODEL.get(subsys_device_id.lower(), "")


# ── Redfish paths differ slightly between vendors ──────────────────────────
_PATHS = {
    "idrac": {
        "system": "/redfish/v1/Systems/System.Embedded.1",
        "manager": "/redfish/v1/Managers/iDRAC.Embedded.1",
        "reset_action": "/redfish/v1/Systems/System.Embedded.1/Actions/ComputerSystem.Reset",
        "sel": "/redfish/v1/Managers/iDRAC.Embedded.1/LogServices/Sel/Entries",
        "thermal": "/redfish/v1/Chassis/System.Embedded.1/Thermal",
        "power": "/redfish/v1/Chassis/System.Embedded.1/Power",
    },
    "ilo": {
        "system": "/redfish/v1/Systems/1",
        "manager": "/redfish/v1/Managers/1",
        "reset_action": "/redfish/v1/Systems/1/Actions/ComputerSystem.Reset",
        "sel": "/redfish/v1/Systems/1/LogServices/IML/Entries",
        "thermal": "/redfish/v1/Chassis/1/Thermal",
        "power": "/redfish/v1/Chassis/1/Power",
    },
}

_RESET_TYPES = {
    "on": "On",
    "off": "ForceOff",
    "graceful_off": "GracefulShutdown",
    "reset": "ForceRestart",
    "graceful_reset": "GracefulRestart",
    "power_cycle": "PowerCycle",
    "pxe": "Pxe",
}


class BmcNotSupported(PublicError):
    """The BMC type has no equivalent for the requested capability. The API
    turns this into a 400 with the message, instead of a failing call."""


# ── HPE iLO specifics ──────────────────────────────────────────────────────
# iLO 4 (ProLiant Gen8/Gen9) uses the "Hp" Oem namespace; iLO 5 (Gen10 /
# Gen10 Plus), iLO 6 (Gen11) and later use "Hpe". Both are read.
# Reference: HPE iLO Redfish docs (servermanagementportal.ext.hpe.com),
# "iLO 5 adaptation" and "Log services".
_ILO_SERVER_GEN = {
    "iLO 4": "Gen8/Gen9",
    "iLO 5": "Gen10/Gen10 Plus",
    "iLO 6": "Gen11",
    "iLO 7": "Gen12",
}

# ResetType values every iLO 4/5/6 accepts. Used only when the system
# resource does not publish ResetType@Redfish.AllowableValues.
_ILO_DEFAULT_RESET_TYPES = ("On", "ForceOff", "GracefulShutdown", "ForceRestart", "Nmi", "PushPowerButton")

_ILO_UNSUPPORTED_ACTIONS = {
    "graceful_reset": "Graceful restart is not supported on this iLO "
                      "(no GracefulRestart reset type); use Graceful Off, then Power On",
    "power_cycle": "Power cycle is not supported on this iLO (no PowerCycle reset type); "
                   "use Force Off, then Power On",
}

# Oem.Hpe.AggregateHealthStatus sub-systems that the component checks in
# compute_current_health() do not already cover.
_ILO_AGGREGATE_LABELS = {
    "BiosOrHardwareHealth": "BIOS/hardware",
    "Network": "Network",
    "Storage": "Storage",
    "SmartStorageBattery": "Smart Storage battery",
}

# iLO 4 HpMemory DIMMStatus -> Redfish health
_ILO4_DIMM_HEALTH = {
    "GoodInUse": "OK", "GoodPartiallyInUse": "OK", "PresentSpare": "OK", "PresentUnused": "OK",
    "AddedButUnused": "Warning", "ConfigurationError": "Warning", "Degraded": "Warning",
    "DoesNotMatch": "Warning", "NotSupported": "Warning", "UpgradedButUnused": "Warning",
}


def _hpe_oem(data: Dict[str, Any]) -> Dict[str, Any]:
    oem = (data or {}).get("Oem") or {}
    return oem.get("Hpe") or oem.get("Hp") or {}


def _rel(path: Optional[str]) -> str:
    """Strip scheme/host from an @odata.id or action target if present."""
    if not path:
        return ""
    if path.startswith("http://") or path.startswith("https://"):
        from urllib.parse import urlparse
        u = urlparse(path)
        return u.path + (f"?{u.query}" if u.query else "")
    return path


def _odata(link: Any) -> str:
    """URI of a Redfish link object ({"@odata.id"}, or iLO 4's {"href"})."""
    if isinstance(link, dict):
        return _rel(link.get("@odata.id") or link.get("href") or "")
    return ""


def ilo_generation(manager: Optional[Dict[str, Any]]) -> str:
    """'iLO 4' / 'iLO 5' / 'iLO 6' from a Managers/1 resource, or ''."""
    import re as _re
    if not manager:
        return ""
    fw = ((_hpe_oem(manager).get("Firmware") or {}).get("Current") or {}).get("VersionString") or ""
    for text in (manager.get("Model"), manager.get("FirmwareVersion"), fw):
        m = _re.search(r"iLO\s*(\d+)", str(text or ""), _re.I)
        if m:
            return f"iLO {m.group(1)}"
    return ""


def server_generation(model: str) -> str:
    """'Gen10 Plus' from 'ProLiant DL360 Gen10 Plus', or ''."""
    import re as _re
    m = _re.search(r"\b(Gen\s?\d+(?:\s?Plus)?)\b", model or "", _re.I)
    return m.group(1) if m else ""


class RedfishClient:
    """Simple Redfish HTTP client for iDRAC and iLO BMCs."""

    def __init__(
        self,
        hostname: str,
        username: str,
        password: str,
        port: int = 443,
        bmc_type: str = "idrac",  # "idrac" or "ilo"
        timeout: int = 15,
    ):
        self.base_url = f"https://{hostname}:{port}"
        self.username = username
        self.password = password
        self.timeout = timeout
        self.bmc_type = bmc_type if bmc_type in _PATHS else "idrac"
        self.paths = _PATHS[self.bmc_type]
        self.session = requests.Session()
        # verify=False means "check against the pinned certificate" — see
        # services/tls_trust.py (BMC certificates are self-signed).
        self.session.verify = False
        self.session.auth = (username, password)
        self.session.headers.update({
            "Content-Type": "application/json",
            "Accept": "application/json",
        })
        # Legacy TLS (iDRAC 7, TLS 1.0) plus certificate pinning for all HTTPS.
        self.session.mount("https://", LegacyPinningAdapter())

    def _get(self, path: str) -> Dict[str, Any]:
        url = self.base_url + path
        resp = self.session.get(url, timeout=self.timeout)
        resp.raise_for_status()
        return resp.json()

    def _post(self, path: str, body: dict) -> Dict[str, Any]:
        url = self.base_url + path
        resp = self.session.post(url, json=body, timeout=self.timeout)
        resp.raise_for_status()
        try:
            return resp.json()
        except Exception:
            return {"status": "ok", "http_status": resp.status_code}

    def test_connection(self) -> bool:
        """Return True if the BMC responds to a Redfish version check."""
        try:
            data = self._get("/redfish/v1")
            return "RedfishVersion" in data or "Name" in data
        except Exception as e:
            logger.warning(f"Redfish connection test failed: {e}")
            return False

    def get_system_info(self) -> Dict[str, Any]:
        """Return condensed system info: model, power state, BIOS version, etc."""
        data = self._get(self.paths["system"])
        if self.bmc_type == "ilo":
            return self._ilo_system_info(data)
        # Older iDRAC 8 (13G) returns Model/Manufacturer as ' ' (whitespace)
        model = (data.get("Model") or "").strip()
        manufacturer = (data.get("Manufacturer") or "").strip()
        # NOTE: SKU is the 7-char Dell Express Service Code (e.g. "CVPVS52"), not a model name.
        # Do NOT use it as a model fallback — it is misleading.

        oem_dell = (data.get("Oem") or {}).get("Dell") or {}
        dell_sys = oem_dell.get("DellSystem") or {}

        # Dell Oem extension on the System resource carries the human-readable
        # PowerEdge name in `Oem.Dell.DellSystem.SystemPID` (e.g. "PowerEdge R730xd")
        # — this populates on 13G iDRAC 8 even when the standard Model field is blank.
        if not model:
            pid = dell_sys.get("SystemPID")
            if pid:
                pid = str(pid).strip()
                if pid.lower().startswith("poweredge"):
                    model = f"Dell {pid}"
                elif pid[:1].lower() in ("r", "t", "m"):
                    model = f"Dell PowerEdge {pid}"
                else:
                    model = pid

        # Dell SystemID (e.g. 1575 → 0x0627 → "PowerEdge R730xd") matches the
        # PCI subsystem device ID we already keep a lookup table for. This works
        # even when the host OS is offline (PCI list unavailable) — Redfish on
        # the BMC is the authoritative source.
        if not model or model.startswith("Dell PowerEdge ("):
            raw_sid = dell_sys.get("SystemID")
            if raw_sid is not None:
                try:
                    hex_id = hex(int(raw_sid)) if not isinstance(raw_sid, str) else (
                        raw_sid if raw_sid.startswith("0x") else hex(int(raw_sid, 16))
                    )
                    found = lookup_dell_model_from_pci(hex_id)
                    if found:
                        model = f"Dell {found}"
                except Exception:
                    pass

        # Try manager endpoint for manufacturer and generation hint
        if not model or not manufacturer:
            try:
                mgr = self._get(self.paths["manager"])
                if not manufacturer:
                    manufacturer = (mgr.get("Manufacturer") or "Dell").strip()
                if not model:
                    # mgr.get("Model") returns e.g. "13G Monolithic", "14G Monolithic"
                    # Convert generation label → "Dell PowerEdge (13G)" style fallback
                    mgr_model = (mgr.get("Model") or "").strip()
                    import re as _re
                    gen_m = _re.match(r'^(\d+G)', mgr_model)
                    if gen_m:
                        model = f"Dell PowerEdge ({gen_m.group(1)})"
                    elif mgr_model and not mgr_model[0].isdigit():
                        model = mgr_model  # e.g. "iDRAC8" from some versions
            except Exception:
                pass
        return self._system_summary(data, manufacturer, model)

    @staticmethod
    def _system_summary(data: Dict[str, Any], manufacturer: str, model: str) -> Dict[str, Any]:
        return {
            "manufacturer": manufacturer,
            "model": model,
            "serial_number": (data.get("SerialNumber") or "").strip(),
            "bios_version": data.get("BiosVersion", ""),
            "power_state": data.get("PowerState", "Unknown"),
            "health": data.get("Status", {}).get("Health", "Unknown"),
            "state": data.get("Status", {}).get("State", "Unknown"),
            "processor_count": data.get("ProcessorSummary", {}).get("Count", None),
            "processor_model": data.get("ProcessorSummary", {}).get("Model", ""),
            "memory_total_gb": round(
                (data.get("MemorySummary", {}).get("TotalSystemMemoryGiB") or 0), 1
            ),
            "hostname": data.get("HostName", ""),
        }

    def _ilo_system_info(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """HPE iLO 4/5/6: the standard Model field carries the ProLiant name
        (e.g. "ProLiant DL380 Gen10"); Oem.Hpe (iLO 5/6) or Oem.Hp (iLO 4)
        adds POST state and, on iLO 5/6, a per-subsystem health summary."""
        hpe = _hpe_oem(data)
        model = (data.get("Model") or "").strip()
        manufacturer = (data.get("Manufacturer") or "").strip() or "HPE"
        try:
            mgr = self._get(self.paths["manager"])
        except Exception:
            mgr = None
        gen = ilo_generation(mgr)
        if not model and _ILO_SERVER_GEN.get(gen):
            model = f"HPE ProLiant ({_ILO_SERVER_GEN[gen]})"
        info = self._system_summary(data, manufacturer, model)
        aggregate = {}
        for name, sub in (hpe.get("AggregateHealthStatus") or {}).items():
            if isinstance(sub, dict) and isinstance(sub.get("Status"), dict):
                aggregate[name] = sub["Status"].get("Health")
            elif isinstance(sub, str):
                aggregate[name] = sub   # e.g. FanRedundancy: "Redundant"
        info.update({
            "bmc_generation": gen,
            "server_generation": server_generation(model) or _ILO_SERVER_GEN.get(gen, ""),
            "post_state": hpe.get("PostState") or "",
            "sku": (data.get("SKU") or "").strip(),
            "aggregate_health": aggregate,
        })
        return info

    def get_power_state(self) -> str:
        """Return current power state (On / Off / Unknown)."""
        data = self._get(self.paths["system"])
        return data.get("PowerState", "Unknown")

    def power_action(self, action: str) -> Dict[str, Any]:
        """
        Execute a power action.
        action: on | off | graceful_off | reset | graceful_reset | pxe
        """
        reset_type = _RESET_TYPES.get(action)
        if not reset_type:
            raise ValueError(f"Unknown power action '{action}'. Valid: {list(_RESET_TYPES)}")
        if self.bmc_type == "ilo":
            return self._ilo_power_action(action)
        if action == "pxe":
            return self._idrac_pxe_boot()
        return self._post(self.paths["reset_action"], {"ResetType": reset_type})

    def _idrac_pxe_boot(self) -> Dict[str, Any]:
        """Dell iDRAC one-time PXE boot. "Pxe" is not a ComputerSystem.Reset
        type; the standard way (and Dell's own SetNextOneTimeBootDeviceREDFISH
        script for iDRAC 8/9) is a PATCH of Boot.BootSourceOverrideTarget on
        Systems/System.Embedded.1, then a reset. BootSourceOverrideMode is
        never sent (some firmware rejects it alongside the target).

        Refuses, without changing anything, unless the iDRAC advertises Pxe
        in BootSourceOverrideTarget@Redfish.AllowableValues. If the PATCH
        fails the server is not reset."""
        system = self._get(self.paths["system"])
        boot = system.get("Boot")
        targets = (boot or {}).get("BootSourceOverrideTarget@Redfish.AllowableValues") or []
        if "Pxe" not in targets:
            raise BmcNotSupported(
                "PXE one-time boot is not supported on this BMC "
                "(it does not list Pxe as a boot override target; older iDRAC 7/8 firmware may lack it)")
        reset = (system.get("Actions") or {}).get("#ComputerSystem.Reset") or {}
        target = _rel(reset.get("target")) or self.paths["reset_action"]
        allowed = reset.get("ResetType@Redfish.AllowableValues")
        power_state = system.get("PowerState")
        prefs = ("ForceRestart", "GracefulRestart") if power_state == "On" else ("On",)
        reset_type = next((t for t in prefs if allowed is None or t in allowed), None)
        if reset_type is None:
            raise BmcNotSupported(
                f"PXE boot: none of {', '.join(prefs)} is an allowed reset type on this BMC "
                f"(power state {power_state}; allowed: {', '.join(allowed or [])})")

        body = {"Boot": {"BootSourceOverrideTarget": "Pxe", "BootSourceOverrideEnabled": "Once"}}
        try:
            self._patch(self.paths["system"], body)
        except Exception as first:
            # Firmware that rejects BootSourceOverrideEnabled: retry once with
            # the target alone (the exact body Dell's script sends), and only
            # when the BMC rejected the body (HTTP 400), never on auth/network
            # errors. A second failure propagates and no reset is sent.
            resp = getattr(first, "response", None)
            if getattr(resp, "status_code", None) != 400:
                raise
            body = {"Boot": {"BootSourceOverrideTarget": "Pxe"}}
            self._patch(self.paths["system"], body)
        res = self._post(target, {"ResetType": reset_type})
        return {"status": "ok", "boot_override": "Pxe (once)", "patch": body["Boot"],
                "reset_type": reset_type, "result": res}

    def _ilo_power_action(self, action: str) -> Dict[str, Any]:
        """iLO: use the reset target and the ResetType values the system
        resource publishes. iLO has no PowerCycle and (on most firmware) no
        GracefulRestart; PXE is a one-time boot override plus a reset, not a
        reset type. The body also carries "Action", which iLO 4 needs and
        iLO 5/6 accept (HPE's python-ilorest examples send it too)."""
        system = self._get(self.paths["system"])
        reset = (system.get("Actions") or {}).get("#ComputerSystem.Reset") or {}
        target = _rel(reset.get("target")) or self.paths["reset_action"]
        allowed = reset.get("ResetType@Redfish.AllowableValues") or list(_ILO_DEFAULT_RESET_TYPES)
        power_state = system.get("PowerState")

        if action == "pxe":
            boot = system.get("Boot") or {}
            targets = boot.get("BootSourceOverrideTarget@Redfish.AllowableValues")
            if targets and "Pxe" not in targets:
                raise BmcNotSupported("PXE is not an allowed boot override target on this iLO")
            self._patch(self.paths["system"], {"Boot": {
                "BootSourceOverrideTarget": "Pxe",
                "BootSourceOverrideEnabled": "Once",
            }})
            reset_type = "ForceRestart" if power_state == "On" else "On"
            res = self._post(target, {"Action": "ComputerSystem.Reset", "ResetType": reset_type})
            return {"status": "ok", "boot_override": "Pxe (once)", "reset_type": reset_type, "result": res}

        want = _RESET_TYPES[action]
        if want not in allowed:
            if action == "graceful_off" and "PushPowerButton" in allowed:
                # A momentary button press asks the OS to shut down (ACPI).
                # On a server that is already off it would power it ON.
                if power_state != "On":
                    return {"status": "noop", "message": f"Server power state is {power_state}; nothing to shut down"}
                want = "PushPowerButton"
            else:
                raise BmcNotSupported(_ILO_UNSUPPORTED_ACTIONS.get(action)
                                      or f"Reset type '{want}' is not supported on this iLO "
                                         f"(allowed: {', '.join(allowed)})")
        res = self._post(target, {"Action": "ComputerSystem.Reset", "ResetType": want})
        return {"status": "ok", "reset_type": want, "result": res}

    def get_event_log(self, limit: int = 50) -> list:
        """Return the most recent system event log entries."""
        if self.bmc_type == "ilo":
            return self._ilo_event_log(limit)
        data = self._get(self.paths["sel"])
        members = data.get("Members", [])
        entries = []
        for m in members[-limit:]:
            entries.append({
                "id": m.get("Id", ""),
                "created": m.get("Created", ""),
                "message": m.get("Message", m.get("Name", "")),
                "severity": m.get("Severity", ""),
                "sensor_type": m.get("SensorType", ""),
            })
        return list(reversed(entries))  # newest first

    def _collect_members(self, path: str, max_pages: int = 50) -> list:
        """Read a collection with $expand=. (iLO 4/5/6 support it on GET) and
        follow Members@odata.nextLink pages. Falls back to the plain URI if
        the BMC refuses the query option."""
        try:
            data = self._get(path + "?$expand=.")
        except Exception:
            data = self._get(path)
        members = list(data.get("Members") or [])
        pages = 1
        nxt = data.get("Members@odata.nextLink")
        while nxt and pages < max_pages:
            data = self._get(_rel(nxt))
            members += data.get("Members") or []
            nxt = data.get("Members@odata.nextLink")
            pages += 1
        return members

    def _ilo_event_log(self, limit: int) -> list:
        """iLO Integrated Management Log (Systems/1/LogServices/IML/Entries),
        the hardware event log and iLO's counterpart of Dell's SEL."""
        def _num(m):
            tail = m.get("Id") or _odata(m).rstrip("/").rsplit("/", 1)[-1]
            try:
                return int(tail)
            except (TypeError, ValueError):
                return 0

        members = sorted(self._collect_members(self.paths["sel"]), key=_num)
        tail = members[-limit:] if limit else members
        links = [_odata(m) for m in tail if "Message" not in m and "Created" not in m and _odata(m)]
        if links:
            # The collection came back as links only: fetch the newest entries.
            fetched = {_odata(e): e for e in self._fetch_all(links, lambda e: e)}
            tail = [fetched.get(_odata(m), m) for m in tail]
            tail = sorted([m for m in tail if "Message" in m or "Created" in m], key=_num)
        entries = []
        for m in tail:
            hpe = _hpe_oem(m)
            entries.append({
                "id": m.get("Id", ""),
                "created": m.get("Created", ""),
                "message": m.get("Message", m.get("Name", "")),
                "severity": m.get("Severity", ""),
                "sensor_type": hpe.get("ClassDescription") or m.get("SensorType", ""),
                "repaired": bool(hpe.get("Repaired")),
                "oem_severity": hpe.get("Severity", ""),
            })
        return list(reversed(entries))  # newest first

    def _thermal_fan(self, f: Dict[str, Any]) -> Dict[str, Any]:
        """Fan reading and unit. iLO reports fan duty in percent (iLO 5/6:
        Reading + ReadingUnits; iLO 4: CurrentReading + Units), not RPM."""
        reading = f.get("ReadingRPM", f.get("Reading", f.get("CurrentReading")))
        units = f.get("ReadingUnits") or f.get("Units") or ""
        if self.bmc_type == "ilo" and str(units).lower() == "percent":
            return {"reading_rpm": None, "reading_percent": reading, "unit": "%"}
        return {"reading_rpm": reading, "unit": "RPM"}

    def _temp_fields(self, t: Dict[str, Any]):
        """(reading, upper_critical, upper_warning). iLO 4 names the reading
        CurrentReading and labels its thresholds LowerThresholdNonCritical
        (caution) / LowerThresholdCritical (critical); HPE's iLO 5 adaptation
        guide maps them to UpperThresholdCritical / UpperThresholdFatal."""
        reading = t["ReadingCelsius"] if "ReadingCelsius" in t else t.get("CurrentReading")
        crit = t.get("UpperThresholdCritical")
        warn = t.get("UpperThresholdNonCritical")
        if self.bmc_type == "ilo":
            if crit is None and "LowerThresholdNonCritical" in t:
                crit = t.get("LowerThresholdNonCritical")
            if crit is None:
                crit = t.get("UpperThresholdFatal")
        return reading, crit, warn

    def get_thermal(self) -> Dict[str, Any]:
        """Return temperature readings and fan status."""
        try:
            data = self._get(self.paths["thermal"])
            temps = []
            for t in data.get("Temperatures", []):
                if t.get("Status", {}).get("State") == "Enabled":
                    reading, crit, _warn = self._temp_fields(t)
                    temps.append({
                        "name": t.get("Name", ""),
                        "reading_celsius": reading,
                        "upper_threshold_critical": crit,
                        "health": t.get("Status", {}).get("Health", ""),
                    })
            fans = []
            for f in data.get("Fans", []):
                if self.bmc_type == "ilo" and (f.get("Status") or {}).get("State") == "Absent":
                    continue
                r = self._thermal_fan(f)
                fan = {
                    "name": f.get("Name", f.get("FanName", "")),
                    "reading_rpm": r["reading_rpm"],
                    "health": f.get("Status", {}).get("Health", ""),
                }
                if "reading_percent" in r:
                    fan["reading_percent"] = r["reading_percent"]
                fans.append(fan)
            return {"temperatures": temps, "fans": fans}
        except Exception as e:
            logger.warning(f"Failed to get thermal data: {e}")
            return {"temperatures": [], "fans": []}

    def get_power_usage(self) -> Dict[str, Any]:
        """Return current power consumption in watts."""
        try:
            data = self._get(self.paths["power"])
            readings = []
            for ctrl in data.get("PowerControl", []):
                readings.append({
                    "name": ctrl.get("Name", ""),
                    "consumed_watts": ctrl.get("PowerConsumedWatts"),
                    "capacity_watts": ctrl.get("PowerCapacityWatts"),
                })
            if not readings and self.bmc_type == "ilo" and "PowerConsumedWatts" in data:
                # iLO 4 keeps the readings at the top of the Power resource
                # (iLO 5 moved them under PowerControl[]).
                readings.append({
                    "name": data.get("Name", "Power"),
                    "consumed_watts": data.get("PowerConsumedWatts"),
                    "capacity_watts": data.get("PowerCapacityWatts"),
                })
            return {"power_control": readings}
        except Exception as e:
            logger.warning(f"Failed to get power usage: {e}")
            return {"power_control": []}

    def clear_sel(self) -> Dict[str, Any]:
        """Clear the iDRAC/iLO System Event Log. Stale SEL entries keep the
        rollup Status.Health at Warning even after the condition clears, so
        operators routinely clear this after resolving hardware events."""
        if self.bmc_type == "ilo":
            return self._ilo_clear_iml()
        import time as _t
        action_path = f"{self.paths['manager']}/LogServices/Sel/Actions/LogService.ClearLog"
        oem = "/redfish/v1/Managers/iDRAC.Embedded.1/LogServices/Sel/Actions/Oem/DellLogService.ClearLog"

        def _try(url: str, label: str) -> Dict[str, Any] | None:
            # iDRAC 7 occasionally hangs up the TLS handshake under load; retry once.
            last_exc = None
            for attempt in range(2):
                try:
                    resp = self.session.post(url, json={}, timeout=self.timeout)
                    if resp.status_code in (200, 202, 204):
                        return {"status": "ok", "method": label, "http_status": resp.status_code}
                    if resp.status_code == 404:
                        return None  # endpoint not supported — next fallback
                    logger.info(f"SEL clear via {label} HTTP {resp.status_code}: {resp.text[:200]}")
                    return None
                except Exception as e:
                    last_exc = e
                    _t.sleep(0.5)
            if last_exc:
                logger.warning(f"SEL clear via {label} errored after retry: {last_exc}")
            return None

        r = _try(self.base_url + action_path, "redfish")
        if r:
            return r
        r = _try(self.base_url + oem, "redfish-oem")
        if r:
            return r
        raise RuntimeError("SEL clear: no Redfish or OEM endpoint accepted the request")

    def _ilo_clear_iml(self) -> Dict[str, Any]:
        """Clear the iLO Integrated Management Log. The ClearLog target is
        read from the LogService resource (as HPE's examples do), falling
        back to the documented Systems/1/LogServices/IML/Actions/
        LogService.ClearLog. The iLO Event Log (IEL, the BMC's own audit
        trail) is left alone. HPE notes cleared entries remain in AHS."""
        svc_path = self.paths["sel"].rsplit("/Entries", 1)[0]
        candidates = []
        try:
            svc = self._get(svc_path)
            t = _rel(((svc.get("Actions") or {}).get("#LogService.ClearLog") or {}).get("target"))
            if t:
                candidates.append(t)
        except Exception as e:
            logger.info(f"iLO IML LogService read failed: {e}")
        fallback = svc_path + "/Actions/LogService.ClearLog"
        if fallback not in [c.rstrip("/") for c in candidates]:
            candidates.append(fallback)
        errors = []
        for url in candidates:
            try:
                resp = self.session.post(self.base_url + url, json={"Action": "LogService.ClearLog"},
                                         timeout=self.timeout)
            except Exception as e:
                errors.append(f"{url}: {e}")
                continue
            if resp.status_code in (200, 202, 204):
                return {"status": "ok", "method": "redfish-ilo-iml", "log": "IML",
                        "target": url, "http_status": resp.status_code}
            errors.append(f"{url}: HTTP {resp.status_code} {resp.text[:200]}")
        raise RuntimeError("iLO IML clear failed: " + "; ".join(errors))

    def compute_current_health(self) -> Dict[str, Any]:
        """Compute overall health from *current* component state only, bypassing
        the rollup Status.Health which reflects stale SEL entries.

        Returns {health, reasons: [str]} where health is OK / Warning / Critical.
        """
        reasons: list[str] = []
        worst = "OK"

        def _rank(h):
            return {"Critical": 2, "Warning": 1, "OK": 0}.get(h, 0)

        def _consider(h, label):
            nonlocal worst
            if h in ("Warning", "Critical") and _rank(h) > _rank(worst):
                worst = h
            if h in ("Warning", "Critical"):
                reasons.append(f"{label}: {h}")

        # Power supplies
        try:
            p = self._get(self.paths["power"])
            for ps in p.get("PowerSupplies", []) or []:
                h = (ps.get("Status") or {}).get("Health") or ""
                _consider(h, ps.get("Name") or "PSU")
        except Exception:
            pass
        # Thermal (fans + temps) — Warning only if currently above threshold
        try:
            t = self._get(self.paths["thermal"])
            for f in t.get("Fans", []) or []:
                h = (f.get("Status") or {}).get("Health") or ""
                _consider(h, f.get("Name") or f.get("FanName") or "Fan")
            for tp in t.get("Temperatures", []) or []:
                h = (tp.get("Status") or {}).get("Health") or ""
                _consider(h, tp.get("Name") or "Temp")
        except Exception:
            pass
        # Processors
        try:
            procs = self._get(self.paths["system"] + "/Processors")
            for m in procs.get("Members") or []:
                try:
                    data = self._get(m.get("@odata.id", "").replace(self.base_url, "") or "")
                    h = (data.get("Status") or {}).get("Health") or ""
                    _consider(h, data.get("Name") or "CPU")
                except Exception:
                    pass
        except Exception:
            pass
        # Memory — check summary first; if non-OK, enumerate DIMMs to name the
        # specific bad slot. Skipped entirely on a healthy rollup to save time.
        try:
            sys_data = self._get(self.paths["system"])
            mh = (sys_data.get("MemorySummary") or {}).get("Status", {}).get("HealthRollup")
            if mh and mh != "OK":
                # Drill into /Memory to find the specific slot(s)
                try:
                    mem_list = self._get(self.paths["system"] + "/Memory")
                    for m in (mem_list.get("Members") or []):
                        try:
                            odata = m.get("@odata.id", "")
                            if not odata:
                                continue
                            dimm = self._get(odata)
                            h = (dimm.get("Status") or {}).get("Health") or ""
                            if h in ("Warning", "Critical"):
                                slot = dimm.get("Id") or dimm.get("Name") or "DIMM"
                                # Trim Dell prefix like "iDRAC.Embedded.1#DIMMSLOTA4"
                                if "#" in slot:
                                    slot = slot.split("#", 1)[1]
                                _consider(h, f"Memory {slot}")
                        except Exception:
                            continue
                except Exception:
                    # Couldn't enumerate — fall back to the summary-level label
                    _consider(mh, "Memory")
            elif mh:
                _consider(mh, "Memory")
        except Exception:
            pass
        # iLO 5/6: Oem.Hpe.AggregateHealthStatus is current sub-system state
        # (not log-derived). Use the parts the checks above do not cover.
        if self.bmc_type == "ilo":
            try:
                agg = _hpe_oem(self._get(self.paths["system"])).get("AggregateHealthStatus") or {}
                for name, label in _ILO_AGGREGATE_LABELS.items():
                    sub = agg.get(name)
                    if isinstance(sub, dict):
                        _consider((sub.get("Status") or {}).get("Health") or "", label)
            except Exception:
                pass
        return {"health": worst, "reasons": reasons}

    def get_sensors(self) -> Dict[str, Any]:
        """Return a unified IPMI-style sensor table combining thermal and power readings."""
        sensors = []
        # Temperature sensors from /Thermal
        try:
            thermal = self._get(self.paths["thermal"])
            for t in thermal.get("Temperatures", []):
                state = t.get("Status", {}).get("State", "")
                if state not in ("Enabled", ""):
                    continue
                health = t.get("Status", {}).get("Health", "OK") or "OK"
                reading, crit, warn = self._temp_fields(t)
                # Derive status from health or threshold proximity
                if health == "Critical" or (crit and reading is not None and reading >= crit):
                    status = "Critical"
                elif health == "Warning" or (warn and reading is not None and reading >= warn):
                    status = "Warning"
                else:
                    status = "OK"
                sensors.append({
                    "name": t.get("Name", ""),
                    "reading": reading,
                    "unit": "°C",
                    "status": status,
                    "type": "Temperature",
                    "upper_critical": crit,
                    "upper_warning": warn,
                })
            for f in thermal.get("Fans", []):
                if self.bmc_type == "ilo" and (f.get("Status") or {}).get("State") == "Absent":
                    continue
                health = f.get("Status", {}).get("Health", "OK") or "OK"
                fr = self._thermal_fan(f)
                reading = fr["reading_percent"] if "reading_percent" in fr else fr["reading_rpm"]
                status = "Critical" if health == "Critical" else ("Warning" if health == "Warning" else "OK")
                sensors.append({
                    "name": f.get("Name", f.get("FanName", "")),
                    "reading": reading,
                    "unit": fr["unit"],
                    "status": status,
                    "type": "Fan",
                    "upper_critical": None,
                    "upper_warning": None,
                })
        except Exception as e:
            logger.warning(f"Sensor fetch (thermal) failed: {e}")

        # Power readings from /Power
        try:
            power = self._get(self.paths["power"])
            for idx, psu in enumerate(power.get("PowerSupplies", [])):
                name = psu.get("Name", psu.get("MemberId", "PSU"))
                if self.bmc_type == "ilo":
                    if (psu.get("Status") or {}).get("State") == "Absent":
                        continue  # empty PSU bay
                    if not name or str(name).startswith(("HpeServerPowerSupply", "HpServerPowerSupply")):
                        name = f"Power Supply {_hpe_oem(psu).get('BayNumber') or idx + 1}"
                health = psu.get("Status", {}).get("Health", "OK") or "OK"
                status = "Critical" if health == "Critical" else ("Warning" if health == "Warning" else "OK")
                reading = psu.get("PowerOutputWatts", psu.get("LastPowerOutputWatts"))
                sensors.append({
                    "name": name,
                    "reading": reading,
                    "unit": "W",
                    "status": status,
                    "type": "Power Supply",
                    "upper_critical": psu.get("PowerCapacityWatts"),
                    "upper_warning": None,
                })
            for v in power.get("Voltages", []):
                health = v.get("Status", {}).get("Health", "OK") or "OK"
                status = "Critical" if health == "Critical" else ("Warning" if health == "Warning" else "OK")
                sensors.append({
                    "name": v.get("Name", ""),
                    "reading": v.get("ReadingVolts"),
                    "unit": "V",
                    "status": status,
                    "type": "Voltage",
                    "upper_critical": v.get("UpperThresholdCritical"),
                    "upper_warning": v.get("UpperThresholdNonCritical"),
                })
        except Exception as e:
            logger.warning(f"Sensor fetch (power) failed: {e}")

        return {"sensors": sensors}

    def _patch(self, path: str, body: dict) -> Dict[str, Any]:
        url = self.base_url + path
        resp = self.session.patch(url, json=body, timeout=self.timeout)
        resp.raise_for_status()
        try:
            return resp.json()
        except Exception:
            return {"status": "ok", "http_status": resp.status_code}

    def get_manager_info(self) -> Dict[str, Any]:
        """Return iDRAC/iLO manager info: firmware version, model."""
        data = self._get(self.paths["manager"])
        info = {
            "firmware_version": data.get("FirmwareVersion", ""),
            "model": data.get("Model", ""),
            "name": data.get("Name", ""),
            "health": data.get("Status", {}).get("Health", ""),
            "id": data.get("Id", ""),
        }
        if self.bmc_type == "ilo":
            current = (_hpe_oem(data).get("Firmware") or {}).get("Current") or {}
            if not info["firmware_version"]:
                info["firmware_version"] = current.get("VersionString", "")
            info["firmware_date"] = current.get("Date", "")
            info["generation"] = ilo_generation(data)
        return info

    def get_dell_system_id(self) -> str:
        """Return Dell system ID (hex string like '0x0627') from Redfish OEM data, or ''."""
        try:
            data = self._get(self.paths["system"])
            # Dell iDRAC 8/9 expose SystemID in Oem.Dell.DellSystem
            oem_dell = (data.get("Oem") or {}).get("Dell") or {}
            dell_sys = oem_dell.get("DellSystem") or {}
            raw = dell_sys.get("SystemID")
            if raw is not None:
                return hex(int(raw))
        except Exception:
            pass
        return ""

    def _fetch_all(self, urls: list, parse_fn) -> list:
        """Fetch multiple URLs in parallel and parse each result."""
        results = []
        with ThreadPoolExecutor(max_workers=min(len(urls), 8)) as ex:
            futures = {ex.submit(self._get, url): url for url in urls}
            for fut in as_completed(futures):
                try:
                    item = parse_fn(fut.result())
                    if item is not None:
                        results.append(item)
                except Exception:
                    pass
        return results

    def get_network_interfaces(self) -> Dict[str, Any]:
        """Return BMC ethernet interface configurations."""
        path = self.paths["manager"] + "/EthernetInterfaces"
        data = self._get(path)
        urls = [m["@odata.id"] for m in data.get("Members", []) if m.get("@odata.id")]

        def parse(iface):
            return {
                "id": iface.get("Id", ""),
                "name": iface.get("Name", ""),
                "mac_address": iface.get("MACAddress", ""),
                "ipv4": iface.get("IPv4Addresses", []),
                "ipv4_static": iface.get("IPv4StaticAddresses", []),
                "ipv6": iface.get("IPv6Addresses", []),
                "speed_mbps": iface.get("SpeedMbps"),
                "dhcp_enabled": iface.get("DHCPv4", {}).get("DHCPEnabled", False),
                "link_status": iface.get("LinkStatus", ""),
                "fqdn": iface.get("FQDN", ""),
                "hostname": iface.get("HostName", ""),
                "name_servers": iface.get("NameServers", []),
            }

        return {"interfaces": sorted(self._fetch_all(urls, parse), key=lambda x: x["id"])}

    def patch_network_interface(self, iface_id: str, config: dict) -> Dict[str, Any]:
        """Update a BMC network interface (IP, gateway, DNS, DHCP)."""
        path = self.paths["manager"] + "/EthernetInterfaces/" + path_segment(iface_id, "interface id", REDFISH_ID)
        return self._patch(path, config)

    def get_processors(self) -> Dict[str, Any]:
        """Return CPU details."""
        path = self.paths["system"] + "/Processors"
        data = self._get(path)
        urls = [m["@odata.id"] for m in data.get("Members", []) if m.get("@odata.id")]

        def parse(proc):
            if proc.get("Status", {}).get("State") == "Absent":
                return None
            return {
                "id": proc.get("Id", ""),
                "model": proc.get("Model", ""),
                "manufacturer": proc.get("Manufacturer", ""),
                "cores": proc.get("TotalCores"),
                "threads": proc.get("TotalThreads"),
                "speed_mhz": proc.get("MaxSpeedMHz"),
                "socket": proc.get("Socket", ""),
                "architecture": proc.get("ProcessorArchitecture", ""),
                "health": proc.get("Status", {}).get("Health", ""),
            }

        return {"processors": sorted(self._fetch_all(urls, parse), key=lambda x: x["id"])}

    def get_memory_modules(self) -> Dict[str, Any]:
        """Return memory DIMM details."""
        path = self.paths["system"] + "/Memory"
        data = self._get(path)
        urls = [m["@odata.id"] for m in data.get("Members", []) if m.get("@odata.id")]

        def parse(mem):
            if self.bmc_type == "ilo" and "DIMMStatus" in mem:
                return self._ilo4_dimm(mem)
            if mem.get("Status", {}).get("State") in ("Absent", None):
                return None
            cap = mem.get("CapacityMiB")
            if not cap:
                return None
            return {
                "id": mem.get("Id", ""),
                "name": mem.get("Name", ""),
                "manufacturer": mem.get("Manufacturer", ""),
                "capacity_mib": cap,
                "speed_mhz": mem.get("OperatingSpeedMhz"),
                "type": mem.get("MemoryDeviceType", ""),
                "part_number": mem.get("PartNumber", ""),
                "health": mem.get("Status", {}).get("Health", ""),
            }

        return {"modules": sorted(self._fetch_all(urls, parse), key=lambda x: x["id"])}

    @staticmethod
    def _ilo4_dimm(mem: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """iLO 4 HpMemory DIMM (SizeMB / DIMMStatus / DIMMType / MaximumFrequencyMHz)."""
        status = mem.get("DIMMStatus") or ""
        size = mem.get("SizeMB")
        if status in ("NotPresent", "") or not size:
            return None
        return {
            "id": mem.get("Id", ""),
            "name": mem.get("SocketLocator") or mem.get("Name", ""),
            "manufacturer": (mem.get("Manufacturer") or "").strip(),
            "capacity_mib": size,
            "speed_mhz": mem.get("MaximumFrequencyMHz"),
            "type": mem.get("DIMMType", ""),
            "part_number": (mem.get("PartNumber") or "").strip(),
            "health": _ILO4_DIMM_HEALTH.get(status, "" if status == "Unknown" else "Warning"),
        }

    def get_storage(self) -> Dict[str, Any]:
        """Return storage controllers and physical drives."""
        if self.bmc_type == "ilo":
            return self._ilo_storage()
        return self._dmtf_storage()

    def _dmtf_storage(self) -> Dict[str, Any]:
        path = self.paths["system"] + "/Storage"
        data = self._get(path)
        ctrl_urls = [m["@odata.id"] for m in data.get("Members", []) if m.get("@odata.id")]
        controllers = []

        for ctrl_url in ctrl_urls:
            try:
                ctrl = self._get(ctrl_url)
                ctrl_info = ctrl.get("StorageControllers", [{}])
                ctrl_model = ctrl_info[0].get("Model", "") if ctrl_info else ctrl.get("Name", "")
                drive_urls = [d["@odata.id"] for d in ctrl.get("Drives", []) if d.get("@odata.id")]

                def parse_drive(drive):
                    cap = drive.get("CapacityBytes", 0)
                    return {
                        "id": drive.get("Id", ""),
                        "name": drive.get("Name", ""),
                        "model": drive.get("Model", ""),
                        "manufacturer": drive.get("Manufacturer", ""),
                        "capacity_gb": round(cap / 1e9, 1) if cap else None,
                        "media_type": drive.get("MediaType", ""),
                        "protocol": drive.get("Protocol", ""),
                        "rpm": drive.get("RotationSpeedRPM"),
                        "serial": drive.get("SerialNumber", ""),
                        "health": drive.get("Status", {}).get("Health", ""),
                        "state": drive.get("Status", {}).get("State", ""),
                    }

                drives = sorted(self._fetch_all(drive_urls, parse_drive), key=lambda x: x["id"])
                controllers.append({
                    "id": ctrl.get("Id", ""),
                    "name": ctrl.get("Name", ""),
                    "model": ctrl_model,
                    "health": ctrl.get("Status", {}).get("Health", ""),
                    "drives": drives,
                })
            except Exception:
                pass

        return {"controllers": controllers}

    def _ilo_storage(self) -> Dict[str, Any]:
        """iLO: DMTF Storage (NVMe / direct-attached on iLO 5, everything on
        iLO 6) plus HPE SmartStorage array controllers (Smart Array on
        iLO 4/5). iLO 4 has no DMTF Storage collection at all."""
        try:
            controllers = self._dmtf_storage()["controllers"]
        except Exception:
            controllers = []
        dmtf_models = {c.get("model") for c in controllers if c.get("drives")}
        ss_path = ""
        try:
            ss_path = _odata((_hpe_oem(self._get(self.paths["system"])).get("Links") or {}).get("SmartStorage"))
        except Exception:
            pass
        ss_path = (ss_path or self.paths["system"] + "/SmartStorage").rstrip("/")
        try:
            arr = self._get(ss_path + "/ArrayControllers")
        except Exception:
            arr = {}

        def parse_drive(d):
            mib = d.get("CapacityMiB")
            loc = d.get("Location") or ""
            return {
                "id": d.get("Id", ""),
                "name": f"Drive {loc}" if loc else d.get("Name", ""),
                "model": (d.get("Model") or "").strip(),
                "manufacturer": "",
                "capacity_gb": round(mib * 1048576 / 1e9, 1) if mib else d.get("CapacityGB"),
                "media_type": d.get("MediaType", ""),
                "protocol": d.get("InterfaceType", ""),
                "rpm": d.get("RotationalSpeedRpm"),
                "serial": (d.get("SerialNumber") or "").strip(),
                "health": (d.get("Status") or {}).get("Health", ""),
                "state": (d.get("Status") or {}).get("State", ""),
            }

        for link in arr.get("Members") or []:
            try:
                ctrl_url = _odata(link)
                ctrl = self._get(ctrl_url)
                model = (ctrl.get("Model") or "").strip()
                if model and model in dmtf_models:
                    continue  # already listed through DMTF Storage
                drives_path = (_odata((ctrl.get("Links") or {}).get("PhysicalDrives"))
                               or ctrl_url.rstrip("/") + "/DiskDrives")
                try:
                    drive_urls = [_odata(d) for d in self._get(drives_path).get("Members") or [] if _odata(d)]
                except Exception:
                    drive_urls = []
                drives = sorted(self._fetch_all(drive_urls, parse_drive), key=lambda x: x["id"]) if drive_urls else []
                loc = ctrl.get("Location") or ""
                controllers.append({
                    "id": ctrl.get("Id", ""),
                    "name": f"{model} ({loc})" if model and loc else (model or ctrl.get("Name", "")),
                    "model": model,
                    "health": (ctrl.get("Status") or {}).get("Health", ""),
                    "drives": drives,
                })
            except Exception:
                continue
        return {"controllers": controllers}

    def get_firmware_inventory(self) -> Dict[str, Any]:
        """Return firmware inventory for all components."""
        try:
            data = self._get("/redfish/v1/UpdateService/FirmwareInventory")
        except Exception:
            if self.bmc_type == "ilo":
                return self._ilo4_firmware_inventory()   # iLO 4 has no UpdateService inventory
            return {"firmware": []}
        urls = [m["@odata.id"] for m in data.get("Members", []) if m.get("@odata.id")]

        def parse(fw):
            return {
                "id": fw.get("Id", ""),
                "name": fw.get("Name", ""),
                "version": fw.get("Version", ""),
                "updateable": fw.get("Updateable", False),
                "health": fw.get("Status", {}).get("Health", ""),
                "release_date": fw.get("ReleaseDate", ""),
            }

        items = self._fetch_all(urls, parse)
        return {"firmware": sorted(items, key=lambda x: x["name"])}

    def _ilo4_firmware_inventory(self) -> Dict[str, Any]:
        """iLO 4: Systems/1/FirmwareInventory, one resource whose "Current"
        object maps a category to [{Name, VersionString, Location}]."""
        try:
            data = self._get(self.paths["system"] + "/FirmwareInventory")
        except Exception:
            return {"firmware": []}
        items = []
        for cat, lst in (data.get("Current") or {}).items():
            lst = lst if isinstance(lst, list) else [lst]
            for i, fw in enumerate(lst):
                if not isinstance(fw, dict):
                    continue
                items.append({
                    "id": f"{cat}-{i}" if len(lst) > 1 else cat,
                    "name": fw.get("Name", cat),
                    "version": fw.get("VersionString", ""),
                    "updateable": False,
                    "health": "",
                    "release_date": "",
                    "location": fw.get("Location", ""),
                })
        return {"firmware": sorted(items, key=lambda x: x["name"])}

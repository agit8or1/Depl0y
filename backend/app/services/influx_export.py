"""InfluxDB metrics export (Integrations → Monitoring → InfluxDB Push).

A scheduler job (``influxdb_export`` in app.services.scheduler) calls
:func:`export_once` every ``interval_seconds``.  When the export is enabled it
builds InfluxDB line protocol from data the app already has and POSTs it to

* InfluxDB 2.x / 3.x / Cloud:  ``{url}/api/v2/write?org=…&bucket=…&precision=s``
  with ``Authorization: Token …``
* InfluxDB 1.x:                ``{url}/write?db=…[&rp=…]&precision=s`` with
  optional HTTP basic auth (username/password)

Data sources (no extra polling where the app already collects it):

* ``depl0y_node``    — ``proxmox_nodes`` rows kept fresh by the 1-minute node
  poll (CPU, memory, root disk, uptime, guest counts); network rates come
  from one ``rrddata`` read per online node, the only per-node call.
* ``depl0y_guest`` / ``depl0y_storage`` — one ``/cluster/resources`` call per
  active Proxmox host per export (the app keeps no stored copy of these).
* ``depl0y_bmc``     — the in-memory BMC status cache filled by the BMC poll.

Settings live in system setting ``influxdb_settings`` (JSON).  The token and
password are stored Fernet-encrypted (``enc:`` prefix) like other credentials;
values saved by older versions in plain text are still read.
"""
from __future__ import annotations

from app.core.errors import error_brief
import json
import logging
import math
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

import httpx

logger = logging.getLogger(__name__)

SETTING_KEY = "influxdb_settings"
SECRET_FIELDS = ("token", "password")
ENC_PREFIX = "enc:"
BATCH_LINES = 5000
HTTP_TIMEOUT = 10.0
MIN_INTERVAL = 10
MAX_INTERVAL = 3600
DEFAULT_INTERVAL = 60

DEFAULTS: Dict[str, Any] = {
    "enabled": False,
    "version": "v2",
    "host": "",
    "database": "",          # v2 bucket / v1 database (key kept for older saved settings)
    "org": "",
    "token": "",
    "username": "",
    "password": "",
    "retention_policy": "",
    "verify_tls": True,
    "interval_seconds": DEFAULT_INTERVAL,
}


# ── Settings ─────────────────────────────────────────────────────────────────

def encrypt_secret(value: str) -> str:
    from app.core.security import encrypt_data
    if not value or value.startswith(ENC_PREFIX):
        return value
    return ENC_PREFIX + encrypt_data(value)


def decrypt_secret(value: Optional[str]) -> str:
    """Decrypt an ``enc:`` value; plain text (older saves) is returned as-is."""
    if not value:
        return ""
    if not value.startswith(ENC_PREFIX):
        return value
    from app.core.security import decrypt_data
    try:
        return decrypt_data(value[len(ENC_PREFIX):])
    except Exception:
        logger.warning("InfluxDB export: stored secret could not be decrypted (ENCRYPTION_KEY changed?)")
        return ""


def clamp_interval(value: Any) -> int:
    try:
        v = int(value)
    except (TypeError, ValueError):
        return DEFAULT_INTERVAL
    return max(MIN_INTERVAL, min(MAX_INTERVAL, v))


def normalize(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Fill defaults for settings saved by any version.  Settings saved before
    the exporter existed have no ``version``: a token means 2.x, else 1.x."""
    raw = dict(raw or {})
    out = {**DEFAULTS, **{k: v for k, v in raw.items() if v is not None}}
    if "version" not in raw or raw.get("version") not in ("v1", "v2"):
        out["version"] = "v2" if raw.get("token") else ("v1" if raw.get("host") else "v2")
    out["enabled"] = bool(out.get("enabled"))
    out["verify_tls"] = bool(out.get("verify_tls", True))
    out["interval_seconds"] = clamp_interval(out.get("interval_seconds"))
    for k in ("host", "database", "org", "username", "retention_policy"):
        out[k] = (out.get(k) or "").strip()
    return out


def load_raw(db) -> Dict[str, Any]:
    from app.models.database import SystemSettings
    row = db.query(SystemSettings).filter(SystemSettings.key == SETTING_KEY).first()
    if not row or not row.value:
        return {}
    try:
        data = json.loads(row.value)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_settings_from(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Normalise ``raw`` and decrypt its secrets (never return this to a client)."""
    s = normalize(raw)
    for k in SECRET_FIELDS:
        s[k] = decrypt_secret(s.get(k))
    return s


def load_settings(db) -> Dict[str, Any]:
    """Stored settings, normalised, with secrets decrypted."""
    return load_settings_from(load_raw(db))


def mask_secret(value: str) -> str:
    if not value:
        return ""
    return "****" + value[-4:] if len(value) > 8 else "****"


def public_settings(db) -> Dict[str, Any]:
    """Settings for GET responses: secrets masked, plus ``configured``."""
    s = load_settings(db)
    for k in SECRET_FIELDS:
        s[k] = mask_secret(s[k])
    s["configured"] = bool(s["host"] and s["database"])
    return s


def is_masked(value: Optional[str]) -> bool:
    return bool(value) and value.startswith("****")


def missing_fields(s: Dict[str, Any]) -> List[str]:
    missing = [k for k in ("host", "database") if not s.get(k)]
    if s.get("version") == "v2":
        if not s.get("org"):
            missing.append("org")
        if not s.get("token"):
            missing.append("token")
    return missing


# ── Line protocol ────────────────────────────────────────────────────────────

def _clean(value: Any) -> str:
    # Line protocol has no escape for newlines in keys/tag values.
    return str(value).replace("\r", " ").replace("\n", " ")


def escape_measurement(name: str) -> str:
    return _clean(name).replace("\\", "\\\\").replace(",", "\\,").replace(" ", "\\ ")


def escape_key(key: Any) -> str:
    """Escape a tag key, tag value or field key."""
    return (_clean(key).replace("\\", "\\\\").replace(",", "\\,")
            .replace("=", "\\=").replace(" ", "\\ "))


def format_field_value(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return f"{value}i"
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return repr(value)
    s = _clean(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{s}"'


def format_line(measurement: str, tags: Dict[str, Any], fields: Dict[str, Any],
                timestamp: Optional[int] = None) -> Optional[str]:
    """One line of InfluxDB line protocol, or None if no field has a value.
    Tags with empty values are dropped (InfluxDB rejects them) and tags are
    sorted by key as InfluxDB recommends.  ``timestamp`` is in seconds."""
    tag_part = "".join(
        f",{escape_key(k)}={escape_key(v)}"
        for k, v in sorted(tags.items())
        if v is not None and str(v) != ""
    )
    field_items = []
    for k, v in fields.items():
        fv = format_field_value(v)
        if fv is not None:
            field_items.append(f"{escape_key(k)}={fv}")
    if not field_items:
        return None
    line = f"{escape_measurement(measurement)}{tag_part} {','.join(field_items)}"
    if timestamp is not None:
        line += f" {int(timestamp)}"
    return line


# ── Requests ─────────────────────────────────────────────────────────────────

def build_request(s: Dict[str, Any]) -> Tuple[str, Dict[str, str], Dict[str, str], Optional[Tuple[str, str]]]:
    """(url, query params, headers, basic auth) for a write with settings ``s``."""
    base = s["host"].rstrip("/")
    headers = {"Content-Type": "text/plain; charset=utf-8"}
    auth = None
    if s.get("version") == "v1":
        url = f"{base}/write"
        params = {"db": s["database"], "precision": "s"}
        if s.get("retention_policy"):
            params["rp"] = s["retention_policy"]
        if s.get("username"):
            auth = (s["username"], s.get("password") or "")
    else:
        url = f"{base}/api/v2/write"
        params = {"org": s.get("org", ""), "bucket": s["database"], "precision": "s"}
        headers["Authorization"] = f"Token {s.get('token', '')}"
    return url, params, headers, auth


def _batches(lines: List[str], size: Optional[int] = None) -> Iterable[List[str]]:
    size = size or BATCH_LINES
    for i in range(0, len(lines), size):
        yield lines[i:i + size]


def write_lines(s: Dict[str, Any], lines: List[str], client: Optional[httpx.Client] = None) -> Dict[str, Any]:
    """POST ``lines`` in batches.  Returns {"sent", "batches", "errors"}; never raises."""
    result = {"sent": 0, "batches": 0, "errors": []}
    if not lines:
        return result
    url, params, headers, auth = build_request(s)
    own = client is None
    if own:
        client = httpx.Client(verify=bool(s.get("verify_tls", True)), timeout=HTTP_TIMEOUT)
    try:
        for batch in _batches(lines):
            result["batches"] += 1
            try:
                resp = client.post(url, params=params, headers=headers, auth=auth,
                                   content="\n".join(batch).encode("utf-8"))
                if 200 <= resp.status_code < 300:
                    result["sent"] += len(batch)
                else:
                    result["errors"].append(f"HTTP {resp.status_code}: {resp.text[:200]}")
            except Exception as exc:
                result["errors"].append(error_brief(exc))
    finally:
        if own:
            client.close()
    return result


# ── Metric collection ────────────────────────────────────────────────────────

def _pct(used: Any, total: Any) -> Optional[float]:
    try:
        if used is None or not total:
            return None
        return round(float(used) / float(total) * 100.0, 2)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _num(v: Any) -> Optional[float]:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def _int(v: Any) -> Optional[int]:
    try:
        return None if v is None else int(v)
    except (TypeError, ValueError):
        return None


_HEALTH_CODE = {"ok": 0, "warning": 1, "critical": 2}


def node_lines(nodes, host_names: Dict[int, str], ts: int,
               net: Optional[Dict[Tuple[int, str], Dict[str, float]]] = None) -> List[str]:
    net = net or {}
    lines = []
    for n in nodes:
        online = (n.status or "") == "online"
        fields: Dict[str, Any] = {
            "online": 1 if online else 0,
            "cpu_pct": _num(n.cpu_usage) if online else None,
            "cpu_cores": _int(n.cpu_cores),
            "mem_used_bytes": _int(n.memory_used) if online else None,
            "mem_total_bytes": _int(n.memory_total),
            "mem_pct": _pct(n.memory_used, n.memory_total) if online else None,
            "disk_used_bytes": _int(n.disk_used) if online else None,
            "disk_total_bytes": _int(n.disk_total),
            "disk_pct": _pct(n.disk_used, n.disk_total) if online else None,
            "uptime_s": _int(n.uptime) if online else None,
            "vm_count": _int(n.vm_count),
            "lxc_count": _int(n.lxc_count),
        }
        rates = net.get((n.host_id, n.node_name)) or {}
        fields["net_in_bytes_per_s"] = rates.get("netin")
        fields["net_out_bytes_per_s"] = rates.get("netout")
        line = format_line("depl0y_node", {"host": host_names.get(n.host_id, str(n.host_id)),
                                           "node": n.node_name}, fields, ts)
        if line:
            lines.append(line)
    return lines


def resource_lines(host_name: str, resources: List[Dict[str, Any]], ts: int) -> List[str]:
    """Guest and storage lines from one /cluster/resources response."""
    lines = []
    for r in resources:
        rtype = r.get("type")
        if rtype in ("qemu", "lxc"):
            if r.get("template"):
                continue
            status = r.get("status") or "unknown"
            running = status == "running"
            fields = {
                "running": 1 if running else 0,
                "status": status,
                "cpu_pct": round(float(r.get("cpu") or 0) * 100.0, 2) if running else 0.0,
                "cpus": _num(r.get("maxcpu")),
                "mem_used_bytes": _int(r.get("mem")) if running else 0,
                "mem_total_bytes": _int(r.get("maxmem")),
                "mem_pct": _pct(r.get("mem"), r.get("maxmem")) if running else 0.0,
                "uptime_s": _int(r.get("uptime")) or 0,
                "net_in_bytes": _int(r.get("netin")),
                "net_out_bytes": _int(r.get("netout")),
                "disk_read_bytes": _int(r.get("diskread")),
                "disk_write_bytes": _int(r.get("diskwrite")),
            }
            tags = {"host": host_name, "node": r.get("node"), "vmid": r.get("vmid"),
                    "name": r.get("name"), "type": rtype}
            line = format_line("depl0y_guest", tags, fields, ts)
        elif rtype == "storage":
            fields = {
                "active": 1 if (r.get("status") == "available") else 0,
                "used_bytes": _int(r.get("disk")),
                "total_bytes": _int(r.get("maxdisk")),
                "used_pct": _pct(r.get("disk"), r.get("maxdisk")),
            }
            tags = {"host": host_name, "node": r.get("node"), "storage": r.get("storage"),
                    "plugin": r.get("plugintype"), "shared": "1" if r.get("shared") else "0"}
            line = format_line("depl0y_storage", tags, fields, ts)
        else:
            continue
        if line:
            lines.append(line)
    return lines


def bmc_lines(cache: Dict[str, Dict[str, Any]], names: Dict[str, str], ts: int) -> List[str]:
    lines = []
    for key, e in list(cache.items()):
        if not isinstance(e, dict):
            continue
        ok = not e.get("stale") and not e.get("error")
        health = (e.get("health") or "")
        power = (e.get("power_state") or "")
        fields: Dict[str, Any] = {
            "reachable": 1 if e.get("reachable", ok) and ok else 0,
            "stale": 1 if e.get("stale") else 0,
        }
        if ok:
            fields.update({
                "powered_on": (1 if power.lower() == "on" else 0) if power else None,
                "consumed_watts": _num(e.get("consumed_watts")),
                "max_temp_c": _num(e.get("max_temp_c")),
                "health_code": _HEALTH_CODE.get(health.lower(), -1) if health else None,
                "health": health or None,
            })
        tags = {"bmc": key, "kind": key.split(":", 1)[0], "name": names.get(key), "model": e.get("model")}
        line = format_line("depl0y_bmc", tags, fields, ts)
        if line:
            lines.append(line)
    return lines


def _bmc_names(db) -> Dict[str, str]:
    from app.models.database import PBSServer, ProxmoxHost, ProxmoxNode, StandaloneBMC
    names: Dict[str, str] = {}
    for prefix, model, attr in (("pve", ProxmoxHost, "name"), ("pbs", PBSServer, "name"),
                                ("standalone", StandaloneBMC, "name"), ("pve_node", ProxmoxNode, "node_name")):
        try:
            for row in db.query(model).all():
                names[f"{prefix}:{row.id}"] = getattr(row, attr)
        except Exception:
            pass
    return names


def _latest_rrd(rows: List[Dict[str, Any]]) -> Dict[str, float]:
    for row in reversed(rows or []):
        if row.get("netin") is not None or row.get("netout") is not None:
            return {k: float(row[k]) for k in ("netin", "netout") if row.get(k) is not None}
    return {}


def collect_lines(db, ts: Optional[int] = None) -> List[str]:
    """Every metric line for one export run.  Per-host Proxmox failures are
    logged and skipped so one unreachable cluster does not stop the rest."""
    from app.models.database import ProxmoxHost, ProxmoxNode

    ts = int(ts if ts is not None else time.time())
    hosts = db.query(ProxmoxHost).filter(ProxmoxHost.is_active == True).all()  # noqa: E712
    host_names = {h.id: h.name for h in db.query(ProxmoxHost).all()}
    nodes = db.query(ProxmoxNode).all()

    lines: List[str] = []
    net: Dict[Tuple[int, str], Dict[str, float]] = {}
    for host in hosts:
        try:
            from app.services.proxmox import ProxmoxService
            pve = ProxmoxService(host).proxmox
            lines.extend(resource_lines(host.name, pve.cluster.resources.get(), ts))
            for n in nodes:
                if n.host_id != host.id or n.status != "online":
                    continue
                try:
                    rrd = pve.nodes(n.node_name).rrddata.get(timeframe="hour", cf="AVERAGE")
                    net[(host.id, n.node_name)] = _latest_rrd(rrd)
                except Exception as exc:
                    logger.debug("InfluxDB export: rrddata %s/%s failed: %s", host.name, n.node_name, exc)
        except Exception as exc:
            logger.warning("InfluxDB export: Proxmox host %s skipped: %s", host.name, exc)

    lines[:0] = node_lines(nodes, host_names, ts, net)

    try:
        from app.api.idrac import bmc_status_cache
        lines.extend(bmc_lines(bmc_status_cache, _bmc_names(db), ts))
    except Exception as exc:
        logger.warning("InfluxDB export: BMC metrics skipped: %s", exc)
    return lines


# ── Entry points ─────────────────────────────────────────────────────────────

def export_once(db) -> Dict[str, Any]:
    """Run one export.  Disabled or incomplete settings → no requests at all."""
    s = load_settings(db)
    if not s["enabled"]:
        return {"skipped": "disabled"}
    missing = missing_fields(s)
    if missing:
        logger.warning("InfluxDB export enabled but not configured (missing: %s)", ", ".join(missing))
        return {"skipped": "incomplete", "missing": missing}
    lines = collect_lines(db)
    result = write_lines(s, lines)
    if result["errors"]:
        logger.warning("InfluxDB export: %d/%d lines written, errors: %s",
                       result["sent"], len(lines), "; ".join(result["errors"][:3]))
    else:
        logger.debug("InfluxDB export: %d lines in %d batch(es)", result["sent"], result["batches"])
    return result


def check_connection(s: Dict[str, Any]) -> Dict[str, Any]:
    """Write one point (measurement ``depl0y_connection_test``) with settings
    ``s`` (decrypted).  Proves URL, credentials, org/bucket/db and TLS."""
    missing = missing_fields(s)
    if missing:
        return {"success": False, "message": f"Missing: {', '.join(missing)}"}
    line = format_line("depl0y_connection_test", {"source": "depl0y"}, {"ok": 1}, int(time.time()))
    result = write_lines(s, [line])
    if result["errors"]:
        return {"success": False, "message": result["errors"][0]}
    return {"success": True, "message": f"Wrote a test point to {s['database']} ({s['version']})"}

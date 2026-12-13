"""Standalone power draw and energy-cost figures per node.

Energy comes from the BMC readings history (``bmc_readings``, kept 120 days)
when a node has enough of it, and otherwise from the same idle/load profile
interpolation the AI reports use (``NodePowerProfile`` + CPU utilisation).
Every figure says which of the two it came from.

Reads only: unlike ``ai_reports.power_cost`` this never creates the default
settings/profile rows, so a GET has no side effects.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from app.models.database import (
    BmcReading, NodeMetricSnapshot, NodePowerProfile, PowerCostSettings, ProxmoxHost, ProxmoxNode,
)
from app.core.timeutil import utcnow

DEFAULT_RATE = 0.12
DEFAULT_CURRENCY = "USD"
DEFAULT_IDLE_W = 120
DEFAULT_LOAD_W = 350
DAYS_PER_MONTH = 30          # same 30-day month as ai_reports.power_cost
MAX_GAP_SECONDS = 15 * 60    # readings further apart than this are a gap, not a line
MIN_MEASURED_HOURS = 1.0     # less BMC history than this falls back to the estimate


def integrate_readings(points: Iterable[Tuple[datetime, float]],
                       max_gap_seconds: float = MAX_GAP_SECONDS) -> Dict[str, Any]:
    """Time-weighted energy from (timestamp, watts) samples.

    Consecutive samples closer than ``max_gap_seconds`` are joined by the
    trapezoid rule; longer gaps (BMC unreachable, poller down) count as no
    data rather than being interpolated across. Returns energy_wh,
    covered_hours, avg_watts (None without any covered interval) and samples.
    """
    pts = sorted((t, float(w)) for t, w in points if t is not None and w is not None)
    energy_wh = 0.0
    covered_s = 0.0
    for (t0, w0), (t1, w1) in zip(pts, pts[1:]):
        dt = (t1 - t0).total_seconds()
        if 0 < dt <= max_gap_seconds:
            energy_wh += (w0 + w1) / 2.0 * dt / 3600.0
            covered_s += dt
    hours = covered_s / 3600.0
    return {
        "energy_wh": energy_wh,
        "covered_hours": hours,
        "avg_watts": (energy_wh / hours) if hours > 0 else None,
        "samples": len(pts),
    }


def estimate_watts(idle_watts: float, load_watts: float, utilization_pct: Optional[float]) -> float:
    """Linear idle→load interpolation on CPU utilisation (0-100, clamped)."""
    util = max(0.0, min(100.0, float(utilization_pct or 0))) / 100.0
    return float(idle_watts) + util * (float(load_watts) - float(idle_watts))


def energy_and_cost(avg_watts: float, rate_per_kwh: float) -> Dict[str, float]:
    """kWh and cost per day / 30-day month for a constant average draw."""
    kwh_day = float(avg_watts) * 24.0 / 1000.0
    kwh_month = kwh_day * DAYS_PER_MONTH
    return {
        "kwh_per_day": kwh_day,
        "kwh_per_month": kwh_month,
        "cost_per_day": kwh_day * rate_per_kwh,
        "cost_per_month": kwh_month * rate_per_kwh,
    }


# ── data access ───────────────────────────────────────────────────────────

def _settings(db: Session) -> Tuple[float, str]:
    row = db.query(PowerCostSettings).filter(PowerCostSettings.id == 1).first()
    if not row:
        return DEFAULT_RATE, DEFAULT_CURRENCY
    rate = row.electricity_rate_per_kwh
    return (float(rate) if rate is not None else DEFAULT_RATE), (row.currency or DEFAULT_CURRENCY)


def _profiles(db: Session) -> Tuple[Dict[int, NodePowerProfile], Optional[NodePowerProfile]]:
    per_node, default = {}, None
    for p in db.query(NodePowerProfile).all():
        if p.node_id is None:
            default = p
        else:
            per_node[p.node_id] = p
    return per_node, default


def _readings(db: Session, keys: Sequence[str], since: datetime) -> Dict[str, List[Tuple[datetime, float]]]:
    out: Dict[str, List[Tuple[datetime, float]]] = {k: [] for k in keys}
    if not keys:
        return out
    rows = (db.query(BmcReading.bmc_key, BmcReading.captured_at, BmcReading.consumed_watts)
            .filter(BmcReading.bmc_key.in_(list(keys)),
                    BmcReading.captured_at >= since,
                    BmcReading.reachable == True,  # noqa: E712
                    BmcReading.consumed_watts.isnot(None))
            .all())
    for key, at, watts in rows:
        out[key].append((at, watts))
    return out


def _cpu_history(db: Session, node_ids: Sequence[int], since: datetime) -> Dict[int, List[float]]:
    out: Dict[int, List[float]] = {}
    if not node_ids:
        return out
    rows = (db.query(NodeMetricSnapshot.node_id, NodeMetricSnapshot.cpu_pct)
            .filter(NodeMetricSnapshot.node_id.in_(list(node_ids)),
                    NodeMetricSnapshot.captured_at >= since,
                    NodeMetricSnapshot.cpu_pct.isnot(None))
            .all())
    for nid, cpu in rows:
        out.setdefault(nid, []).append(float(cpu))
    return out


def _live_watts(entry: Optional[Dict[str, Any]]) -> Optional[float]:
    if not entry or entry.get("stale"):
        return None
    w = entry.get("consumed_watts")
    try:
        return float(w) if w is not None else None
    except (TypeError, ValueError):
        return None


def _round(fig: Dict[str, float]) -> Dict[str, float]:
    return {k: round(v, 3 if k.startswith("kwh") else 2) for k, v in fig.items()}


# ── summary ───────────────────────────────────────────────────────────────

def build_summary(db: Session, nodes: Sequence[ProxmoxNode], bmc_cache: Dict[str, Any],
                  days: int = 30, include_other_bmcs: bool = True,
                  now: Optional[datetime] = None) -> Dict[str, Any]:
    """Per-node and total draw, energy and cost.

    ``nodes`` must already be limited to what the caller may see. A host-level
    BMC (``pve:<host_id>``) is attributed to a node only when that host has a
    single node, so one box is never counted twice. PBS and standalone BMCs
    (not tied to a Proxmox host) are added as measured-only rows when
    ``include_other_bmcs`` is set.
    """
    now = now or utcnow()
    since = now - timedelta(days=days)
    window_hours = days * 24.0
    rate, currency = _settings(db)
    per_node_profile, default_profile = _profiles(db)

    node_count: Dict[int, int] = {}
    for (hid,) in db.query(ProxmoxNode.host_id).all():
        node_count[hid] = node_count.get(hid, 0) + 1
    host_names = {h.id: h.name for h in db.query(ProxmoxHost.id, ProxmoxHost.name)}

    def keys_for(node):
        ks = [f"pve_node:{node.id}"]
        if node_count.get(node.host_id) == 1:
            ks.append(f"pve:{node.host_id}")
        return ks

    other_names: Dict[str, str] = {}
    if include_other_bmcs:
        from app.models.database import PBSServer, StandaloneBMC
        for i, name in db.query(PBSServer.id, PBSServer.name).filter(
                PBSServer.idrac_hostname.isnot(None), PBSServer.idrac_hostname != ""):
            other_names[f"pbs:{i}"] = name
        for i, name in db.query(StandaloneBMC.id, StandaloneBMC.name).filter(
                StandaloneBMC.is_active == True):  # noqa: E712
            other_names[f"standalone:{i}"] = name
    other_keys = list(other_names)

    all_keys = [k for n in nodes for k in keys_for(n)] + other_keys
    history = _readings(db, all_keys, since)
    cpu_hist = _cpu_history(db, [n.id for n in nodes], since)

    rows: List[Dict[str, Any]] = []
    for node in nodes:
        prof = per_node_profile.get(node.id) or default_profile
        idle = prof.idle_watts if prof else DEFAULT_IDLE_W
        load = prof.load_watts if prof else DEFAULT_LOAD_W
        profile_source = "node" if node.id in per_node_profile else ("default" if prof else "builtin")
        offline = (node.status or "").lower() == "offline"

        # Pick the BMC key with the most history (node-level first on a tie).
        key = None
        for k in keys_for(node):
            if k in bmc_cache or history.get(k):
                if key is None or len(history.get(k, [])) > len(history.get(key, [])):
                    key = k
        entry = bmc_cache.get(key) if key else None

        live = _live_watts(entry)
        if live is not None:
            current_w, current_src, current_basis = live, "measured", "bmc_live"
        elif offline:
            current_w, current_src, current_basis = 0.0, "estimated", "offline"
        else:
            current_w = estimate_watts(idle, load, node.cpu_usage)
            current_src, current_basis = "estimated", "cpu_now"

        integ = integrate_readings(history.get(key, [])) if key else integrate_readings([])
        if integ["avg_watts"] is not None and integ["covered_hours"] >= MIN_MEASURED_HOURS:
            avg_w, energy_src, energy_basis = integ["avg_watts"], "measured", "bmc_history"
        elif cpu_hist.get(node.id):
            hist = cpu_hist[node.id]
            avg_w = estimate_watts(idle, load, sum(hist) / len(hist))
            energy_src, energy_basis = "estimated", "cpu_history"
        elif offline:
            avg_w, energy_src, energy_basis = 0.0, "estimated", "offline"
        else:
            avg_w = estimate_watts(idle, load, node.cpu_usage)
            energy_src, energy_basis = "estimated", "cpu_now"

        rows.append({
            "kind": "pve_node",
            "node_id": node.id,
            "node_name": node.node_name,
            "host_id": node.host_id,
            "host_name": host_names.get(node.host_id),
            "status": node.status,
            "bmc_key": key,
            "power_state": (entry or {}).get("power_state"),
            "current_watts": round(current_w, 1),
            "current_source": current_src,
            "current_basis": current_basis,
            "avg_watts": round(avg_w, 1),
            "energy_source": energy_src,
            "energy_basis": energy_basis,
            "measured_hours": round(integ["covered_hours"], 2),
            "coverage_pct": round(min(100.0, integ["covered_hours"] / window_hours * 100.0), 1),
            "samples": integ["samples"],
            "utilization_pct": node.cpu_usage,
            "idle_watts": idle,
            "load_watts": load,
            "profile_source": profile_source,
            **_round(energy_and_cost(avg_w, rate)),
        })

    for key in other_keys:
        entry = bmc_cache.get(key)
        integ = integrate_readings(history.get(key, []))
        live = _live_watts(entry)
        measured = integ["avg_watts"] is not None and integ["covered_hours"] >= MIN_MEASURED_HOURS
        if live is None and not measured:
            continue   # no power data at all: nothing to estimate from
        avg_w = integ["avg_watts"] if measured else live
        rows.append({
            "kind": key.split(":", 1)[0],
            "node_id": None,
            "node_name": other_names[key],
            "host_id": None,
            "host_name": None,
            "status": None,
            "bmc_key": key,
            "power_state": (entry or {}).get("power_state"),
            "current_watts": round(live, 1) if live is not None else None,
            "current_source": "measured" if live is not None else "none",
            "current_basis": "bmc_live" if live is not None else None,
            "avg_watts": round(avg_w, 1),
            "energy_source": "measured",
            "energy_basis": "bmc_history" if measured else "bmc_live",
            "measured_hours": round(integ["covered_hours"], 2),
            "coverage_pct": round(min(100.0, integ["covered_hours"] / window_hours * 100.0), 1),
            "samples": integ["samples"],
            "utilization_pct": None,
            "idle_watts": None,
            "load_watts": None,
            "profile_source": None,
            **_round(energy_and_cost(avg_w, rate)),
        })

    totals = {
        "current_watts": round(sum(r["current_watts"] or 0 for r in rows), 1),
        "avg_watts": round(sum(r["avg_watts"] for r in rows), 1),
        "kwh_per_day": round(sum(r["kwh_per_day"] for r in rows), 3),
        "kwh_per_month": round(sum(r["kwh_per_month"] for r in rows), 3),
        "cost_per_day": round(sum(r["cost_per_day"] for r in rows), 2),
        "cost_per_month": round(sum(r["cost_per_month"] for r in rows), 2),
        "cost_per_year": round(sum(r["cost_per_month"] for r in rows) * 12.0, 2),
        "measured_current": sum(1 for r in rows if r["current_source"] == "measured"),
        "estimated_current": sum(1 for r in rows if r["current_source"] == "estimated"),
        "measured_energy": sum(1 for r in rows if r["energy_source"] == "measured"),
        "estimated_energy": sum(1 for r in rows if r["energy_source"] == "estimated"),
    }
    return {
        "generated_at": now.isoformat() + "Z",
        "window_days": days,
        "rate_per_kwh": rate,
        "currency": currency,
        "days_per_month": DAYS_PER_MONTH,
        "min_measured_hours": MIN_MEASURED_HOURS,
        "nodes": rows,
        "totals": totals,
    }

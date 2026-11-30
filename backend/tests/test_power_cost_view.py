"""Standalone power / energy-cost view: maths, source selection, endpoint."""
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.core.database import SessionLocal, engine
from app.core.security import create_access_token
from app.models.database import (
    Base, BmcReading, NodeMetricSnapshot, NodePowerProfile, PBSServer, PowerCostSettings, ProxmoxHost,
    ProxmoxNode, StandaloneBMC, User, UserHostPermission, UserRole,
)
from app.services.power_usage import (
    build_summary, energy_and_cost, estimate_watts, integrate_readings,
)

NOW = datetime(2026, 11, 30, 12, 0, 0)
T0 = NOW - timedelta(days=1)


# ── pure maths ────────────────────────────────────────────────────────────

def test_integrate_constant_power():
    pts = [(T0 + timedelta(minutes=2 * i), 200.0) for i in range(31)]   # one hour at 2-min polls
    r = integrate_readings(pts)
    assert r["covered_hours"] == pytest.approx(1.0)
    assert r["energy_wh"] == pytest.approx(200.0)
    assert r["avg_watts"] == pytest.approx(200.0)
    assert r["samples"] == 31


def test_integrate_is_time_weighted_trapezoid():
    # 100 W -> 300 W over 10 min, then 300 W flat for 50 min.
    pts = [(T0, 100.0), (T0 + timedelta(minutes=10), 300.0), (T0 + timedelta(minutes=60), 300.0)]
    r = integrate_readings(pts, max_gap_seconds=3600)
    assert r["energy_wh"] == pytest.approx(200 * 10 / 60 + 300 * 50 / 60)
    assert r["avg_watts"] == pytest.approx(r["energy_wh"] / 1.0)


def test_integrate_skips_gaps_and_sorts():
    pts = [(T0 + timedelta(minutes=2), 200.0), (T0, 200.0),
           (T0 + timedelta(hours=5), 1000.0), (T0 + timedelta(hours=5, minutes=2), 1000.0)]
    r = integrate_readings(pts)
    # Two 2-minute intervals; the 5-hour hole is neither energy nor coverage.
    assert r["covered_hours"] == pytest.approx(4 / 60)
    assert r["avg_watts"] == pytest.approx(600.0)


def test_integrate_empty_and_single_point():
    assert integrate_readings([])["avg_watts"] is None
    assert integrate_readings([(T0, 250.0)])["avg_watts"] is None


@pytest.mark.parametrize("util,watts", [(0, 120), (50, 235), (100, 350), (150, 350), (-5, 120), (None, 120)])
def test_estimate_watts_interpolates_and_clamps(util, watts):
    assert estimate_watts(120, 350, util) == pytest.approx(watts)


def test_energy_and_cost():
    f = energy_and_cost(250, 0.20)
    assert f["kwh_per_day"] == pytest.approx(6.0)
    assert f["kwh_per_month"] == pytest.approx(180.0)
    assert f["cost_per_day"] == pytest.approx(1.2)
    assert f["cost_per_month"] == pytest.approx(36.0)


# ── summary over a database ───────────────────────────────────────────────

@pytest.fixture
def db(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    for uid, name, role in ((1, "admin", UserRole.ADMIN), (2, "oper", UserRole.OPERATOR)):
        s.add(User(id=uid, username=name, email=f"{name}@example.com", hashed_password="x", role=role))
    s.add_all([ProxmoxHost(id=1, name="east", hostname="h1.invalid", username="root@pam", is_active=False),
               ProxmoxHost(id=2, name="west", hostname="h2.invalid", username="root@pam", is_active=False)])
    s.flush()
    s.add_all([
        UserHostPermission(user_id=2, host_id=1, can_view=True),
        # host 1: two nodes. n10 has BMC history, n11 has CPU history only.
        ProxmoxNode(id=10, host_id=1, node_name="pve-a", status="online", cpu_usage=40),
        ProxmoxNode(id=11, host_id=1, node_name="pve-b", status="online", cpu_usage=20),
        # host 2: one node, BMC configured at host level (pve:2), plus an offline node? no: single node.
        ProxmoxNode(id=20, host_id=2, node_name="pve-c", status="online", cpu_usage=0),
        PowerCostSettings(id=1, electricity_rate_per_kwh=0.25, currency="EUR"),
        NodePowerProfile(node_id=None, idle_watts=100, load_watts=300),
        NodePowerProfile(node_id=11, idle_watts=80, load_watts=280),
        PBSServer(id=1, name="pbs1", hostname="pbs.invalid", username="root@pam", idrac_hostname="pbs-bmc.invalid"),
        StandaloneBMC(id=1, name="firewall", idrac_hostname="fw.invalid", idrac_username="root",
                      idrac_password="x", idrac_type="idrac", is_active=True),
    ])
    # n10: 12 hours at 2-min polls, 150 W for the first 6 h then 250 W.
    for i in range(361):
        t = NOW - timedelta(hours=12) + timedelta(minutes=2 * i)
        s.add(BmcReading(bmc_key="pve_node:10", captured_at=t, reachable=True, consumed_watts=150.0 if i < 180 else 250.0))
    # an unreachable reading never counts
    s.add(BmcReading(bmc_key="pve_node:10", captured_at=NOW - timedelta(hours=13), reachable=False, consumed_watts=9999.0))
    # n11: CPU history averaging 50 %
    for i, cpu in enumerate((30.0, 70.0, 50.0)):
        s.add(NodeMetricSnapshot(node_id=11, captured_at=NOW - timedelta(hours=i + 1), cpu_pct=cpu))
    # host 2's BMC: only 30 minutes of history (below the 1 h minimum)
    for i in range(16):
        s.add(BmcReading(bmc_key="pve:2", captured_at=NOW - timedelta(minutes=2 * i), reachable=True, consumed_watts=400.0))
    # PBS BMC: 2 hours at 90 W
    for i in range(61):
        s.add(BmcReading(bmc_key="pbs:1", captured_at=NOW - timedelta(minutes=2 * i), reachable=True, consumed_watts=90.0))
    s.commit()
    yield s
    s.close()


CACHE = {
    "pve_node:10": {"consumed_watts": 260, "power_state": "On", "stale": False},
    "pve:2": {"consumed_watts": 410, "power_state": "On", "stale": True},   # stale: not live
    "pbs:1": {"consumed_watts": 95, "power_state": "On", "stale": False},
}


def _by(rows):
    return {r["bmc_key"] if r["kind"] != "pve_node" else r["node_name"]: r for r in rows}


def test_summary_sources_and_maths(db):
    nodes = db.query(ProxmoxNode).order_by(ProxmoxNode.id).all()
    out = build_summary(db, nodes, CACHE, days=1, now=NOW)
    assert out["currency"] == "EUR" and out["rate_per_kwh"] == 0.25
    rows = _by(out["nodes"])

    a = rows["pve-a"]   # measured both ways
    assert (a["current_source"], a["current_basis"], a["current_watts"]) == ("measured", "bmc_live", 260)
    assert a["energy_source"] == "measured" and a["energy_basis"] == "bmc_history"
    assert a["measured_hours"] == pytest.approx(12.0)
    assert a["coverage_pct"] == pytest.approx(50.0)
    # 179 two-minute intervals at 150 W, one 150->250 ramp, 180 at 250 W
    expected_wh = 150 * 358 / 60 + (150 + 250) / 2 * (2 / 60) + 250 * 360 / 60
    assert a["avg_watts"] == pytest.approx(expected_wh / 12, abs=0.05)
    assert a["kwh_per_day"] == pytest.approx(expected_wh / 12 * 24 / 1000, abs=1e-3)
    assert a["cost_per_month"] == pytest.approx(expected_wh / 12 * 24 / 1000 * 30 * 0.25, abs=0.01)

    b = rows["pve-b"]   # estimated: own profile, CPU history mean 50 %
    assert (b["current_source"], b["current_basis"]) == ("estimated", "cpu_now")
    assert b["current_watts"] == pytest.approx(80 + 0.2 * 200)
    assert (b["energy_source"], b["energy_basis"]) == ("estimated", "cpu_history")
    assert b["avg_watts"] == pytest.approx(180.0)
    assert b["profile_source"] == "node"
    assert b["kwh_per_day"] == pytest.approx(4.32)

    c = rows["pve-c"]   # single-node host: host BMC used, but too little history and stale live value
    assert c["bmc_key"] == "pve:2"
    assert c["current_source"] == "estimated" and c["current_watts"] == pytest.approx(100.0)
    assert c["energy_source"] == "estimated" and c["energy_basis"] == "cpu_now"
    assert c["measured_hours"] == pytest.approx(0.5)
    assert c["profile_source"] == "default"

    p = rows["pbs:1"]
    assert p["kind"] == "pbs" and p["node_name"] == "pbs1"
    assert p["energy_source"] == "measured" and p["avg_watts"] == pytest.approx(90.0)
    assert "standalone:1" not in rows   # no data at all -> not listed

    t = out["totals"]
    assert t["current_watts"] == pytest.approx(260 + 120 + 100 + 95)
    assert t["kwh_per_day"] == pytest.approx(sum(r["kwh_per_day"] for r in out["nodes"]), abs=1e-3)
    assert t["cost_per_year"] == pytest.approx(t["cost_per_month"] * 12, abs=0.05)
    assert (t["measured_energy"], t["estimated_energy"]) == (2, 2)
    assert (t["measured_current"], t["estimated_current"]) == (2, 2)


def test_host_bmc_not_shared_across_multi_node_host(db):
    db.add(BmcReading(bmc_key="pve:1", captured_at=NOW, reachable=True, consumed_watts=999.0))
    db.commit()
    nodes = db.query(ProxmoxNode).filter(ProxmoxNode.host_id == 1).all()
    out = build_summary(db, nodes, {"pve:1": {"consumed_watts": 999}}, days=1, now=NOW, include_other_bmcs=False)
    assert all(r["bmc_key"] != "pve:1" for r in out["nodes"])
    assert {r["kind"] for r in out["nodes"]} == {"pve_node"}


def test_offline_node_without_bmc_counts_zero(db):
    db.query(ProxmoxNode).filter(ProxmoxNode.id == 20).update({"status": "offline"})
    db.query(BmcReading).filter(BmcReading.bmc_key == "pve:2").delete()
    db.commit()
    node = db.query(ProxmoxNode).filter(ProxmoxNode.id == 20).all()
    r = build_summary(db, node, {}, days=1, now=NOW, include_other_bmcs=False)["nodes"][0]
    assert r["current_watts"] == 0 and r["current_basis"] == "offline"
    assert r["kwh_per_day"] == 0 and r["energy_basis"] == "offline"


def test_defaults_without_settings_rows_and_no_writes(db):
    db.query(PowerCostSettings).delete()
    db.query(NodePowerProfile).delete()
    db.commit()
    node = db.query(ProxmoxNode).filter(ProxmoxNode.id == 20).all()
    out = build_summary(db, node, {}, days=1, now=NOW, include_other_bmcs=False)
    assert out["rate_per_kwh"] == 0.12 and out["currency"] == "USD"
    assert out["nodes"][0]["profile_source"] == "builtin"
    assert db.query(PowerCostSettings).count() == 0 and db.query(NodePowerProfile).count() == 0


def test_window_excludes_older_readings(db):
    nodes = db.query(ProxmoxNode).filter(ProxmoxNode.id == 10).all()
    out = build_summary(db, nodes, {}, days=1, now=NOW + timedelta(hours=18), include_other_bmcs=False)
    # only the last 6 h (250 W) of n10's history fall inside the shifted window
    assert out["nodes"][0]["avg_watts"] == pytest.approx(250.0, abs=0.5)


# ── endpoint + per-host scoping ───────────────────────────────────────────

def _h(username):
    return {"Authorization": "Bearer " + create_access_token({"sub": username, "tv": 0})}


@pytest.fixture
def client(monkeypatch):
    from app.api import idrac
    from app.main import app
    monkeypatch.setattr(idrac, "bmc_status_cache", dict(CACHE))
    return TestClient(app)


def test_endpoint_scopes_nodes_to_users_hosts(client, db):
    r = client.get("/api/v1/power-cost/summary?days=120", headers=_h("oper"))
    assert r.status_code == 200
    names = {n["node_name"] for n in r.json()["nodes"]}
    assert names == {"pve-a", "pve-b", "pbs1"}
    admin = client.get("/api/v1/power-cost/summary", headers=_h("admin")).json()
    assert {n["node_name"] for n in admin["nodes"]} == {"pve-a", "pve-b", "pve-c", "pbs1"}


def test_endpoint_host_filter(client, db):
    assert client.get("/api/v1/power-cost/summary?host_id=2", headers=_h("oper")).status_code == 403
    r = client.get("/api/v1/power-cost/summary?host_id=1", headers=_h("oper")).json()
    assert {n["node_name"] for n in r["nodes"]} == {"pve-a", "pve-b"}   # PBS/standalone omitted


def test_endpoint_validates_window(client, db):
    assert client.get("/api/v1/power-cost/summary?days=0", headers=_h("admin")).status_code == 422
    assert client.get("/api/v1/power-cost/summary?days=121", headers=_h("admin")).status_code == 422
    assert client.get("/api/v1/power-cost/summary").status_code in (401, 403)

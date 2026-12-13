"""Alert rule dispatch: each external channel alone fires on trigger and on resolve.

No network: httpx.AsyncClient is replaced with a recorder.
"""
import asyncio
import json
import threading
import types

import pytest
from app.core.timeutil import utcnow

_RealThread = threading.Thread

import app.models.alert_models  # noqa: F401  (registers alert tables)
from app.core.database import SessionLocal, engine
from app.models.alert_models import AlertEvent, AlertRule
from app.models.database import Base, ProxmoxNode, SystemSettings, User, UserRole
from app.services import alert_engine as ae_mod
from app.services import webhook_dispatcher as wd

WEBHOOK_URL = "https://hooks.example.test/depl0y"
SLACK_URL = "https://hooks.slack.example.test/services/T000/B000/XXXXXXXXXXXX"
PD_URL = "https://events.pagerduty.com/v2/enqueue"


class _Resp:
    status_code = 202
    text = "ok"


class Recorder:
    def __init__(self):
        self.calls = []

    def client_factory(self, *a, **kw):
        rec = self

        class _Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def post(self, url, content=None, json=None, headers=None, timeout=None, **kw):
                body = json
                if content is not None:
                    import json as _json
                    body = _json.loads(content)
                rec.calls.append({"url": url, "body": body, "headers": headers or {}})
                return _Resp()

        return _Client()

    def to(self, url):
        return [c for c in self.calls if c["url"] == url]


class _SyncThread:
    """Run the dispatch 'thread' inline so tests are deterministic."""

    def __init__(self, target=None, args=(), kwargs=None, daemon=None, name=None):
        self._t, self._a, self._k = target, args, kwargs or {}

    def start(self):
        def run():
            self._t(*self._a, **self._k)
        # A real thread keeps asyncio.new_event_loop() off the test's loop, but
        # we join it before returning so the test sees every request.
        t = _RealThread(target=run)
        t.start()
        t.join(10)


@pytest.fixture
def rec(monkeypatch):
    r = Recorder()
    monkeypatch.setattr(wd.httpx, "AsyncClient", r.client_factory)
    monkeypatch.setattr(ae_mod, "threading", types.SimpleNamespace(Thread=_SyncThread))
    return r


@pytest.fixture
def db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    s.add(User(id=1, username="admin", email="a@example.com", hashed_password="x", role=UserRole.ADMIN))
    s.add(SystemSettings(key="webhooks", value=json.dumps([
        {"id": "wh1", "name": "t", "url": WEBHOOK_URL, "events": ["alert.fired", "alert.resolved"], "enabled": True},
    ])))
    s.add(SystemSettings(key="slack_webhook_url", value=SLACK_URL))
    s.add(SystemSettings(key="pagerduty_settings", value=json.dumps({"integration_key": "R0UTINGKEY1234567890"})))
    s.add(ProxmoxNode(id=1, host_id=1, node_name="pve1", status="online", cpu_usage=99))
    s.commit()
    yield s
    s.close()


def _rule(db, **flags):
    r = AlertRule(name="cpu", rule_type="node_cpu", threshold=90.0, enabled=True, cooldown_minutes=60,
                  notify_in_app=False, notify_webhook=False, notify_slack=False, notify_pagerduty=False)
    for k, v in flags.items():
        setattr(r, k, v)
    db.add(r)
    db.commit()
    return r


def _set_cpu(db, pct):
    n = db.query(ProxmoxNode).first()
    n.cpu_usage = pct
    db.commit()


@pytest.mark.parametrize("flag,url", [
    ("notify_webhook", WEBHOOK_URL),
    ("notify_slack", SLACK_URL),
    ("notify_pagerduty", PD_URL),
])
def test_each_channel_alone_dispatches_on_fire_and_resolve(db, rec, flag, url):
    rule = _rule(db, **{flag: True})
    engine_ = ae_mod.AlertEngine()

    engine_._evaluate_user_rule(db, rule)
    assert db.query(AlertEvent).filter(AlertEvent.acknowledged == False).count() == 1  # noqa: E712
    fired = rec.to(url)
    assert len(fired) == 1
    assert len(rec.calls) == 1, "only the ticked channel is used"

    # Condition clears → event auto-resolved and alert.resolved dispatched.
    _set_cpu(db, 10)
    engine_._evaluate_user_rule(db, rule)
    assert db.query(AlertEvent).filter(AlertEvent.acknowledged == False).count() == 0  # noqa: E712
    calls = rec.to(url)
    assert len(calls) == 2
    assert len(rec.calls) == 2

    if flag == "notify_webhook":
        assert calls[0]["body"]["event"] == "alert.fired"
        assert calls[1]["body"]["event"] == "alert.resolved"
    if flag == "notify_slack":
        assert "RESOLVED" in calls[1]["body"]["text"]
    if flag == "notify_pagerduty":
        trig, res = calls[0]["body"], calls[1]["body"]
        assert trig["event_action"] == "trigger" and res["event_action"] == "resolve"
        assert trig["routing_key"] == res["routing_key"] == "R0UTINGKEY1234567890"
        assert trig["dedup_key"] == res["dedup_key"] == f"user_rule:{rule.id}"
        # User rules page at the rule severity (warning) — not only on critical.
        assert trig["payload"]["severity"] == "warning"


def test_rule_without_external_channels_sends_nothing(db, rec):
    rule = _rule(db, notify_in_app=True)
    eng = ae_mod.AlertEngine()
    eng._evaluate_user_rule(db, rule)
    _set_cpu(db, 10)
    eng._evaluate_user_rule(db, rule)
    assert rec.calls == []


def test_pagerduty_rule_without_key_configured_sends_nothing(db, rec):
    db.query(SystemSettings).filter(SystemSettings.key == "pagerduty_settings").delete()
    db.commit()
    rule = _rule(db, notify_pagerduty=True)
    ae_mod.AlertEngine()._evaluate_user_rule(db, rule)
    assert rec.calls == []


def test_manual_acknowledge_resolves_pagerduty_incident(db, rec):
    rule = _rule(db, notify_pagerduty=True)
    eng = ae_mod.AlertEngine()
    eng._evaluate_user_rule(db, rule)
    ev = db.query(AlertEvent).first()
    ev.acknowledged = True
    db.commit()
    eng.dispatch_resolved_for_events(db, [ev])
    calls = rec.to(PD_URL)
    assert [c["body"]["event_action"] for c in calls] == ["trigger", "resolve"]
    assert calls[0]["body"]["dedup_key"] == calls[1]["body"]["dedup_key"]


def test_routing_key_prefers_routing_then_integration_then_legacy(db):
    d = wd.WebhookDispatcher()
    assert d.get_pagerduty_settings(db)["effective_routing_key"] == "R0UTINGKEY1234567890"
    row = db.query(SystemSettings).filter(SystemSettings.key == "pagerduty_settings").first()
    row.value = json.dumps({"integration_key": "INT", "routing_key": "ROUTE"})
    db.commit()
    assert d.get_pagerduty_settings(db)["effective_routing_key"] == "ROUTE"
    row.value = "{}"
    db.add(SystemSettings(key="pagerduty_routing_key", value="LEGACY"))
    db.commit()
    assert d.get_pagerduty_settings(db)["effective_routing_key"] == "LEGACY"


def test_builtin_pagerduty_decision_follows_integration_settings():
    decide = wd.WebhookDispatcher.builtin_pagerduty_decision
    defaults = {}
    assert decide("node_offline:3", "critical", defaults) == (True, "critical")
    assert decide("node_offline:3", "critical", {"alert_node_offline": False})[0] is False
    assert decide("backup_failed:1:pve1:UPID", "warning", defaults) == (True, "warning")
    assert decide("login_failures:1.2.3.4", "warning", defaults)[0] is False
    assert decide("storage_warning:1:pve1:local", "warning", defaults)[0] is False
    assert decide("vm_unexpected_stop:1:pve1:100", "warning", defaults)[0] is False
    assert decide("vm_unexpected_stop:1:pve1:100", "warning", {"severity_vm_stopped": "critical"}) == (True, "critical")
    assert decide("pbs_sync_fail:1:job", "critical", {"severity_critical": "error"}) == (True, "error")


def test_builtin_alert_resolve_goes_to_all_channels(db, rec):
    """Built-in alerts (channels=None) keep going to webhooks + Slack, and PD per settings."""
    asyncio.run(wd.dispatcher.dispatch_alert_event(
        db, event_type="alert.resolved", title="Node offline: pve1", message="back",
        severity="critical", dedup_key="node_offline:1",
    ))
    assert len(rec.to(WEBHOOK_URL)) == 1
    assert len(rec.to(SLACK_URL)) == 1
    pd = rec.to(PD_URL)
    assert len(pd) == 1 and pd[0]["body"]["event_action"] == "resolve"
    assert pd[0]["body"]["dedup_key"] == "node_offline:1"


# ── Unknown readings never resolve (or fire) ─────────────────────────────────

from datetime import datetime, timedelta  # noqa: E402

from app.models.database import PBSServer, ProxmoxHost  # noqa: E402


def _open_events(rule_key):
    s = SessionLocal()
    try:
        return s.query(AlertEvent).filter(AlertEvent.rule_key == rule_key,
                                          AlertEvent.acknowledged == False).count()  # noqa: E712
    finally:
        s.close()


def _resolves(rec, url=WEBHOOK_URL):
    return [c for c in rec.to(url) if c["body"].get("event") == "alert.resolved"
            or c["body"].get("event_action") == "resolve"]


def _node(db):
    return db.query(ProxmoxNode).first()


@pytest.mark.parametrize("break_reading", [
    lambda n: setattr(n, "status", "offline"),
    lambda n: setattr(n, "last_updated", utcnow() - timedelta(minutes=30)),
    lambda n: setattr(n, "cpu_usage", None),
], ids=["node-offline", "stale-poll", "missing-value"])
def test_node_rule_unreadable_is_unknown_then_clear_resolves_once(db, rec, break_reading):
    rule = _rule(db, notify_pagerduty=True)
    eng = ae_mod.AlertEngine()
    eng._evaluate_user_rule(db, rule)
    key = f"user_rule:{rule.id}"
    assert _open_events(key) == 1 and len(rec.to(PD_URL)) == 1

    break_reading(_node(db))
    db.commit()
    eng._alert_states.clear()                        # cooldown over: a re-fire would be possible
    eng._evaluate_user_rule(db, rule)
    eng._evaluate_user_rule(db, rule)
    assert _open_events(key) == 1, "unknown reading must not resolve"
    assert len(rec.calls) == 1, "unknown reading sends nothing (no resolve, no fire)"

    n = _node(db)
    n.status, n.last_updated, n.cpu_usage = "online", utcnow(), 10
    db.commit()
    eng._evaluate_user_rule(db, rule)
    assert _open_events(key) == 0
    assert len(_resolves(rec, PD_URL)) == 1
    eng._evaluate_user_rule(db, rule)                 # second clear reading
    assert len(_resolves(rec, PD_URL)) == 1, "no duplicate resolve"


def test_memory_rule_unknown_without_reading(db, rec):
    n = _node(db)
    n.memory_total, n.memory_used = 100, 99
    db.commit()
    rule = _rule(db, rule_type="node_memory", notify_webhook=True)
    eng = ae_mod.AlertEngine()
    eng._evaluate_user_rule(db, rule)
    assert _open_events(f"user_rule:{rule.id}") == 1
    n = _node(db)
    n.memory_total = None
    db.commit()
    eng._evaluate_user_rule(db, rule)
    assert _open_events(f"user_rule:{rule.id}") == 1 and _resolves(rec) == []


class _FakePVE:
    """Minimal proxmoxer stand-in for nodes.get(), storage, qemu and tasks."""

    def __init__(self, state):
        outer = self
        self.state = state

        class _Nodes:
            def get(self_inner):
                if outer.state.get("error"):
                    raise ConnectionError("endpoint unreachable")
                return [{"node": "pve1", "status": "online"}]

            def __call__(self_inner, name):
                return types.SimpleNamespace(
                    storage=types.SimpleNamespace(get=lambda **kw: outer._stores()),
                    qemu=types.SimpleNamespace(get=lambda: outer._vms()),
                    tasks=types.SimpleNamespace(get=lambda **kw: []),
                )
        self.nodes = _Nodes()

    def _stores(self):
        if self.state.get("error"):
            raise TimeoutError("timed out")
        return [{"storage": "local-lvm", "total": 100, "used": self.state["used"], "active": 1}]

    def _vms(self):
        if self.state.get("error"):
            raise TimeoutError("timed out")
        return [{"vmid": 100, "name": "web", "status": self.state["vm"]}]


@pytest.fixture
def fake_pve(monkeypatch):
    import app.services.proxmox as px
    state = {"used": 95, "vm": "stopped", "error": False}

    class _Svc:
        def __init__(self, host):
            self.proxmox = _FakePVE(state)

        def get_nodes(self):
            try:
                return self.proxmox.nodes.get()
            except Exception:
                return []
    monkeypatch.setattr(px, "ProxmoxService", _Svc)
    return state


def _host(db):
    db.add(ProxmoxHost(id=1, name="lab", hostname="pve.invalid", username="root@pam"))
    db.commit()


def test_storage_rule_endpoint_error_keeps_event_open(db, rec, fake_pve):
    _host(db)
    rule = _rule(db, rule_type="storage_usage", threshold=90.0, notify_slack=True)
    eng = ae_mod.AlertEngine()
    eng._evaluate_user_rule(db, rule)
    key = f"user_rule:{rule.id}"
    assert _open_events(key) == 1 and len(rec.to(SLACK_URL)) == 1

    fake_pve["error"] = True
    eng._alert_states.clear()
    eng._evaluate_user_rule(db, rule)
    assert _open_events(key) == 1 and len(rec.to(SLACK_URL)) == 1

    fake_pve.update(error=False, used=10)
    eng._evaluate_user_rule(db, rule)
    eng._evaluate_user_rule(db, rule)
    assert _open_events(key) == 0
    slack = rec.to(SLACK_URL)
    assert len(slack) == 2 and "RESOLVED" in slack[1]["body"]["text"]


def test_builtin_vm_stop_resolves_only_on_running_reading(db, rec, fake_pve):
    _host(db)
    eng = ae_mod.AlertEngine()
    eng._check_vm_stopped_unexpectedly(db)
    key = "vm_unexpected_stop:1:pve1:100"
    assert _open_events(key) == 1

    fake_pve["error"] = True
    eng._check_vm_stopped_unexpectedly(db)
    assert _open_events(key) == 1 and _resolves(rec) == []

    fake_pve.update(error=False, vm="running")
    eng._check_vm_stopped_unexpectedly(db)
    eng._check_vm_stopped_unexpectedly(db)
    assert _open_events(key) == 0 and len(_resolves(rec)) == 1


def test_builtin_pbs_sync_resolves_only_on_explicit_ok(db, rec, monkeypatch):
    import app.services.pbs as pbs_mod
    db.add(PBSServer(id=1, name="pbs", hostname="pbs.invalid", username="root@pam", password="x"))
    db.commit()
    state = {"jobs": [{"id": "job1", "last-run-state": "error: connection refused"}], "raise": False}

    class _PBS:
        def __init__(self, server):
            pass

        def get_sync_jobs(self):
            if state["raise"]:
                raise ConnectionError("unreachable")
            return state["jobs"]
    monkeypatch.setattr(pbs_mod, "PBSService", _PBS)
    eng = ae_mod.AlertEngine()
    eng._check_pbs_sync_failed(db)
    key = "pbs_sync_fail:1:job1"
    assert _open_events(key) == 1

    state["raise"] = True                                   # endpoint error
    eng._check_pbs_sync_failed(db)
    state.update({"raise": False, "jobs": [{"id": "job1"}]})  # no last-run-state reported
    eng._check_pbs_sync_failed(db)
    assert _open_events(key) == 1 and _resolves(rec) == []

    state["jobs"] = [{"id": "job1", "last-run-state": "OK"}]
    eng._check_pbs_sync_failed(db)
    eng._check_pbs_sync_failed(db)
    assert _open_events(key) == 0 and len(_resolves(rec)) == 1


def test_builtin_time_sync_resolves_only_on_successful_reading(db, rec, monkeypatch):
    from app.services import time_sync as ts
    target = ts.TimeTarget(kind="pve_node", id=1, label="pve1", address="10.0.0.1", drift_seconds=120.0,
                           ntp_enabled=True)
    monkeypatch.setattr(ts, "collect_all", lambda db_: [target])
    ts.check_drift_and_alert(db, threshold_seconds=30)
    key = "time_sync:pve_node:1"
    assert _open_events(key) == 1

    target.drift_seconds, target.error = None, "ssh timeout"
    ts.check_drift_and_alert(db, threshold_seconds=30)
    assert _open_events(key) == 1 and _resolves(rec) == []

    target.drift_seconds, target.error = 1.0, None
    ts.check_drift_and_alert(db, threshold_seconds=30)
    ts.check_drift_and_alert(db, threshold_seconds=30)
    assert _open_events(key) == 0 and len(_resolves(rec)) == 1


def test_time_sync_ntp_alert_needs_ntp_confirmed_on(db, rec, monkeypatch):
    from app.services import time_sync as ts
    target = ts.TimeTarget(kind="bmc", id=2, label="idrac", address="10.0.0.2", drift_seconds=0.5,
                           ntp_enabled=False)
    monkeypatch.setattr(ts, "collect_all", lambda db_: [target])
    ts.check_drift_and_alert(db, threshold_seconds=30)
    key = "time_sync:bmc:2"
    assert _open_events(key) == 1

    target.ntp_enabled = None                       # NTP state could not be read
    ts.check_drift_and_alert(db, threshold_seconds=30)
    assert _open_events(key) == 1 and _resolves(rec) == []

    target.ntp_enabled = True
    ts.check_drift_and_alert(db, threshold_seconds=30)
    ts.check_drift_and_alert(db, threshold_seconds=30)
    assert _open_events(key) == 0 and len(_resolves(rec)) == 1

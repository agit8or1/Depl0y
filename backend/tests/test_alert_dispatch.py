"""Alert rule dispatch: each external channel alone fires on trigger and on resolve.

No network: httpx.AsyncClient is replaced with a recorder.
"""
import asyncio
import json
import threading
import types

import pytest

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

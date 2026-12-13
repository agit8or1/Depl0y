"""Scheduled AI reports: next-run computation, validation, and delivery."""
import json
from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.database import SessionLocal, engine
from app.models.database import (
    Base, Notification, ReportRun, ReportSchedule, SystemSettings, User, UserRole,
)
from app.core.timeutil import utcnow
from app.services.ai_reports import delivery
from app.services.ai_reports import schedule as sm


# ── next-run computation ─────────────────────────────────────────────────────

def test_daily_keeps_anchor_time_of_day_without_drift():
    anchor = datetime(2026, 1, 1, 14, 5)
    # the 5-minute scheduler job ran a few minutes late
    assert sm.next_run("daily", None, anchor, datetime(2026, 1, 3, 14, 9)) == datetime(2026, 1, 4, 14, 5)
    assert sm.next_run("daily", None, anchor, anchor) == datetime(2026, 1, 2, 14, 5)
    # downtime: missed slots are skipped
    assert sm.next_run("daily", None, anchor, datetime(2026, 2, 10, 3, 0)) == datetime(2026, 2, 10, 14, 5)


def test_weekly_keeps_weekday():
    anchor = datetime(2026, 3, 2, 6, 0)  # Monday
    nxt = sm.next_run("weekly", None, anchor, datetime(2026, 3, 11, 0, 0))
    assert nxt == datetime(2026, 3, 16, 6, 0) and nxt.weekday() == 0
    assert sm.next_run("weekly", None, anchor, anchor) == datetime(2026, 3, 9, 6, 0)


def test_monthly_is_calendar_correct_including_month_end():
    jan31 = datetime(2026, 1, 31, 8, 30)
    feb = sm.next_run("monthly", None, jan31, jan31)
    assert feb == datetime(2026, 2, 28, 8, 30)
    mar = sm.next_run("monthly", None, jan31, feb)
    assert mar == datetime(2026, 3, 31, 8, 30)          # back to the 31st, not the 28th
    assert sm.next_run("monthly", None, jan31, mar) == datetime(2026, 4, 30, 8, 30)
    assert sm.next_run("monthly", None, datetime(2027, 12, 31), datetime(2028, 1, 31, 1)) == datetime(2028, 2, 29)
    assert sm.next_run("monthly", None, datetime(2026, 12, 15, 9), datetime(2026, 12, 15, 9, 2)) == datetime(2027, 1, 15, 9)
    # not "+30 days"
    assert sm.next_run("monthly", None, datetime(2026, 1, 1), datetime(2026, 1, 1)) == datetime(2026, 2, 1)


def test_cron_uses_expression_in_utc():
    after = datetime(2026, 11, 30, 10, 0)  # Monday
    assert sm.next_run("cron", "0 6 * * 1", after, after) == datetime(2026, 12, 7, 6, 0)
    assert sm.next_run("cron", "*/15 * * * *", after, after) == datetime(2026, 11, 30, 10, 15)
    assert sm.next_run("cron", "30 2 1 * *", after, after) == datetime(2026, 12, 1, 2, 30)
    # crontab day-of-week numbering: 0/7 = Sunday, 1-5 = Mon-Fri
    assert sm.next_run("cron", "0 9 * * 0", after, after) == datetime(2026, 12, 6, 9, 0)
    assert sm.next_run("cron", "0 9 * * 7", after, after) == datetime(2026, 12, 6, 9, 0)
    assert sm.next_run("cron", "0 9 * * 5-7", after, after) == datetime(2026, 12, 4, 9, 0)
    assert sm.next_run("cron", "0 9 * * sat", after, after) == datetime(2026, 12, 5, 9, 0)
    assert sm.next_run("cron", "0 9 * * */2", after, after) == datetime(2026, 12, 1, 9, 0)  # sun,tue,thu,sat
    assert sm.next_run("cron", "0 9 * * 1-5", datetime(2026, 12, 4, 10), datetime(2026, 12, 4, 10)) == datetime(2026, 12, 7, 9, 0)
    # exactly on a fire time → the next one, never the same instant again
    assert sm.next_run("cron", "0 * * * *", after, datetime(2026, 11, 30, 11, 0)) == datetime(2026, 11, 30, 12, 0)


@pytest.mark.parametrize("cadence,expr", [
    ("cron", None), ("cron", ""), ("cron", "61 * * * *"), ("cron", "* * *"), ("cron", "0 0 * * * *"), ("cron", "0 0 * * 8"),
    ("hourly", None), (None, None),
])
def test_invalid_schedules_rejected(cadence, expr):
    with pytest.raises(sm.ScheduleError):
        sm.validate(cadence, expr)


# ── API validation ───────────────────────────────────────────────────────────

@pytest.fixture
def db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    s.add(User(id=1, username="admin", email="a@example.com", hashed_password="x", role=UserRole.ADMIN))
    s.add(User(id=2, username="op", email="o@example.com", hashed_password="x", role=UserRole.OPERATOR))
    s.commit()
    yield s
    s.close()


def _client():
    from app.api import ai_reports
    from app.api.auth import require_admin
    app = FastAPI()
    app.include_router(ai_reports.router, prefix="/api/v1/ai-reports")

    def admin():
        s = SessionLocal()
        try:
            return s.query(User).filter(User.id == 1).first()
        finally:
            s.close()
    app.dependency_overrides[require_admin] = admin
    return TestClient(app)


def test_api_validates_cron_and_computes_next_run(db):
    c = _client()
    base = {"name": "n", "report_type": "health"}
    r = c.post("/api/v1/ai-reports/schedules", json={**base, "cadence": "cron", "cron_expr": "99 * * * *"})
    assert r.status_code == 422 and "cron_expr" in r.json()["detail"]
    r = c.post("/api/v1/ai-reports/schedules", json={**base, "cadence": "cron"})
    assert r.status_code == 422 and "required" in r.json()["detail"]
    assert c.post("/api/v1/ai-reports/schedules", json={**base, "cadence": "hourly"}).status_code == 422
    assert c.post("/api/v1/ai-reports/schedules", json={**base, "report_type": "nope"}).status_code == 422

    r = c.post("/api/v1/ai-reports/schedules", json={**base, "cadence": "cron", "cron_expr": "0 6 * * *",
                                                      "deliver_email": True, "email_to": "ops@example.com"})
    assert r.status_code == 201, r.text
    body = r.json()
    nxt = datetime.fromisoformat(body["next_run_at"])
    assert nxt.hour == 6 and nxt.minute == 0 and nxt > utcnow()
    assert body["deliver_email"] is True and body["email_to"] == "ops@example.com"

    sid = body["id"]
    assert c.patch(f"/api/v1/ai-reports/schedules/{sid}", json={"cron_expr": "bad"}).status_code == 422
    r = c.patch(f"/api/v1/ai-reports/schedules/{sid}", json={"cadence": "monthly"})
    assert r.status_code == 200
    row = SessionLocal().get(ReportSchedule, sid)
    assert row.next_run_at.day == row.created_at.day or row.created_at.day > 28


# ── Scheduler job + delivery ─────────────────────────────────────────────────

def _schedule(db, **kw):
    now = utcnow()
    s = ReportSchedule(name="Weekly health", report_type="health", scope_type="global", cadence="weekly",
                       enabled=True, created_by_user_id=2, created_at=now - timedelta(days=7, minutes=2),
                       next_run_at=now - timedelta(minutes=2), **kw)
    db.add(s)
    db.commit()
    return s


def test_due_schedule_runs_advances_and_delivers(db, monkeypatch):
    from app.services import scheduler
    from app.services.ai_reports import report_service

    sched = _schedule(db)
    created_at = sched.created_at
    hooks = {}

    def fake_generate(db_, **kw):
        run = ReportRun(title=kw["title"], report_type=kw["report_type"], scope_type="global", status="queued")
        db_.add(run)
        db_.commit()
        hooks["on_complete"] = kw["on_complete"]
        return run
    monkeypatch.setattr(report_service, "generate_report", fake_generate)
    delivered = []
    monkeypatch.setattr(delivery, "deliver_scheduled_report", lambda rid, sid: delivered.append((rid, sid)))

    scheduler.run_ai_report_schedules()

    s2 = SessionLocal()
    row = s2.get(ReportSchedule, sched.id)
    assert row.next_run_at == created_at + timedelta(days=14)   # anchored, not now + 7 days
    assert row.last_run_at is not None
    run = s2.query(ReportRun).one()
    hooks["on_complete"](run.id)
    assert delivered == [(run.id, sched.id)]


def test_report_service_calls_on_complete_even_when_generation_fails(db, monkeypatch):
    from app.services.ai_reports import report_service
    monkeypatch.setattr(report_service.data_collector, "collect_snapshot",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no data")))
    seen = []
    run = report_service.generate_report(db, user=None, report_type="health", run_async=False,
                                         on_complete=seen.append)
    assert seen == [run.id] and run.status == "failed"


def _finished_run(db, status="complete"):
    run = ReportRun(title="Weekly health (health)", report_type="health", scope_type="global", status=status,
                    findings_json=json.dumps([{"severity": "critical"}, {"severity": "warning"}, {"severity": "warning"}]),
                    ai_narrative_json=json.dumps({"executive_summary": "All good mostly."}),
                    rendered_markdown="# Report", rendered_html="<h1>Report</h1>",
                    error_message=None if status != "failed" else "boom")
    db.add(run)
    db.commit()
    return run


def test_delivery_in_app_always_and_opt_in_channels(db, monkeypatch):
    sched = _schedule(db, deliver_email=True, deliver_webhook=True, deliver_slack=True, email_to="a@x.test, b@x.test")
    run = _finished_run(db)
    db.add(SystemSettings(key="smtp_host", value="smtp.invalid"))
    db.add(SystemSettings(key="slack_webhook_url", value="https://hooks.slack.invalid/x"))
    db.commit()

    from app.services import mailer
    from app.services.webhook_dispatcher import dispatcher
    sent = {}
    monkeypatch.setattr(mailer, "send_email", lambda db_, subject, text, html=None, to=None: sent.setdefault("email", (subject, html, to)) and to)

    async def fake_dispatch(db_, event, payload, host_id=None):
        sent["webhook"] = (event, payload)

    async def fake_slack(url, text, blocks=None):
        sent["slack"] = (url, text)
        return True
    monkeypatch.setattr(dispatcher, "dispatch", fake_dispatch)
    monkeypatch.setattr(dispatcher, "send_slack_message", fake_slack)

    res = delivery.deliver_scheduled_report(run.id, sched.id)
    assert res == {"in_app": "sent", "email": "sent", "webhook": "sent", "slack": "sent"}

    notes = SessionLocal().query(Notification).all()
    assert {n.user_id for n in notes} == {1, 2}            # admins + schedule creator
    assert all(n.action_url == f"/ai-reports/{run.id}" and n.type == "success" for n in notes)
    assert "1 critical, 2 warning" in notes[0].message

    subject, html, to = sent["email"]
    assert "Scheduled report ready" in subject and html == "<h1>Report</h1>" and to == ["a@x.test", "b@x.test"]
    event, payload = sent["webhook"]
    assert event == "report.completed" and payload["report_id"] == run.id
    assert payload["findings"] == {"critical": 1, "warning": 2, "info": 0}
    assert sent["slack"][0] == "https://hooks.slack.invalid/x" and "All good mostly." in sent["slack"][1]


def test_delivery_skips_unconfigured_channels_and_reports_failures(db, monkeypatch):
    sched = _schedule(db, deliver_email=True, deliver_slack=True)
    run = _finished_run(db, status="failed")
    res = delivery.deliver_scheduled_report(run.id, sched.id)
    assert res["in_app"] == "sent"
    assert res["email"].startswith("skipped") and res["slack"].startswith("skipped")
    assert "webhook" not in res
    n = SessionLocal().query(Notification).first()
    assert n.type == "error" and "boom" in n.message


def test_delivery_email_failure_does_not_stop_other_channels(db, monkeypatch):
    sched = _schedule(db, deliver_email=True, deliver_webhook=True)
    run = _finished_run(db)
    db.add(SystemSettings(key="smtp_host", value="smtp.invalid"))
    db.commit()
    from app.services import mailer
    from app.services.webhook_dispatcher import dispatcher

    def boom(*a, **k):
        raise OSError("connection refused")
    monkeypatch.setattr(mailer, "send_email", boom)
    calls = []

    async def fake_dispatch(db_, event, payload, host_id=None):
        calls.append(event)
    monkeypatch.setattr(dispatcher, "dispatch", fake_dispatch)
    res = delivery.deliver_scheduled_report(run.id, sched.id)
    assert res["email"] == "failed: connection refused" and res["webhook"] == "sent" and calls == ["report.completed"]

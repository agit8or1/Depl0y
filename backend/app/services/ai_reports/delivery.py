"""Deliver a finished scheduled AI report.

Called by report_service once a run started from a ReportSchedule has
finished (complete, complete_ai_failed or failed):

* in-app notification — always, to every active admin and the schedule's
  creator;
* email — when ticked on the schedule and SMTP is configured (System
  Settings); recipients are the schedule's ``email_to`` or ``smtp_to``;
* generic webhooks — when ticked: event ``report.completed`` through the
  existing signed-webhook dispatcher (hooks subscribed to it or to all events);
* Slack — when ticked: the Slack incoming webhook from Integrations → Slack.

Each channel is independent: one failing is logged and does not stop the
others.  Returns {channel: "sent" | "skipped: …" | "failed: …"}.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


def _summary(run) -> Dict[str, Any]:
    counts: Counter = Counter()
    try:
        for f in json.loads(run.findings_json or "[]"):
            counts[(f.get("severity") or "info").lower()] += 1
    except Exception:
        pass
    exec_summary = ""
    try:
        exec_summary = (json.loads(run.ai_narrative_json or "null") or {}).get("executive_summary") or ""
    except Exception:
        pass
    return {"critical": counts.get("critical", 0), "warning": counts.get("warning", 0),
            "info": counts.get("info", 0), "executive_summary": exec_summary}


def _run_async(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def deliver(db, run, schedule) -> Dict[str, str]:
    from app.models.database import Notification, SystemSettings, User, UserRole

    results: Dict[str, str] = {}
    ok = run.status in ("complete", "complete_ai_failed")
    s = _summary(run)
    path = f"/ai-reports/{run.id}"
    counts = f"{s['critical']} critical, {s['warning']} warning, {s['info']} info finding(s)"
    if ok:
        title = f"Scheduled report ready: {run.title}"
        message = f"Schedule '{schedule.name}' finished. {counts}."
        if run.status == "complete_ai_failed":
            message += " The AI narrative failed; deterministic findings are included."
    else:
        title = f"Scheduled report failed: {run.title}"
        message = f"Schedule '{schedule.name}' failed: {run.error_message or 'unknown error'}"

    # In-app (always)
    try:
        recipients = {u.id for u in db.query(User).filter(User.is_active == True,  # noqa: E712
                                                          User.role == UserRole.ADMIN).all()}
        if schedule.created_by_user_id:
            recipients.add(schedule.created_by_user_id)
        for uid in recipients:
            db.add(Notification(user_id=uid, title=title[:255], message=message,
                                type="success" if ok else "error", action_url=path))
        db.commit()
        results["in_app"] = "sent"
    except Exception as exc:
        db.rollback()
        logger.error("Scheduled report %d: in-app notification failed: %s", run.id, exc)
        results["in_app"] = f"failed: {exc}"

    # Email
    if getattr(schedule, "deliver_email", False):
        from app.services import mailer
        if not mailer.smtp_configured(db):
            results["email"] = "skipped: SMTP not configured"
        else:
            try:
                to: Optional[List[str]] = [a.strip() for a in (schedule.email_to or "").split(",") if a.strip()] or None
                text = f"{message}\n\n{s['executive_summary']}\n\n{run.rendered_markdown or ''}".strip()
                html = run.rendered_html if ok and run.rendered_html else None
                sent_to = mailer.send_email(db, f"[Depl0y] {title}", text, html, to=to)
                results["email"] = "sent"
                logger.info("Scheduled report %d emailed to %s", run.id, ", ".join(sent_to))
            except Exception as exc:
                logger.error("Scheduled report %d: email failed: %s", run.id, exc)
                results["email"] = f"failed: {exc}"

    payload = {
        "report_id": run.id,
        "title": run.title,
        "report_type": run.report_type,
        "scope_type": run.scope_type,
        "scope_ref": run.scope_ref,
        "status": run.status,
        "schedule_id": schedule.id,
        "schedule_name": schedule.name,
        "findings": {k: s[k] for k in ("critical", "warning", "info")},
        "executive_summary": s["executive_summary"],
        "path": path,
        "error": run.error_message if not ok else None,
    }

    # Generic webhooks
    if getattr(schedule, "deliver_webhook", False):
        try:
            from app.services.webhook_dispatcher import dispatcher
            _run_async(dispatcher.dispatch(db, "report.completed", payload))
            results["webhook"] = "sent"
        except Exception as exc:
            logger.error("Scheduled report %d: webhook dispatch failed: %s", run.id, exc)
            results["webhook"] = f"failed: {exc}"

    # Slack
    if getattr(schedule, "deliver_slack", False):
        row = db.query(SystemSettings).filter(SystemSettings.key == "slack_webhook_url").first()
        if not row or not row.value:
            results["slack"] = "skipped: Slack not configured"
        else:
            try:
                from app.services.webhook_dispatcher import dispatcher
                emoji = ":bar_chart:" if ok else ":x:"
                text = f"{emoji} *{title}*\n{message}"
                if s["executive_summary"]:
                    text += f"\n>{s['executive_summary'][:1500]}"
                sent = _run_async(dispatcher.send_slack_message(row.value, text))
                results["slack"] = "sent" if sent else "failed: Slack returned an error"
            except Exception as exc:
                logger.error("Scheduled report %d: Slack failed: %s", run.id, exc)
                results["slack"] = f"failed: {exc}"

    logger.info("Scheduled report %d (schedule %d) delivery: %s", run.id, schedule.id, results)
    return results


def deliver_scheduled_report(run_id: int, schedule_id: int) -> Dict[str, str]:
    """Thread-safe entry point (own DB session)."""
    from app.core.database import SessionLocal
    from app.models.database import ReportRun, ReportSchedule

    db = SessionLocal()
    try:
        run = db.query(ReportRun).filter(ReportRun.id == run_id).first()
        schedule = db.query(ReportSchedule).filter(ReportSchedule.id == schedule_id).first()
        if not run or not schedule:
            logger.warning("Scheduled report delivery: run %s or schedule %s is gone", run_id, schedule_id)
            return {}
        return deliver(db, run, schedule)
    except Exception as exc:
        logger.error("Scheduled report delivery crashed for run %s: %s", run_id, exc)
        return {"error": str(exc)}
    finally:
        db.close()

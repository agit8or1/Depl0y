"""Next-run computation for scheduled AI reports.

All times are naive UTC, like the rest of the database.

* ``daily`` / ``weekly`` keep the time of day (and weekday) of the schedule's
  anchor — its creation time — so runs do not drift by the 5-minute polling
  delay of the scheduler job.
* ``monthly`` runs on the anchor's day of month; months without that day use
  their last day (anchor Jan 31 → Feb 28/29 → Mar 31 → Apr 30 …).
* ``cron`` uses APScheduler's CronTrigger (already a dependency) with a
  standard 5-field crontab expression, evaluated in UTC.  Day-of-week uses
  the crontab numbering (0 or 7 = Sunday).  When both day-of-month and
  day-of-week are restricted, both must match (APScheduler semantics; classic
  cron would fire on either).
"""
from __future__ import annotations

import calendar
from app.core.errors import InvalidInput
from datetime import datetime, timedelta, timezone
from typing import Optional

CADENCES = ("daily", "weekly", "monthly", "cron")


class ScheduleError(InvalidInput):
    """Invalid cadence / cron expression."""


_DOW_NAMES = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"]


def _dow_value(token: str) -> int:
    t = token.strip().lower()
    if t[:3] in _DOW_NAMES and (len(t) == 3 or t.isalpha()):
        return _DOW_NAMES.index(t[:3])
    v = int(t)
    if not 0 <= v <= 7:
        raise ValueError(f"day-of-week {v} out of range 0-7")
    return v % 7


def _translate_dow(field: str) -> str:
    """Standard cron day-of-week (0 or 7 = Sunday, 1 = Monday) → APScheduler.
    APScheduler numbers days from Monday = 0, so numbers are converted to
    names; steps and ranges are expanded first."""
    if field in ("*", "?"):
        return "*"
    days = set()
    for part in field.split(","):
        rng, _, step_s = part.partition("/")
        step = int(step_s) if step_s else 1
        if step < 1:
            raise ValueError("step must be >= 1")
        if rng in ("*", "?"):
            lo, hi = 0, 6
        elif "-" in rng:
            a, b = rng.split("-", 1)
            lo, hi = _dow_value(a), _dow_value(b)
            if b.strip() == "7":
                hi = 7
        else:
            lo = _dow_value(rng)
            hi = 6 if step_s else lo
        if hi < lo:
            raise ValueError(f"invalid day-of-week range '{rng}'")
        days.update(d % 7 for d in range(lo, hi + 1, step))
    if len(days) == 7:
        return "*"
    return ",".join(_DOW_NAMES[d] for d in sorted(days))


def _cron_trigger(expr: str):
    from apscheduler.triggers.cron import CronTrigger
    expr = (expr or "").strip()
    fields = expr.split()
    if len(fields) != 5:
        raise ScheduleError("cron_expr must have 5 fields: minute hour day-of-month month day-of-week")
    minute, hour, day, month, dow = fields
    try:
        return CronTrigger(minute=minute, hour=hour, day=day, month=month,
                           day_of_week=_translate_dow(dow), timezone=timezone.utc)
    except Exception as exc:
        raise ScheduleError(f"Invalid cron_expr '{expr}': {exc}") from None


def validate(cadence: Optional[str], cron_expr: Optional[str]) -> None:
    """Raise ScheduleError unless cadence (and cron_expr for 'cron') are valid."""
    if cadence not in CADENCES:
        raise ScheduleError(f"cadence must be one of: {', '.join(CADENCES)}")
    if cadence == "cron":
        if not (cron_expr or "").strip():
            raise ScheduleError("cron_expr is required when cadence is 'cron'")
        _cron_trigger(cron_expr)


def _add_months(anchor: datetime, months: int) -> datetime:
    y, m = divmod(anchor.month - 1 + months, 12)
    year, month = anchor.year + y, m + 1
    day = min(anchor.day, calendar.monthrange(year, month)[1])
    return anchor.replace(year=year, month=month, day=day)


def next_run(cadence: str, cron_expr: Optional[str], anchor: datetime, after: datetime) -> datetime:
    """The first run time strictly after ``after`` for a schedule anchored at ``anchor``."""
    validate(cadence, cron_expr)
    if cadence == "cron":
        start = (after + timedelta(seconds=1)).replace(tzinfo=timezone.utc)
        nxt = _cron_trigger(cron_expr).get_next_fire_time(None, start)
        if nxt is None:  # e.g. Feb 30 — valid syntax, never fires
            raise ScheduleError(f"cron_expr '{cron_expr}' never fires")
        return nxt.astimezone(timezone.utc).replace(tzinfo=None)

    if cadence in ("daily", "weekly"):
        step = timedelta(days=1 if cadence == "daily" else 7)
        if after < anchor:
            return anchor
        n = int((after - anchor) / step) + 1
        candidate = anchor + n * step
        while candidate <= after:  # float rounding guard
            candidate += step
        return candidate

    # monthly
    if after < anchor:
        return anchor
    months = (after.year - anchor.year) * 12 + (after.month - anchor.month)
    candidate = _add_months(anchor, months)
    while candidate <= after:
        months += 1
        candidate = _add_months(anchor, months)
    return candidate

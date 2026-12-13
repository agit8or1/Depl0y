"""Rescheduling jobs tolerates a job that is not scheduled yet, and nothing else.

remove_job() used to be wrapped in `except Exception: pass`; it now expects only
apscheduler's JobLookupError, so a real scheduler failure is no longer hidden.
"""
import pytest
from apscheduler.schedulers.background import BackgroundScheduler

from app.services import scheduler


@pytest.fixture
def fresh(monkeypatch):
    s = BackgroundScheduler()       # never started: add_job only records pending jobs
    monkeypatch.setattr(scheduler, "_scheduler", s)
    monkeypatch.setattr(scheduler, "_started", True)
    return s


def test_reschedule_bmc_poll_when_not_scheduled_yet(fresh):
    scheduler.reschedule_bmc_poll(5)
    assert fresh.get_job("bmc_poll") is not None
    scheduler.reschedule_bmc_poll(10)        # replaces the existing job
    assert len([j for j in fresh.get_jobs() if j.id == "bmc_poll"]) == 1


def test_reschedule_influxdb_export_when_not_scheduled_yet(fresh):
    scheduler.reschedule_influxdb_export(60)
    assert fresh.get_job("influxdb_export") is not None


def test_other_scheduler_errors_are_not_swallowed(fresh, monkeypatch):
    def broken(job_id, jobstore=None):
        raise RuntimeError("jobstore unavailable")
    monkeypatch.setattr(fresh, "remove_job", broken)
    with pytest.raises(RuntimeError):
        scheduler.reschedule_bmc_poll(5)

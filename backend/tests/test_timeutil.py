"""app.core.timeutil: drop-in replacements for the deprecated datetime.utcnow()/utcfromtimestamp()."""
import ast
import pathlib
from datetime import datetime, timezone

from app.core.timeutil import utcfromtimestamp, utcnow

APP = pathlib.Path(__file__).resolve().parents[1] / "app"


def test_utcnow_is_naive_utc_now():
    now = utcnow()
    assert now.tzinfo is None                      # same as datetime.utcnow(): naive
    assert abs((now - datetime.now(timezone.utc).replace(tzinfo=None)).total_seconds()) < 1
    # isoformat stays offset-free, so API output and stored values are unchanged
    assert "+" not in now.isoformat() and not now.isoformat().endswith("Z")


def test_utcfromtimestamp_matches_epoch_arithmetic():
    ts = 1_765_000_000
    dt = utcfromtimestamp(ts)
    assert dt.tzinfo is None
    assert dt == datetime(2025, 12, 6, 5, 46, 40)


def test_no_deprecated_utcnow_in_app_code():
    """utcnow()/utcfromtimestamp() on datetime are deprecated: use app.core.timeutil."""
    offenders = []
    for path in APP.rglob("*.py"):
        if path.name == "timeutil.py":
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Attribute) and node.attr in ("utcnow", "utcfromtimestamp") \
                    and isinstance(node.value, ast.Name):
                offenders.append(f"{path.relative_to(APP)}:{node.lineno} {node.value.id}.{node.attr}")
    assert not offenders, offenders


def test_startup_runs_through_lifespan_in_order(monkeypatch):
    """main.py moved from @app.on_event("startup") to a lifespan handler; the startup
    work must still run once, in the same order, when the app starts."""
    import app.services.alert_engine as ae
    import app.services.analysis_engine as an
    import app.services.scheduler as sch
    from fastapi.testclient import TestClient
    from app.main import app
    called = []
    monkeypatch.setattr(sch, "start_scheduler", lambda a, b: called.append("scheduler"))
    monkeypatch.setattr(ae.alert_engine, "start", lambda: called.append("alert"))
    monkeypatch.setattr(an.analysis_engine, "start", lambda: called.append("analysis"))
    with TestClient(app) as c:
        assert c.get("/health").status_code == 200
    assert called == ["scheduler", "alert", "analysis"]

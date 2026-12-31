"""An older updater may replace the code without updating app_version."""

import sqlite3
from contextlib import closing
from datetime import datetime

from app.api.system import get_system_info
from app.core.config import get_app_version, settings
from app.core.database import init_db, sync_installed_version
from app.models.database import SystemSettings
from sqlalchemy import create_engine
from sqlalchemy.orm import Session


def test_version_ignores_stale_db_metadata(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE system_settings (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO system_settings VALUES ('app_version', '2.2.140')")
        conn.commit()
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{path}")
    assert get_app_version() != "2.2.140"
    assert settings.APP_VERSION == get_app_version()


def test_sync_installed_version_repairs_old_metadata(tmp_path, monkeypatch):
    db_engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    SystemSettings.__table__.create(db_engine)
    monkeypatch.setattr("app.core.database.engine", db_engine)
    try:
        with Session(db_engine) as db:
            db.add(SystemSettings(key="app_version", value="2.2.140", description="Installed release"))
            db.add(SystemSettings(key="app_name", value="Custom name"))
            db.commit()
            row = db.query(SystemSettings).filter_by(key="app_version").one()
            old_id = row.id

        init_db()
        with Session(db_engine) as db:
            row = db.query(SystemSettings).filter_by(key="app_version").one()
            assert row.value == get_app_version()
            assert row.id == old_id
            assert row.description == "Installed release"
            assert db.query(SystemSettings).filter_by(key="app_name").one().value == "Custom name"
            stamp = datetime(2001, 1, 1)
            row.updated_at = stamp
            db.commit()

        sync_installed_version()
        with Session(db_engine) as db:
            assert db.query(SystemSettings).filter_by(key="app_version").one().updated_at == stamp
    finally:
        db_engine.dispose()


def test_sync_installed_version_creates_missing_row(tmp_path, monkeypatch):
    db_engine = create_engine(f"sqlite:///{tmp_path / 'fresh.db'}")
    SystemSettings.__table__.create(db_engine)
    monkeypatch.setattr("app.core.database.engine", db_engine)
    try:
        sync_installed_version()
        with Session(db_engine) as db:
            row = db.query(SystemSettings).filter_by(key="app_version").one()
            assert row.value == get_app_version()
            assert row.updated_at is not None
    finally:
        db_engine.dispose()


def test_info_reports_the_running_version(tmp_path):
    db_engine = create_engine(f"sqlite:///{tmp_path / 'info.db'}")
    SystemSettings.__table__.create(db_engine)
    try:
        with Session(db_engine) as db:
            assert get_system_info(db=db, current_user=None) == {
                "version": settings.APP_VERSION, "app_name": "Depl0y", "status": "running",
            }
            db.add(SystemSettings(key="app_version", value="1.9.0"))
            db.add(SystemSettings(key="app_name", value="Custom name"))
            db.commit()
            info = get_system_info(db=db, current_user=None)
            assert (info["version"], info["app_name"]) == (settings.APP_VERSION, "Custom name")
    finally:
        db_engine.dispose()

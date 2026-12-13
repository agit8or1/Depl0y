"""Temporary files and in-memory progress state never outlive the work they belong to.

- ISO upload processing removes the uploaded temp file even when the copy fails.
- ISO upload progress entries are dropped after a TTL and capped in number.
- The documentation PDF export deletes its temp PDF once the response is sent.
"""
import os
import tempfile
from unittest.mock import MagicMock

import pytest

from app.api import isos


@pytest.fixture(autouse=True)
def _clean_progress():
    isos.upload_progress.clear()
    yield
    isos.upload_progress.clear()


def test_failed_iso_processing_removes_the_temp_upload(tmp_path):
    fd, temp_path = tempfile.mkstemp(suffix=".iso")
    os.write(fd, b"x" * 4096)
    os.close(fd)
    storage_path = str(tmp_path / "missing-dir" / "out.iso")      # open() for writing fails
    isos.process_iso_file(temp_path, storage_path, "upload_1", 1, MagicMock())
    assert not os.path.exists(temp_path)
    entry = isos.upload_progress["upload_1"]
    assert entry["status"] == "error" and "finished_at" in entry


def test_successful_iso_processing_leaves_no_temp_file(tmp_path, monkeypatch):
    fd, temp_path = tempfile.mkstemp(suffix=".iso")
    os.write(fd, b"y" * 2048)
    os.close(fd)
    storage_path = str(tmp_path / "out.iso")
    session = MagicMock()
    monkeypatch.setattr("app.core.database.SessionLocal", lambda: session)
    isos.process_iso_file(temp_path, storage_path, "upload_2", 2, MagicMock())
    assert not os.path.exists(temp_path) and os.path.getsize(storage_path) == 2048
    assert isos.upload_progress["upload_2"]["status"] == "completed"


def test_progress_entries_expire_and_are_capped(monkeypatch):
    now = 1_000_000.0
    isos.upload_progress.update({
        "old_done": {"status": "completed", "finished_at": now - isos.UPLOAD_PROGRESS_TTL - 1},
        "recent_done": {"status": "error", "finished_at": now - 10},
        "running": {"status": "copying", "progress": 40},
    })
    isos._prune_upload_progress(now)
    assert set(isos.upload_progress) == {"recent_done", "running"}

    monkeypatch.setattr(isos, "UPLOAD_PROGRESS_MAX", 3)
    for i in range(5):
        isos.upload_progress[f"done{i}"] = {"status": "completed", "finished_at": now - 100 + i}
    isos._prune_upload_progress(now)
    assert len(isos.upload_progress) == 3
    assert "running" in isos.upload_progress            # in-progress entries are never dropped
    assert "done4" in isos.upload_progress              # the newest finished entries are kept


def test_docs_pdf_export_deletes_its_temp_file(monkeypatch):
    from app.core.database import engine
    from app.models.database import Base
    from fastapi.testclient import TestClient
    Base.metadata.create_all(bind=engine)
    from app.api import docs
    from app.api.auth import get_current_user
    from app.main import app

    written = []

    class FakeHTML:
        def __init__(self, string):
            pass

        def write_pdf(self, path):
            with open(path, "wb") as f:
                f.write(b"%PDF-1.4 test")
            written.append(path)

    monkeypatch.setattr(docs, "HTML", FakeHTML)
    app.dependency_overrides[get_current_user] = lambda: MagicMock(id=1, username="admin")
    try:
        r = TestClient(app).get("/api/v1/docs/download/pdf")
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    assert written and not os.path.exists(written[0])      # removed after the response


def test_remove_quietly_ignores_a_missing_file(tmp_path):
    from app.api.docs import _remove_quietly
    _remove_quietly(str(tmp_path / "never-existed.pdf"))

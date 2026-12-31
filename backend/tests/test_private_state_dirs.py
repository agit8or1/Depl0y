"""VM import work dirs and the Dell firmware catalog cache stay out of the shared /tmp.

2.2.131 and earlier used /tmp/depl0y-imports and /tmp/dell_firmware_catalog.xml.gz.
Another local user could create either first: swap the files of an import, feed a
forged catalog, or point the catalog download at another file through a symlink.
Both now live under UPLOAD_DIR (the service's own state directory) with mode 0700.
"""
import gzip
import inspect
import io
import os
import stat

import pytest

from app import main
from app.core.config import settings
from app.services import firmware_check as fw
from app.services import vm_import_service as vis


def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def test_paths_are_under_the_state_directory():
    assert vis.IMPORT_UPLOAD_DIR == os.path.join(settings.UPLOAD_DIR, "imports")
    assert fw.CATALOG_CACHE_PATH.startswith(settings.UPLOAD_DIR + os.sep)
    assert vis.IMPORT_UPLOAD_DIR != "/tmp/depl0y-imports"
    assert fw.CATALOG_CACHE_PATH != "/tmp/dell_firmware_catalog.xml.gz"


def test_import_dir_is_private_and_fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(vis, "IMPORT_UPLOAD_DIR", str(tmp_path / "imports"))
    job = vis.create_import_job()
    path = vis.new_import_dir(job)
    assert path == str(tmp_path / "imports" / job)
    assert _mode(tmp_path / "imports") == 0o700 and _mode(path) == 0o700
    with pytest.raises(FileExistsError):
        vis.new_import_dir(job)  # an existing path is never reused


def _catalog_gz(body: bytes) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb") as gz:
        gz.write(body)
    return buf.getvalue()


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


@pytest.fixture
def cache_dir(tmp_path, monkeypatch):
    d = tmp_path / "cache"
    monkeypatch.setattr(fw, "CATALOG_CACHE_DIR", str(d))
    monkeypatch.setattr(fw, "CATALOG_CACHE_PATH", str(d / "dell_firmware_catalog.xml.gz"))
    monkeypatch.setattr(fw, "_catalog", {})
    monkeypatch.setattr(fw, "_catalog_mtime", 0)
    return d


def test_download_uses_a_timeout_and_a_private_dir(cache_dir, monkeypatch):
    seen = {}

    def fake_urlopen(url, timeout=None):
        seen.update(url=url, timeout=timeout)
        return _Resp(_catalog_gz(b"<Manifest/>"))

    monkeypatch.setattr(fw.urllib.request, "urlopen", fake_urlopen)
    fw._download_catalog()
    assert seen == {"url": fw.CATALOG_URL, "timeout": fw.CATALOG_DOWNLOAD_TIMEOUT}
    assert _mode(cache_dir) == 0o700
    assert os.listdir(cache_dir) == ["dell_firmware_catalog.xml.gz"]  # no temp file left behind


def test_failed_download_leaves_no_partial_file(cache_dir, monkeypatch):
    def broken(url, timeout=None):
        raise OSError("network down")

    monkeypatch.setattr(fw.urllib.request, "urlopen", broken)
    with pytest.raises(OSError):
        fw._download_catalog()
    assert os.listdir(cache_dir) == []


BOMB = (b'<?xml version="1.0"?><!DOCTYPE m [<!ENTITY a "aaaaaaaaaa">'
        b'<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]><Manifest>&b;</Manifest>')


def test_catalog_parser_refuses_entity_declarations():
    from defusedxml import EntitiesForbidden
    with pytest.raises(EntitiesForbidden):
        for _ in fw.iterparse(io.BytesIO(BOMB), events=["end"]):
            pass


def test_catalog_with_entity_declarations_loads_nothing(cache_dir, monkeypatch):
    monkeypatch.setattr(fw.urllib.request, "urlopen", lambda url, timeout=None: _Resp(_catalog_gz(BOMB)))
    assert fw._load_catalog() == {}


def test_startup_closes_state_dirs_to_other_accounts(tmp_path, monkeypatch):
    state, logs = tmp_path / "state", tmp_path / "logs"
    state.mkdir(mode=0o755)
    logs.mkdir(mode=0o700)
    assert _mode(state) & 0o007
    monkeypatch.setattr(main, "STATE_DIRS", (str(state), str(logs), str(tmp_path / "missing")))
    main.restrict_state_dirs()
    assert _mode(state) & 0o007 == 0 and _mode(state) & 0o700 == 0o700
    assert _mode(logs) == 0o700


def test_startup_leaves_directories_of_other_owners_alone(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir(mode=0o755)
    before = _mode(state)
    monkeypatch.setattr(main, "STATE_DIRS", (str(state),))
    monkeypatch.setattr(main.os, "geteuid", lambda: os.getuid() + 1)
    main.restrict_state_dirs()
    assert before & 0o007 and _mode(state) == before


def test_startup_calls_it():
    assert main.STATE_DIRS == ("/var/lib/depl0y", "/var/log/depl0y")
    assert "restrict_state_dirs()" in inspect.getsource(main.startup_event)

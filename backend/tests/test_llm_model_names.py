"""Ollama model names reach shell commands run with sudo on LLM VMs.

Regression tests for a command injection fixed in 2.2.132: the model given to
POST /llm/ai-tune/{vm_id}/models/pull was shlex-quoted and then placed inside
an outer single-quoted `bash -c '...'`, so the quotes cancelled out and
`x;id` ran `id` as root on the VM. `embed_model` on /rag/install was not quoted
at all. Names are now validated against an allow-list and each shell layer is
quoted separately.
"""
import os
import shlex
import subprocess

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.api import llm
from app.core.database import SessionLocal, engine
from app.core.security import create_access_token
from app.models.database import Base, OSType, ProxmoxHost, User, UserRole, VirtualMachine

API = "/api/v1/llm/ai-tune"
VM = 7

PAYLOADS = [
    "x;id",
    "x' ; id ; '",
    "$(id)",
    "`id`",
    "x && id",
    "x|id",
    "x\nExecStartPre=/bin/sh -c id",
    "a b",
    "../../etc/passwd",
    "-rf",
    "",
    "   ",
    "x" * 201,
]


@pytest.mark.parametrize("name", PAYLOADS)
def test_unsafe_model_names_are_refused(name):
    with pytest.raises(HTTPException) as exc:
        llm._require_model_name(name)
    assert exc.value.status_code == 400


@pytest.mark.parametrize("entry", llm.OLLAMA_CATALOG, ids=lambda e: e["id"])
def test_every_catalog_model_is_accepted(entry):
    assert llm._require_model_name(entry["id"]) == entry["id"]


@pytest.mark.parametrize("name", ["nomic-embed-text", "hf.co/org/repo:Q4_K_M", "library/qwen3:8b"])
def test_registry_style_names_are_accepted(name):
    assert llm._require_model_name(f"  {name} ") == name


# ── the endpoints refuse before anything is started or anyone is contacted ──

@pytest.fixture
def client(monkeypatch):
    from app.core.config import settings
    from app.main import app
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    s.add(User(id=1, username="admin", email="admin@example.com", hashed_password="x", role=UserRole.ADMIN))
    s.add(ProxmoxHost(id=1, name="h1", hostname="h1.invalid", username="root@pam", is_active=False))
    s.flush()
    s.add(VirtualMachine(id=VM, name="llm", hostname="llm", proxmox_host_id=1, vmid=VM, os_type=OSType.UBUNTU,
                         cpu_cores=1, memory=512, disk_size=8, username="u", password="p", created_by=1,
                         ip_address="192.0.2.10"))
    s.commit()
    s.close()

    def no_ssh(*a, **k):
        raise AssertionError("SSH must not be attempted for a refused model name")

    class NoThread:
        def __init__(self, *a, **k):
            raise AssertionError("no background job may start for a refused model name")

    monkeypatch.setattr(llm, "ssh_connect", no_ssh)
    monkeypatch.setattr(llm._threading, "Thread", NoThread)
    return TestClient(app)


def _h():
    return {"Authorization": "Bearer " + create_access_token({"sub": "admin", "tv": 0})}


@pytest.mark.parametrize("name", ["x;id", "$(id)", "x\nExecStartPre=/bin/sh -c id"])
def test_pull_refuses_unsafe_model(client, name):
    r = client.post(f"{API}/{VM}/models/pull", json={"model": name}, headers=_h())
    assert r.status_code == 400, r.text


@pytest.mark.parametrize("name", ["x;id", "$(id)", "x\nExecStartPre=/bin/sh -c id"])
def test_rag_install_refuses_unsafe_embed_model(client, name):
    r = client.post(f"{API}/{VM}/rag/install", json={"embed_model": name}, headers=_h())
    assert r.status_code == 400, r.text


def test_delete_refuses_unsafe_model(client):
    r = client.delete(f"{API}/{VM}/models/x;id", headers=_h())
    assert r.status_code == 400, r.text


def test_conv_logs_limit_is_bounded(client):
    r = client.get(f"{API}/{VM}/conv-logs", params={"limit": 10**6}, headers=_h())
    assert r.status_code == 422


# ── the pull command keeps a hostile name as one argument even without validation ──

class _FakeChannel:
    def recv_exit_status(self):
        return 0

    def shutdown_write(self):
        pass


class _FakeStream:
    channel = _FakeChannel()

    def __init__(self, data=b""):
        self._data = data

    def read(self):
        return self._data

    def write(self, _):
        pass

    def flush(self):
        pass


# "x;id" is the payload that broke out of the old quoting; the second one checks
# that embedded single quotes survive both layers too.
@pytest.mark.parametrize("evil", ["x;id", "x' ; touch PWNED ; echo '"])
def test_pull_command_quotes_every_layer(monkeypatch, evil):
    sent = []

    class FakeClient:
        def exec_command(self, cmd, timeout=None):
            sent.append(cmd)
            return _FakeStream(), _FakeStream(b"EXIT:0\n"), _FakeStream()

        def close(self):
            pass

    monkeypatch.setattr(llm, "ssh_connect", lambda *a, **k: FakeClient())
    monkeypatch.setattr("time.sleep", lambda _s: None)
    llm._apply_jobs["t"] = {"status": "running", "output": "", "error": None}
    try:
        llm._run_pull_job("t", evil, "192.0.2.10", "u", None)
    finally:
        llm._apply_jobs.pop("t", None)

    # sudo -S bash -c <launch>  →  nohup bash -c <inner> > log 2>&1 &  →  ollama pull <model> ...
    outer = shlex.split(sent[0])
    assert outer[:3] == ["sudo", "-S", "bash"] and outer[3] == "-c" and len(outer) == 5
    launch = shlex.split(outer[4])
    assert launch[:3] == ["nohup", "bash", "-c"]
    inner = launch[3]
    lexer = shlex.shlex(inner, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    assert list(lexer)[:3] == ["ollama", "pull", evil]


@pytest.mark.parametrize("evil", ["x;touch PWNED", "x' ; touch PWNED ; echo '"])
def test_pull_inner_script_runs_safely_in_bash(monkeypatch, tmp_path, evil):
    """Execute the script the pull job builds, with a stub `ollama`: the payload
    must arrive as a single argument and nothing else may run."""
    sent = []

    class FakeClient:
        def exec_command(self, cmd, timeout=None):
            sent.append(cmd)
            return _FakeStream(), _FakeStream(b"EXIT:0\n"), _FakeStream()

        def close(self):
            pass

    monkeypatch.setattr(llm, "ssh_connect", lambda *a, **k: FakeClient())
    monkeypatch.setattr("time.sleep", lambda _s: None)
    llm._apply_jobs["t"] = {"status": "running", "output": "", "error": None}
    try:
        llm._run_pull_job("t", evil, "192.0.2.10", "u", None)
    finally:
        llm._apply_jobs.pop("t", None)
    inner = shlex.split(shlex.split(sent[0])[4])[3]  # the script nohup's bash runs
    stub = tmp_path / "ollama"
    stub.write_text('#!/bin/sh\nprintf "%s\\n" "$#" "$2"\n')
    stub.chmod(0o755)
    out = subprocess.run(["bash", "-c", inner], cwd=tmp_path, capture_output=True, text=True,
                         env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}, timeout=10).stdout
    assert out.splitlines() == ["2", evil, "EXIT:0"]
    assert not (tmp_path / "PWNED").exists()

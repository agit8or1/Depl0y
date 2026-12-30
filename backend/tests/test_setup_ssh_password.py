"""Cloud-image and cluster SSH setup (app/api/setup.py).

- The Proxmox root password must never be on a command line: `sshpass -p <pw>` shows
  it to every local user in the process list. It goes to sshpass in the environment
  (`sshpass -e`, variable SSHPASS). 2.2.132 and earlier used -p.
- The cluster setup's first check combined capture_output=True with stderr=STDOUT,
  which subprocess.run rejects with ValueError, so the endpoint always returned 500.
"""
import shlex
import subprocess
from types import SimpleNamespace

import pytest

from fastapi import HTTPException

from app.api import setup
from app.services import ssh_trust

PASSWORD = "S3cret-root-pw!"


class FakeQuery:
    def __init__(self, rows):
        self.rows = rows

    def first(self):
        return self.rows[0] if self.rows else None

    def filter(self, *_):
        return self

    def all(self):
        return self.rows


class FakeDB:
    def __init__(self, hosts, nodes):
        self.data = {setup.ProxmoxHost: hosts, setup.ProxmoxNode: nodes}

    def query(self, model):
        return FakeQuery(self.data[model])


class FakeRun:
    """Stands in for subprocess.run and answers as a Proxmox host where key setup succeeds."""

    def __init__(self):
        self.calls, self.installed = [], False

    def __call__(self, argv, **kw):
        self.calls.append((list(argv), kw))
        if argv[0] == "sshpass":
            self.installed = True
            return subprocess.CompletedProcess(argv, 0, "SSH_SETUP_COMPLETE\n", "")
        if self.installed:
            return subprocess.CompletedProcess(argv, 0, "SSH_CONFIGURED VERIFIED\n", "")
        return subprocess.CompletedProcess(argv, 255, "", "Permission denied")  # not set up yet

    def sshpass_calls(self):
        return [(a, kw) for a, kw in self.calls if a[0] == "sshpass"]


@pytest.fixture
def fake(monkeypatch, tmp_path):
    run = FakeRun()
    (tmp_path / "id_rsa").write_text("private")
    (tmp_path / "id_rsa.pub").write_text("ssh-rsa AAAA it's a test\n")
    monkeypatch.setattr(setup, "SSH_KEY", str(tmp_path / "id_rsa"))
    monkeypatch.setattr(setup, "ssh_address", lambda host: "pve.example.net")
    monkeypatch.setattr(setup.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(ssh_trust, "openssh_options", lambda host, *a, **k: ["-o", "StrictHostKeyChecking=yes"])
    monkeypatch.setattr(subprocess, "run", run)
    return run


def assert_password_only_in_environment(run):
    assert run.sshpass_calls(), "the password was never used"
    for argv, kw in run.calls:
        assert not any(PASSWORD in str(a) for a in argv), f"password on a command line: {argv}"
    for argv, kw in run.sshpass_calls():
        assert argv[1] == "-e"
        assert kw["env"]["SSHPASS"] == PASSWORD


def test_cloud_image_setup_keeps_the_password_off_the_command_line(fake):
    db = FakeDB([SimpleNamespace(id=1)], [])
    result = setup.enable_cloud_images(setup.CloudImageSetupRequest(proxmox_password=PASSWORD), db, None)
    assert result["success"] is True and result["already_configured"] is False
    assert_password_only_in_environment(fake)


def test_the_public_key_is_one_quoted_word(fake):
    db = FakeDB([SimpleNamespace(id=1)], [])
    setup.enable_cloud_images(setup.CloudImageSetupRequest(proxmox_password=PASSWORD), db, None)
    [(argv, _)] = fake.sshpass_calls()
    assert "ssh-rsa AAAA it's a test" in shlex.split(argv[-1])


def test_cluster_setup_runs_and_keeps_the_password_off_the_command_line(fake):
    nodes = [SimpleNamespace(node_name="pve1"), SimpleNamespace(node_name="pve2")]
    db = FakeDB([SimpleNamespace(id=1)], nodes)
    result = setup.enable_proxmox_cluster_ssh(setup.ProxmoxClusterSSHRequest(proxmox_password=PASSWORD), db, None)
    assert result["success"] is True and result["already_configured"] is False
    assert_password_only_in_environment(fake)
    [(argv, _)] = fake.sshpass_calls()
    words = shlex.split(argv[-1])
    assert words[:2] == ["bash", "-c"] and words[3:] == ["depl0y-setup", "pve1", "pve2"]


def test_the_cluster_script_is_valid_shell():
    assert subprocess.run(["bash", "-n"], input=setup._CLUSTER_KEYS_SCRIPT, text=True, capture_output=True).returncode == 0


def test_a_malformed_node_name_runs_nothing(fake):
    nodes = [SimpleNamespace(node_name="pve1"), SimpleNamespace(node_name="pve2;id")]
    with pytest.raises(HTTPException):
        setup.enable_proxmox_cluster_ssh(setup.ProxmoxClusterSSHRequest(proxmox_password=PASSWORD),
                                         FakeDB([SimpleNamespace(id=1)], nodes), None)
    assert fake.calls == []


def test_real_subprocess_rejects_the_old_argument_combination():
    # What the cluster check used to pass: it can never have run.
    with pytest.raises(ValueError):
        subprocess.run(["true"], capture_output=True, stderr=subprocess.STDOUT)

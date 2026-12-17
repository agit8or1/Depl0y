"""Cloud-image and cluster SSH setup (app/api/setup.py).

- The Proxmox root password must never be on a command line: `sshpass -p <pw>` shows
  it to every local user in the process list. It goes to sshpass in the environment
  (`sshpass -e`, variable SSHPASS). 2.2.132 and earlier used -p.
- The cluster setup's first check combined capture_output=True with stderr=STDOUT,
  which subprocess.run rejects with ValueError, so the endpoint always returned 500.
"""
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.api import setup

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
    """Stands in for subprocess.run: validates arguments like the real one and
    answers each ssh command as a Proxmox host where key setup succeeds."""

    def __init__(self):
        self.calls = []

    def __call__(self, argv, **kw):
        if kw.get("capture_output") and ("stdout" in kw or "stderr" in kw):
            raise ValueError("stdout and stderr arguments may not be used with capture_output.")
        self.calls.append((list(argv), kw))
        last = argv[-1]
        if argv[0] == "/usr/bin/which":
            return subprocess.CompletedProcess(argv, 0, "/usr/bin/sshpass\n", "")
        if argv[0] == "/usr/bin/sshpass":
            return subprocess.CompletedProcess(argv, 0, "SSH_SETUP_COMPLETE\n", "")
        if last.endswith("echo SSH_CONFIGURED"):
            return subprocess.CompletedProcess(argv, 0, "SSH_CONFIGURED\n", "")
        if last.endswith("echo VERIFIED"):
            return subprocess.CompletedProcess(argv, 0, "VERIFIED\n", "")
        return subprocess.CompletedProcess(argv, 255, "", "Permission denied")  # not set up yet

    def sshpass_calls(self):
        return [(a, kw) for a, kw in self.calls if a[0] == "/usr/bin/sshpass"]


@pytest.fixture
def fake():
    run = FakeRun()
    with patch.object(setup.subprocess, "run", run), \
         patch.object(setup, "ssh_address", lambda host: "pve.example.net"), \
         patch.object(setup, "openssh_options", lambda host: ["-o", "StrictHostKeyChecking=yes"]), \
         patch.object(setup, "pve_hop_options", lambda node: "-o BatchMode=yes"), \
         patch.object(setup.os.path, "exists", lambda path: True):
        yield run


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


def test_cloud_image_setup_fallback_also_uses_the_environment(fake):
    first = {"done": False}
    real_call = fake.__call__

    def copy_id_fails(argv, **kw):
        if argv[0] == "/usr/bin/sshpass" and "/usr/bin/ssh-copy-id" in argv and not first["done"]:
            first["done"] = True
            fake.calls.append((list(argv), kw))
            return subprocess.CompletedProcess(argv, 1, "", "ssh-copy-id failed")
        return real_call(argv, **kw)

    with patch.object(setup.subprocess, "run", copy_id_fails), \
         patch("builtins.open", lambda *a, **k: __import__("io").StringIO("ssh-rsa AAAA test\n")):
        setup.enable_cloud_images(setup.CloudImageSetupRequest(proxmox_password=PASSWORD),
                                  FakeDB([SimpleNamespace(id=1)], []), None)
    assert len(fake.sshpass_calls()) == 2  # ssh-copy-id, then the authorized_keys fallback
    assert_password_only_in_environment(fake)


def test_cluster_setup_runs_and_keeps_the_password_off_the_command_line(fake):
    nodes = [SimpleNamespace(node_name="pve1"), SimpleNamespace(node_name="pve2")]
    db = FakeDB([SimpleNamespace(id=1)], nodes)
    result = setup.enable_proxmox_cluster_ssh(setup.ProxmoxClusterSSHRequest(proxmox_password=PASSWORD), db, None)
    assert result["success"] is True and result["already_configured"] is False
    assert_password_only_in_environment(fake)


def test_real_subprocess_rejects_the_old_argument_combination():
    # What the cluster check used to pass: it can never have run.
    with pytest.raises(ValueError):
        subprocess.run(["true"], capture_output=True, stderr=subprocess.STDOUT)

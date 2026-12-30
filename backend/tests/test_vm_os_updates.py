"""VM OS updates (app.services.updates + app.api.updates): apt and dnf check/apply over a
simulated SSH session, output stored on the UpdateLog and polled by the page."""
import asyncio
from types import SimpleNamespace

import pytest
from fastapi import BackgroundTasks, HTTPException

from app.core.database import SessionLocal, engine
from app.core.security import encrypt_data
from app.models.database import (
    Base, OSType, ProxmoxHost, UpdateLog, User, UserRole, VirtualMachine, VmScanCache,
)
from app.services import updates
from app.services.updates import UpdateService, _count_upgradable

# ── real-looking command output ─────────────────────────────────────────────

APT_LIST = """Listing... Done
libssl3/jammy-updates,jammy-security 3.0.2-0ubuntu1.18 amd64 [upgradable from: 3.0.2-0ubuntu1.15]
openssl/jammy-updates,jammy-security 3.0.2-0ubuntu1.18 amd64 [upgradable from: 3.0.2-0ubuntu1.15]
tzdata/jammy-updates 2024a-0ubuntu0.22.04.1 all [upgradable from: 2024a-0ubuntu0.22.04]
"""

DNF_LIST = """Last metadata expiration check: 0:41:12 ago on Tue 01 Dec 2026 09:18:44 AM UTC.
Available Upgrades
kernel.x86_64                         5.14.0-427.13.1.el9_4             baseos
openssl-libs.x86_64                   1:3.0.7-27.el9                    baseos
python3-setuptools-wheel-very-long-package-name.noarch
                                      53.0.0-12.el9_4.1                 baseos
"""

YUM_LIST = """Loaded plugins: fastestmirror
Loading mirror speeds from cached hostfile
 * base: mirror.example.invalid
Updated Packages
bash.x86_64                     4.2.46-35.el7_9                updates
"""

APT_UPGRADE = [
    "Reading package lists...\n", "Building dependency tree...\n", "Reading state information...\n",
    "Calculating upgrade...\n", "The following packages will be upgraded:\n", "  libssl3 openssl\n",
    "Unpacking openssl (3.0.2-0ubuntu1.18) over (3.0.2-0ubuntu1.15) ...\n",
    "Setting up libssl3:amd64 (3.0.2-0ubuntu1.18) ...\n", "Setting up openssl (3.0.2-0ubuntu1.18) ...\n",
    "Processing triggers for libc-bin (2.35-0ubuntu3.8) ...\n",
]

DNF_UPGRADE = [
    "Dependencies resolved.\n", "Upgrading:\n", " kernel  x86_64  5.14.0-427.13.1.el9_4  baseos  5.0 M\n",
    "Transaction Summary\n", "Upgrade  2 Packages\n", "Running transaction\n",
    "Upgraded:\n", "  kernel-5.14.0-427.13.1.el9_4.x86_64   openssl-libs-1:3.0.7-27.el9.x86_64\n",
    "Installed:\n", "  kernel-core-5.14.0-427.13.1.el9_4.x86_64\n", "Complete!\n",
]


# ── fake SSH layer ──────────────────────────────────────────────────────────

class _Channel:
    def __init__(self, rc):
        self.rc = rc
        self.write_closed = False

    def recv_exit_status(self):
        return self.rc

    def shutdown_write(self):
        self.write_closed = True


class _Out:
    def __init__(self, data, rc=0, on_line=None):
        self.lines = data if isinstance(data, list) else data.splitlines(keepends=True)
        self.channel = _Channel(rc)
        self.on_line = on_line

    def read(self):
        return "".join(self.lines).encode()

    def __iter__(self):
        for i, line in enumerate(self.lines, 1):
            yield line
            if self.on_line:
                self.on_line(i)


class _In:
    def __init__(self):
        self.data = b""
        self.channel = _Channel(0)

    def write(self, b):
        self.data += b

    def flush(self):
        pass


class FakeSSH:
    """Answers exec_command from a {substring: (stdout, rc, stderr)} table, recording every command."""

    def __init__(self, replies=None):
        self.replies = replies or {}
        self.commands, self.stdins = [], []
        self.closed = False
        self.on_line = None

    def exec_command(self, cmd, timeout=None):
        self.commands.append(cmd)
        out, rc, err = "", 0, ""
        for key, reply in self.replies.items():
            if key in cmd:
                if isinstance(reply, Exception):
                    raise reply
                out, rc, err = (tuple(reply) + (0, ""))[:3]
                break
        stdin = _In()
        self.stdins.append(stdin)
        return stdin, _Out(out, rc, self.on_line), _Out(err)

    def close(self):
        self.closed = True


@pytest.fixture
def ssh(monkeypatch):
    """Patch the SSH connect used by UpdateService; record where it connected."""
    state = SimpleNamespace(client=FakeSSH(), connects=[], fail=False)

    def connect(**kw):
        state.connects.append(kw)
        if state.fail:
            raise OSError("No route to host")
        return state.client

    monkeypatch.setattr(updates, "ssh_connect", connect)
    return state


ADMIN_ID, UBU, ROCKY, CENTOS, NOIP = 1, 10, 11, 12, 13


@pytest.fixture
def db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    s.add(User(id=ADMIN_ID, username="admin", email="a@example.invalid", hashed_password="x", role=UserRole.ADMIN))
    s.add(ProxmoxHost(id=1, name="cluster", hostname="pve.invalid", username="root@pam", is_active=True))
    s.flush()
    for vid, os_type, ip in ((UBU, OSType.UBUNTU, "192.0.2.10"), (ROCKY, OSType.ROCKY, "192.0.2.11"),
                             (CENTOS, OSType.CENTOS, "192.0.2.12"), (NOIP, OSType.UBUNTU, None)):
        s.add(VirtualMachine(id=vid, vmid=100 + vid, name=f"vm{vid}", hostname=f"vm{vid}", proxmox_host_id=1,
                             ip_address=ip, os_type=os_type, cpu_cores=1, memory=512, disk_size=8,
                             username="deploy", password=encrypt_data("s3cret!"), created_by=ADMIN_ID))
    s.commit()
    yield s
    s.close()


# ── parsing ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("output, count", [
    (APT_LIST, 3), (DNF_LIST, 3), (YUM_LIST, 1), ("Listing... Done\n", 0), ("", 0),
    ("Last metadata expiration check: 0:00:01 ago on Tue 01 Dec 2026.\n", 0),
])
def test_count_upgradable_ignores_headers(output, count):
    assert _count_upgradable(output) == count


# ── check ───────────────────────────────────────────────────────────────────

def test_apt_check_refreshes_with_sudo_then_lists(db, ssh):
    ssh.client.replies = {"apt list --upgradable": (APT_LIST,)}
    res = UpdateService(db).check_updates(UBU)
    assert res["updates_available"] == 3 and res["output"] == APT_LIST and res["checked_at"]
    assert ssh.connects[0]["hostname"] == "192.0.2.10" and ssh.connects[0]["username"] == "deploy"
    assert ssh.connects[0]["password"] == "s3cret!"            # decrypted, never the ciphertext
    assert ssh.client.commands == ["sudo -S apt-get update -qq 2>/dev/null", "apt list --upgradable 2>/dev/null"]
    assert ssh.client.stdins[0].data == b"s3cret!\n" and ssh.client.stdins[0].channel.write_closed
    assert ssh.client.closed


def test_dnf_check_uses_dnf_and_counts_only_packages(db, ssh):
    ssh.client.replies = {"dnf list updates": (DNF_LIST,)}
    res = UpdateService(db).check_updates(ROCKY)
    assert res["updates_available"] == 3
    assert ssh.client.commands == ["sudo -S dnf check-update 2>/dev/null; true", "dnf list updates 2>/dev/null"]


def test_yum_check_on_centos(db, ssh):
    ssh.client.replies = {"yum list updates": (YUM_LIST,)}
    assert UpdateService(db).check_updates(CENTOS)["updates_available"] == 1
    assert ssh.client.commands[0].startswith("sudo -S yum check-update")


def test_check_with_inline_credentials_overrides_the_record(db, ssh):
    UpdateService(db).check_updates(UBU, override_ip="198.51.100.7", override_user="root", override_pass="pw2")
    assert ssh.connects[0]["hostname"] == "198.51.100.7"
    assert ssh.connects[0]["username"] == "root" and ssh.connects[0]["password"] == "pw2"
    assert ssh.client.stdins[0].data == b"pw2\n"


def test_check_returns_none_without_ip_vm_or_connection(db, ssh):
    svc = UpdateService(db)
    assert svc.check_updates(NOIP) is None and ssh.connects == []
    assert svc.check_updates(9999) is None
    ssh.fail = True
    assert svc.check_updates(UBU) is None


# ── apply ───────────────────────────────────────────────────────────────────

def _log(db, log_id):
    db.expire_all()
    return db.get(UpdateLog, log_id)


def test_apt_install_streams_output_into_the_log_while_running(db, ssh):
    seen = []

    def snapshot(i):
        if i == 8:   # after two flushes of four lines, another session sees progress
            with SessionLocal() as other:
                row = other.query(UpdateLog).filter(UpdateLog.vm_id == UBU).one()
                seen.append((row.status, row.output))
    ssh.client.replies = {"apt-get upgrade": (APT_UPGRADE,)}
    ssh.client.on_line = snapshot
    log_id = UpdateService(db).install_updates(UBU, ADMIN_ID)
    assert seen == [("running", "".join(APT_UPGRADE[:8]))]
    log = _log(db, log_id)
    assert log.status == "completed" and log.output == "".join(APT_UPGRADE)
    assert log.packages_updated == 2 and log.completed_at and log.initiated_by == ADMIN_ID
    assert ssh.client.commands == ["sudo -S apt-get update -qq 2>/dev/null",
                                   "sudo -S DEBIAN_FRONTEND=noninteractive apt-get upgrade -y"]


def test_dnf_install_runs_dnf_update_and_stores_output(db, ssh):
    ssh.client.replies = {"dnf update -y": (DNF_UPGRADE,)}
    log = _log(db, UpdateService(db).install_updates(ROCKY, ADMIN_ID))
    assert log.status == "completed"
    assert ssh.client.commands[-1] == "sudo -S dnf update -y"
    assert log.output == "".join(DNF_UPGRADE)
    # packages_updated for dnf counts the words "Installed"/"Updated" (dnf prints "Upgraded:"),
    # so it is only a rough figure there; not asserted.


def test_failed_upgrade_stores_the_real_error_not_the_sudo_prompt(db, ssh):
    ssh.client.replies = {"apt-get upgrade": (
        ["E: Could not get lock /var/lib/dpkg/lock-frontend\n"], 100,
        "[sudo] password for deploy: \nE: Unable to acquire the dpkg frontend lock, is another process using it?\n")}
    assert UpdateService(db).install_updates(UBU, ADMIN_ID) is None
    log = db.query(UpdateLog).filter(UpdateLog.vm_id == UBU).one()
    assert log.status == "failed" and log.completed_at
    assert "exit 100" in log.error_message and "dpkg frontend lock" in log.error_message
    assert "[sudo]" not in log.error_message


def test_ssh_failure_is_recorded_as_a_failed_log(db, ssh):
    ssh.fail = True
    assert UpdateService(db).install_updates(UBU, ADMIN_ID) is None
    log = db.query(UpdateLog).filter(UpdateLog.vm_id == UBU).one()
    assert log.status == "failed" and "Failed to connect via SSH" in log.error_message


def test_install_without_ip_creates_no_log(db, ssh):
    assert UpdateService(db).install_updates(NOIP, ADMIN_ID) is None
    assert db.query(UpdateLog).count() == 0 and ssh.connects == []


# ── API: check caches, install runs in background, page polls the log ───────

def _run(coro):
    return asyncio.run(coro) if asyncio.iscoroutine(coro) else coro


def test_check_route_caches_the_result_and_reports_failure(db, ssh):
    from app.api import updates as api
    user = db.get(User, ADMIN_ID)
    ssh.client.replies = {"apt list --upgradable": (APT_LIST,)}
    res = _run(api.check_vm_updates(UBU, creds=None, current_user=user, db=db))
    assert res["updates_available"] == 3
    row = db.query(VmScanCache).filter_by(vm_id=UBU, scan_type="updates").one()
    assert row.severity == "warning" and row.summary == "3 update(s) available"
    ssh.fail = True
    with pytest.raises(HTTPException) as e:
        _run(api.check_vm_updates(UBU, creds=None, current_user=user, db=db))
    assert e.value.status_code == 500


def test_install_route_queues_background_job_with_inline_creds(db):
    from app.api import updates as api
    tasks = BackgroundTasks()
    creds = api.InlineCreds(ip_address="198.51.100.7", username="root", password="pw")
    res = _run(api.install_vm_updates(UBU, tasks, creds=creds, current_user=db.get(User, ADMIN_ID), db=db))
    assert res["status"] == "started"
    (task,) = tasks.tasks
    assert task.func is api._install_updates_bg
    assert task.args == (UBU, ADMIN_ID, "198.51.100.7", "root", "pw")


def test_background_install_then_poll_current_log(db, ssh):
    from app.api import updates as api
    user = db.get(User, ADMIN_ID)
    with pytest.raises(HTTPException) as e:
        _run(api.get_current_log(UBU, current_user=user, db=db))
    assert e.value.status_code == 404
    ssh.client.replies = {"apt-get upgrade": (APT_UPGRADE,)}
    api._install_updates_bg(UBU, ADMIN_ID)        # own session, like the real background task
    db.expire_all()
    cur = _run(api.get_current_log(UBU, current_user=user, db=db))
    assert cur["status"] == "completed" and cur["output"] == "".join(APT_UPGRADE)
    assert cur["packages_updated"] == 2 and cur["completed_at"]
    hist = _run(api.get_vm_update_history(UBU, current_user=user, db=db))
    assert [h.id for h in hist] == [cur["id"]]


def test_update_routes_need_operator_for_actions():
    import inspect
    from app.api import updates as api
    from app.api.auth import get_current_user, require_operator

    def dep(fn):
        return inspect.signature(fn).parameters["current_user"].default.dependency
    for fn in (api.check_vm_updates, api.install_vm_updates, api.install_vm_qemu_agent):
        assert dep(fn) is require_operator
    for fn in (api.get_current_log, api.get_vm_update_history, api.get_update_log):
        assert dep(fn) is get_current_user

"""Create VM's "DNS Search Domain" and "Upgrade packages on first boot" fields.

Both were shown in the Create VM form but never sent or used: the backend always
upgraded on first boot and Proxmox always got searchdomain=local.
"""
from unittest.mock import MagicMock

import pytest
import yaml
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.vms import VMCreate
from app.core.database import SessionLocal, engine
from app.models.database import Base, ProxmoxHost, ProxmoxNode, User, UserRole, VirtualMachine
from app.services.cloudinit import UPGRADE_CMD, build_deploy_user_data
from tests.auth_headers import BearerHeaders

API = "/api/v1"
ADMIN = BearerHeaders("admin")
BODY = {"name": "web1", "hostname": "web1", "proxmox_host_id": 1, "node_id": 10, "os_type": "ubuntu",
        "cpu_cores": 1, "memory": 512, "disk_size": 8, "username": "u", "password": "Passw0rd!x"}


def _ud(**extra):
    text = build_deploy_user_data("web1", "u", "pw", extra=extra or None)
    return yaml.safe_load(text)


# ── user-data ─────────────────────────────────────────────────────────────────

def test_defaults_unchanged_fqdn_local_and_upgrade_runs():
    d = _ud()
    assert d["fqdn"] == "web1.local"
    assert UPGRADE_CMD in d["runcmd"]


def test_upgrade_packages_false_skips_only_the_upgrade():
    d = _ud(upgrade_packages=False, extra_runcmd=["echo done"])
    assert UPGRADE_CMD not in d["runcmd"]
    assert d["runcmd"][-1] == "echo done"
    assert "systemctl enable --now qemu-guest-agent" in d["runcmd"]  # base steps still there
    assert _ud(upgrade_packages=True)["runcmd"].count(UPGRADE_CMD) == 1


def test_searchdomain_sets_fqdn():
    assert _ud(searchdomain="lab.example.com")["fqdn"] == "web1.lab.example.com"
    assert _ud(searchdomain="")["fqdn"] == "web1.local"


# ── API validation ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("value,expected", [
    ("example.com", "example.com"), ("Lab.Example.COM.", "lab.example.com"),
    ("  corp  ", "corp"), ("", None), (None, None), ("a-b.c-d.io", "a-b.c-d.io"),
])
def test_searchdomain_accepts_dns_names(value, expected):
    assert VMCreate(**BODY, searchdomain=value).searchdomain == expected


@pytest.mark.parametrize("value", [
    "exa mple.com", "example.com;reboot", "$(id).com", "-bad.com", "bad-.com", "a..b",
    "example.com\nnameserver 1.1.1.1", "x" * 64 + ".com", "a/b", "ex_ample.com",
])
def test_searchdomain_rejects_anything_else(value):
    with pytest.raises(ValidationError):
        VMCreate(**BODY, searchdomain=value)


def test_upgrade_packages_defaults_true_for_api_clients():
    assert VMCreate(**BODY).upgrade_packages is True


# ── create endpoint stores both; deploy passes searchdomain to Proxmox ────────

@pytest.fixture
def db(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    s.add(User(id=1, username="admin", email="admin@example.com", hashed_password="x", role=UserRole.ADMIN))
    s.add(ProxmoxHost(id=1, name="h1", hostname="h1.invalid", username="root@pam", is_active=False))
    s.flush()
    s.add(ProxmoxNode(id=10, host_id=1, node_name="pve-a"))
    s.commit()
    yield s
    s.close()


@pytest.fixture
def client(db, monkeypatch):
    from app.services.deployment import DeploymentService
    monkeypatch.setattr(DeploymentService, "deploy_linux_vm", lambda self, vm_id: None)
    monkeypatch.setattr(DeploymentService, "deploy_windows_vm", lambda self, vm_id: None)
    from app.main import app
    return TestClient(app)


def test_create_stores_searchdomain_and_upgrade_choice(client, db):
    r = client.post(f"{API}/vms/", headers=ADMIN,
                    json={**BODY, "searchdomain": "Lab.Example.com", "upgrade_packages": False})
    assert r.status_code in (200, 201), r.text
    vm = db.query(VirtualMachine).filter_by(name="web1").one()
    assert vm.cloud_init_config == {"searchdomain": "lab.example.com", "upgrade_packages": False}


def test_create_refuses_bad_searchdomain(client, db):
    r = client.post(f"{API}/vms/", headers=ADMIN, json={**BODY, "searchdomain": "x;reboot"})
    assert r.status_code == 422
    assert db.query(VirtualMachine).count() == 0


def test_configure_cloud_init_sends_searchdomain():
    from app.services.proxmox import ProxmoxService
    svc = ProxmoxService.__new__(ProxmoxService)
    svc.proxmox = MagicMock()
    put = svc.proxmox.nodes.return_value.qemu.return_value.config.put
    assert svc.configure_cloud_init("pve-a", 100, "u", searchdomain="lab.example.com")
    assert put.call_args.kwargs["searchdomain"] == "lab.example.com"
    assert svc.configure_cloud_init("pve-a", 100, "u")
    assert put.call_args.kwargs["searchdomain"] == "local"  # unchanged default

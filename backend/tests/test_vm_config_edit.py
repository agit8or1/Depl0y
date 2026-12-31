"""VM config editing (guests.config-edit): app/api/vm_config.py config, disk, NIC,
PCI/USB/serial, TPM and EFI routes, driven over HTTP against a recorded Proxmox API.

`RecPVE` records every proxmoxer call as (method, path, params) and, like
proxmoxer itself, drops params whose value is None - so what a test sees is
what would go on the wire. The fixtures here are shared with test_snapshots.py
and test_clone_template.py.
"""
import types

import pytest
from proxmoxer.core import ResourceException
from fastapi.testclient import TestClient

from app.core.cache import pve_cache
from app.core.database import SessionLocal, engine
from app.core.security import create_access_token
from app.models.database import Base, ProxmoxHost, User, UserHostPermission, UserRole

API = "/api/v1"
MINE, OTHER = 1, 2
DENIED = "No access to this Proxmox host"
UPID = "UPID:pve-a:0001:task:"


class PveError(ResourceException):
    """A proxmoxer ResourceException: Proxmox's reason is in status_message."""

    def __init__(self, msg, status_code=500):
        super().__init__(status_code, msg, "")


class RecPVE:
    def __init__(self, calls=None, path=(), replies=None):
        self._calls = [] if calls is None else calls
        self._path = path
        self._replies = {} if replies is None else replies

    def __getattr__(self, name):
        return RecPVE(self._calls, self._path + (name,), self._replies)

    def __call__(self, *args):
        return RecPVE(self._calls, self._path + tuple(str(a) for a in args), self._replies)

    def _do(self, method, **kw):
        kw = {k: v for k, v in kw.items() if v is not None}  # as proxmoxer core._request does
        path = "/".join(self._path)
        self._calls.append((method, path, kw))
        reply = self._replies.get((method, path))
        if isinstance(reply, Exception):
            raise reply
        if callable(reply):
            return reply(kw)
        return UPID if reply is None and method != "GET" else reply

    def get(self, **kw):
        return self._do("GET", **kw)

    def post(self, **kw):
        return self._do("POST", **kw)

    def put(self, **kw):
        return self._do("PUT", **kw)

    def delete(self, **kw):
        return self._do("DELETE", **kw)

    # helpers
    def writes(self):
        return [c for c in self._calls if c[0] != "GET"]

    def reply(self, method, path, value):
        self._replies[(method, path)] = value


@pytest.fixture(autouse=True)
def db(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    for uid, name, role in ((1, "admin", UserRole.ADMIN), (2, "oper", UserRole.OPERATOR),
                            (3, "viewer", UserRole.VIEWER)):
        s.add(User(id=uid, username=name, email=f"{name}@example.com", hashed_password="x", role=role))
    for hid in (MINE, OTHER):
        s.add(ProxmoxHost(id=hid, name=f"h{hid}", hostname=f"h{hid}.invalid", username="root@pam",
                          is_active=True))
    s.flush()
    s.add_all([UserHostPermission(user_id=2, host_id=MINE, can_view=True),
               UserHostPermission(user_id=3, host_id=MINE, can_view=True)])
    s.commit()
    pve_cache.clear()
    yield s
    s.close()
    pve_cache.clear()


@pytest.fixture
def pve(monkeypatch):
    """One recorded Proxmox API for every host; task registrations and webhooks are captured."""
    from app.api import node, vm_config
    fake = RecPVE()
    fake.hosts = []
    fake.tasks = []
    fake.webhooks = []

    def svc(host):
        fake.hosts.append(host.id)
        return types.SimpleNamespace(proxmox=fake)

    monkeypatch.setattr(vm_config, "_svc", svc)
    monkeypatch.setattr(node, "_pve", lambda host: (fake.hosts.append(host.id), fake)[1])
    monkeypatch.setattr(vm_config.task_tracker, "register",
                        lambda upid, host_id, node_, desc, **kw: fake.tasks.append((upid, host_id, node_, desc, kw)))
    monkeypatch.setattr(vm_config, "_fire_vm_webhook",
                        lambda db, event, host, node_, vmid, user, host_id, extra=None:
                        fake.webhooks.append((event, node_, vmid, extra)))
    return fake


@pytest.fixture
def client():
    from app.main import app
    return TestClient(app)


def hdr(username="oper"):
    return {"Authorization": "Bearer " + create_access_token({"sub": username, "tv": 0})}


VM = f"{API}/pve-vm/{MINE}/pve-a/101"
VM_OTHER = f"{API}/pve-vm/{OTHER}/pve-b/201"


# ── config read / write ─────────────────────────────────────────────────────

def test_get_config_reads_qemu_config_and_caches_it(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {"cores": 2, "memory": 2048})
    for _ in range(2):
        r = client.get(f"{VM}/config", headers=hdr("viewer"))
        assert r.status_code == 200 and r.json() == {"cores": 2, "memory": 2048}
    assert pve._calls == [("GET", "nodes/pve-a/qemu/101/config", {})]  # second read served from cache


def test_update_config_sends_only_set_fields_and_hyphenates(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {"cores": 2})
    client.get(f"{VM}/config", headers=hdr())  # warm the cache
    body = {"cores": 4, "memory": 8192, "onboot": 1, "spice_enhancements": "foldersharing=1",
            "startup": "order=2,up=30", "affinity": "0-3"}  # extra keys pass through
    r = client.put(f"{VM}/config", headers=hdr(), json=body)
    assert r.status_code == 200 and r.json() == {"success": True}
    assert pve.writes() == [("PUT", "nodes/pve-a/qemu/101/config", {
        "cores": 4, "memory": 8192, "onboot": 1, "spice-enhancements": "foldersharing=1",
        "startup": "order=2,up=30", "affinity": "0-3"})]
    # the write invalidated the cached config
    client.get(f"{VM}/config", headers=hdr())
    assert [c for c in pve._calls if c[0] == "GET"].__len__() == 2


def test_update_config_refuses_empty_body_without_calling_proxmox(client, pve):
    r = client.put(f"{VM}/config", headers=hdr(), json={"name": None})
    assert r.status_code == 400 and r.json()["detail"] == "Nothing to update"
    assert pve._calls == []


def test_update_config_rejects_wrong_types(client, pve):
    r = client.put(f"{VM}/config", headers=hdr(), json={"cores": "lots"})
    assert r.status_code == 422 and pve._calls == []


def test_update_config_passes_on_proxmox_error(client, pve):
    pve.reply("PUT", "nodes/pve-a/qemu/101/config", PveError("400 Parameter verification failed: memory"))
    r = client.put(f"{VM}/config", headers=hdr(), json={"memory": 1})
    assert r.status_code == 500 and "Parameter verification failed" in r.json()["detail"]


def test_pending_config(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/pending", [{"key": "memory", "value": 2048, "pending": 4096}])
    r = client.get(f"{VM}/pending", headers=hdr("viewer"))
    assert r.json() == [{"key": "memory", "value": 2048, "pending": 4096}]


# ── roles, host scoping, inactive hosts ─────────────────────────────────────

WRITES = [
    ("PUT", "/config", {"cores": 2}),
    ("POST", "/disk", {"storage": "local-lvm", "size": 10}),
    ("PUT", "/disk/scsi1/resize", {"size": "+1G"}),
    ("DELETE", "/disk/scsi1", None),
    ("POST", "/move-disk", {"storage": "ceph", "disk": "scsi0"}),
    ("POST", "/reattach-disk?unused_key=unused0", None),
    ("POST", "/network", {"bridge": "vmbr0"}),
    ("PUT", "/network/net0", {"bridge": "vmbr0"}),
    ("DELETE", "/network/net1", None),
    ("POST", "/pci", {"pciid": "0000:01:00.0"}),
    ("DELETE", "/pci/0", None),
    ("POST", "/usb", {"host": "046d:c52b"}),
    ("DELETE", "/usb/0", None),
    ("POST", "/serial", {}),
    ("DELETE", "/serial/0", None),
    ("POST", "/tpm", {"storage": "local-lvm"}),
    ("DELETE", "/tpm", None),
    ("POST", "/efidisk", {"storage": "local-lvm"}),
    ("DELETE", "/efidisk", None),
]


@pytest.mark.parametrize("method,suffix,body", WRITES)
def test_viewer_cannot_change_config(client, pve, method, suffix, body):
    r = client.request(method, VM + suffix, headers=hdr("viewer"), json=body)
    assert r.status_code == 403
    assert r.json()["detail"] == ("Admin" if (method, suffix) == ("POST", "/pci") else "Operator") + " privileges required"
    assert pve._calls == []


@pytest.mark.parametrize("method,suffix,body", WRITES + [("GET", "/config", None), ("GET", "/unused-disks", None)])
def test_operator_refused_on_ungranted_host(client, pve, method, suffix, body):
    r = client.request(method, VM_OTHER + suffix, headers=hdr("oper"), json=body)
    assert r.status_code == 403 and r.json()["detail"] == DENIED
    assert pve._calls == []


def test_admin_reaches_every_host_and_inactive_host_is_404(client, pve, db):
    pve.reply("GET", "nodes/pve-b/qemu/201/config", {})
    assert client.get(f"{VM_OTHER}/config", headers=hdr("admin")).status_code == 200
    assert pve.hosts == [OTHER]
    db.query(ProxmoxHost).filter(ProxmoxHost.id == MINE).update({"is_active": False})
    db.commit()
    r = client.put(f"{VM}/config", headers=hdr("oper"), json={"cores": 2})
    assert r.status_code == 404 and r.json()["detail"] == "Proxmox host not found"


# ── disks ───────────────────────────────────────────────────────────────────

def test_add_disk_picks_next_free_slot_and_builds_options(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {"scsi0": "a", "scsi1": "b", "virtio0": "c"})
    r = client.post(f"{VM}/disk", headers=hdr(), json={
        "storage": "local-lvm", "size": 32, "format": "raw", "ssd": True, "discard": True,
        "cache": "writeback", "backup": False, "iothread": True, "replicate": False})
    assert r.json() == {"success": True, "disk": "scsi2"}
    assert pve.writes() == [("POST", "nodes/pve-a/qemu/101/config", {
        "scsi2": "local-lvm:32,format=raw,ssd=1,discard=on,cache=writeback,backup=0,iothread=1,replicate=0"})]


def test_add_disk_defaults_and_other_bus(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {"scsi0": "a"})
    r = client.post(f"{VM}/disk", headers=hdr(), json={"storage": "nfs", "size": 8, "bus": "sata"})
    assert r.json()["disk"] == "sata0"
    assert pve.writes() == [("POST", "nodes/pve-a/qemu/101/config", {"sata0": "nfs:8,format=qcow2"})]


def test_add_disk_requires_storage_and_integer_size(client, pve):
    assert client.post(f"{VM}/disk", headers=hdr(), json={"size": 8}).status_code == 422
    assert client.post(f"{VM}/disk", headers=hdr(), json={"storage": "x", "size": "big"}).status_code == 422
    assert pve._calls == []


def test_resize_disk(client, pve):
    r = client.put(f"{VM}/disk/scsi0/resize", headers=hdr(), json={"size": "+10G"})
    assert r.json() == {"success": True}
    assert pve.writes() == [("PUT", "nodes/pve-a/qemu/101/resize", {"disk": "scsi0", "size": "+10G"})]


def test_resize_disk_error(client, pve):
    pve.reply("PUT", "nodes/pve-a/qemu/101/resize", PveError("shrinking disks is not supported"))
    r = client.put(f"{VM}/disk/scsi0/resize", headers=hdr(), json={"size": "1G"})
    assert r.status_code == 500 and "shrinking" in r.json()["detail"]


def test_detach_disk_removes_key_with_delete_param(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {"scsi1": "local-lvm:vm-101-disk-1,size=8G"})
    assert client.delete(f"{VM}/disk/scsi1", headers=hdr()).json() == {"success": True}
    # An empty PUT would be a no-op: proxmoxer drops None values, so delete= is required.
    assert pve.writes() == [("PUT", "nodes/pve-a/qemu/101/config", {"delete": "scsi1"})]


def test_detach_disk_and_destroy_volume_uses_unlink_with_drive_key(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {"scsi1": "local-lvm:vm-101-disk-1,size=8G"})
    assert client.delete(f"{VM}/disk/scsi1?delete=true", headers=hdr()).status_code == 200
    assert pve.writes() == [("PUT", "nodes/pve-a/qemu/101/unlink", {"idlist": "scsi1", "force": 1})]


def test_detach_disk_proxmox_failure_is_reported(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {"scsi1": "x"})
    pve.reply("PUT", "nodes/pve-a/qemu/101/unlink", PveError("volume is in use"))
    r = client.delete(f"{VM}/disk/scsi1?delete=true", headers=hdr())
    assert r.status_code == 500 and "in use" in r.json()["detail"]


def test_move_disk(client, pve):
    r = client.post(f"{VM}/move-disk", headers=hdr(),
                    json={"storage": "ceph", "disk": "scsi0", "format": "raw", "delete_source": True})
    assert r.json() == {"upid": UPID}
    assert pve.writes() == [("POST", "nodes/pve-a/qemu/101/move_disk",
                             {"disk": "scsi0", "storage": "ceph", "delete": 1, "format": "raw"})]


def test_unused_disks_lists_only_unusedN(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config",
              {"unused0": "local:a", "unused12": "local:b", "unusedfoo": "x", "scsi0": "local:c"})
    r = client.get(f"{VM}/unused-disks", headers=hdr("viewer"))
    assert sorted(r.json(), key=lambda d: d["key"]) == [
        {"key": "unused0", "volid": "local:a"}, {"key": "unused12", "volid": "local:b"}]


def test_reattach_unused_disk_to_next_free_slot(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {"virtio0": "a", "unused0": "local-lvm:vm-101-disk-3"})
    r = client.post(f"{VM}/reattach-disk?unused_key=unused0&bus=virtio", headers=hdr())
    assert r.json() == {"success": True, "disk": "virtio1"}
    assert pve.writes() == [("PUT", "nodes/pve-a/qemu/101/config", {"virtio1": "local-lvm:vm-101-disk-3"})]


def test_reattach_missing_unused_disk_is_404(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {})
    r = client.post(f"{VM}/reattach-disk?unused_key=unused3", headers=hdr())
    assert r.status_code == 404 and "unused3" in r.json()["detail"] and pve.writes() == []


# ── NICs ────────────────────────────────────────────────────────────────────

def test_add_nic_full_options(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {"net0": "virtio=AA,bridge=vmbr0"})
    r = client.post(f"{VM}/network", headers=hdr(), json={
        "bridge": "vmbr1", "model": "e1000", "vlan": 20, "mac": "BC:24:11:00:00:01", "firewall": True,
        "rate": 12.5, "link_down": True, "queues": 4})
    assert r.json() == {"success": True, "interface": "net1"}
    assert pve.writes() == [("PUT", "nodes/pve-a/qemu/101/config", {
        "net1": "e1000=BC:24:11:00:00:01,bridge=vmbr1,tag=20,firewall=1,rate=12.5,link_down=1,queues=4"})]


def test_add_nic_minimal_ignores_zero_rate_and_single_queue(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {})
    client.post(f"{VM}/network", headers=hdr(), json={"bridge": "vmbr0", "rate": 0, "queues": 1})
    assert pve.writes() == [("PUT", "nodes/pve-a/qemu/101/config", {"net0": "virtio,bridge=vmbr0"})]


def test_add_nic_requires_bridge(client, pve):
    assert client.post(f"{VM}/network", headers=hdr(), json={"model": "virtio"}).status_code == 422
    assert pve._calls == []


def test_update_nic_rewrites_that_key(client, pve):
    r = client.put(f"{VM}/network/net2", headers=hdr(), json={"bridge": "vmbr2", "vlan": 0})
    assert r.json() == {"success": True}
    assert pve.writes() == [("PUT", "nodes/pve-a/qemu/101/config", {"net2": "virtio,bridge=vmbr2,tag=0"})]


def test_remove_nic_uses_delete_param(client, pve):
    assert client.delete(f"{VM}/network/net1", headers=hdr()).json() == {"success": True}
    assert pve.writes() == [("PUT", "nodes/pve-a/qemu/101/config", {"delete": "net1"})]


def test_nic_proxmox_error(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", PveError("VM 101 does not exist"))
    r = client.post(f"{VM}/network", headers=hdr(), json={"bridge": "vmbr0"})
    assert r.status_code == 500 and "does not exist" in r.json()["detail"] and pve.writes() == []


# ── PCI / USB / serial passthrough ──────────────────────────────────────────

def test_add_pci_device(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {"hostpci0": "0000:02:00.0"})
    r = client.post(f"{VM}/pci", headers=hdr("admin"), json={
        "pciid": "0000:01:00.0", "mdev": "nvidia-63", "x_vga": True, "rombar": False})
    val = "0000:01:00.0,mdev=nvidia-63,pcie=1,x-vga=1,rombar=0"
    assert r.json() == {"success": True, "key": "hostpci1", "value": val}
    assert pve.writes() == [("PUT", "nodes/pve-a/qemu/101/config", {"hostpci1": val})]


def test_add_pci_plain(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {})
    client.post(f"{VM}/pci", headers=hdr("admin"), json={"pciid": "0000:01:00.0", "pcie": False})
    assert pve.writes() == [("PUT", "nodes/pve-a/qemu/101/config", {"hostpci0": "0000:01:00.0"})]


def test_remove_pci_device(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {"hostpci0": "x", "hostpci1": "y"})
    assert client.delete(f"{VM}/pci/1", headers=hdr()).json() == {"success": True}
    assert pve.writes() == [("PUT", "nodes/pve-a/qemu/101/config", {"delete": "hostpci1"})]


@pytest.mark.parametrize("kind,key", [("pci", "hostpci3"), ("usb", "usb3"), ("serial", "serial3")])
def test_remove_absent_device_is_404_without_write(client, pve, kind, key):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {})
    r = client.delete(f"{VM}/{kind}/3", headers=hdr())
    assert r.status_code == 404 and key in r.json()["detail"] and pve.writes() == []


def test_add_and_remove_usb(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {"usb0": "host=1-1"})
    r = client.post(f"{VM}/usb", headers=hdr("admin"), json={"host": "046d:c52b", "usb3": True})
    assert r.json() == {"success": True, "key": "usb1", "value": "host=046d:c52b,usb3=1"}
    client.delete(f"{VM}/usb/0", headers=hdr())
    assert pve.writes() == [("PUT", "nodes/pve-a/qemu/101/config", {"usb1": "host=046d:c52b,usb3=1"}),
                            ("PUT", "nodes/pve-a/qemu/101/config", {"delete": "usb0"})]


def test_usb_requires_host(client, pve):
    assert client.post(f"{VM}/usb", headers=hdr(), json={"usb3": True}).status_code == 422
    assert pve._calls == []


def test_add_and_remove_serial(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {"serial0": "socket"})
    assert client.post(f"{VM}/serial", headers=hdr(), json={}).json() == {"success": True, "key": "serial1"}
    client.delete(f"{VM}/serial/0", headers=hdr())
    assert pve.writes() == [("PUT", "nodes/pve-a/qemu/101/config", {"serial1": "socket"}),
                            ("PUT", "nodes/pve-a/qemu/101/config", {"delete": "serial0"})]


# ── TPM / EFI ───────────────────────────────────────────────────────────────

def test_add_tpm(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {})
    r = client.post(f"{VM}/tpm", headers=hdr(), json={"storage": "local-lvm"})
    assert r.json() == {"success": True, "tpmstate0": "local-lvm:1,version=v2.0"}
    assert pve.writes() == [("PUT", "nodes/pve-a/qemu/101/config", {"tpmstate0": "local-lvm:1,version=v2.0"})]


def test_tpm_refusals(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {"tpmstate0": "local-lvm:vm-101-disk-2"})
    r = client.post(f"{VM}/tpm", headers=hdr(), json={"storage": "local-lvm", "version": "v1.2"})
    assert r.status_code == 400 and r.json()["detail"] == "tpmstate0 already present"
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {})
    r = client.delete(f"{VM}/tpm", headers=hdr())
    assert r.status_code == 404 and pve.writes() == []


def test_remove_tpm(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {"tpmstate0": "x"})
    assert client.delete(f"{VM}/tpm", headers=hdr()).json() == {"success": True}
    assert pve.writes() == [("PUT", "nodes/pve-a/qemu/101/config", {"delete": "tpmstate0"})]


def test_add_efidisk(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {})
    r = client.post(f"{VM}/efidisk", headers=hdr(),
                    json={"storage": "ceph", "pre_enrolled_keys": False, "efitype": "2m"})
    val = "ceph:1,efitype=2m,pre-enrolled-keys=0"
    assert r.json() == {"success": True, "efidisk0": val}
    assert pve.writes() == [("PUT", "nodes/pve-a/qemu/101/config", {"efidisk0": val})]


def test_efidisk_refusals_and_remove(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {"efidisk0": "x"})
    r = client.post(f"{VM}/efidisk", headers=hdr(), json={"storage": "ceph"})
    assert r.status_code == 400 and pve.writes() == []
    assert client.delete(f"{VM}/efidisk", headers=hdr()).json() == {"success": True}
    assert pve.writes() == [("PUT", "nodes/pve-a/qemu/101/config", {"delete": "efidisk0"})]
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {})
    assert client.delete(f"{VM}/efidisk", headers=hdr()).status_code == 404


def test_tpm_write_error_is_500(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/config", {})
    pve.reply("PUT", "nodes/pve-a/qemu/101/config", PveError("storage 'nope' does not exist"))
    r = client.post(f"{VM}/tpm", headers=hdr(), json={"storage": "nope"})
    assert r.status_code == 500 and "does not exist" in r.json()["detail"]

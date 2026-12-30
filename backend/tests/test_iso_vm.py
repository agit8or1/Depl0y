"""ISO-based VM provisioning: the ISO library API and the ISO path of the deploy service.

The API runs against the throwaway SQLite database with ISO_STORAGE_PATH pointed at
tmp_path; the URL download's detached helper process is replaced by a recorder. The
deploy service talks to a fake proxmoxer object that records every call, so the
parameters Proxmox would receive are asserted exactly. Nothing leaves the process.
"""
import hashlib

import pytest
from fastapi.testclient import TestClient

from app.core.database import SessionLocal, engine
from app.core.security import create_access_token
from app.models.database import (
    Base, ISOImage, OSType, ProxmoxHost, ProxmoxNode, User, UserRole, VirtualMachine, VMStatus,
)
from app.services import deployment as dep

API = "/api/v1/isos"
VMID = 321


# ── fixtures ──────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def db(monkeypatch, tmp_path):
    from app.core.config import settings
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    monkeypatch.setattr(settings, "ISO_STORAGE_PATH", str(tmp_path / "isos"))
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    for uid, name, role in ((1, "admin", UserRole.ADMIN), (2, "oper", UserRole.OPERATOR),
                            (3, "viewer", UserRole.VIEWER)):
        s.add(User(id=uid, username=name, email=f"{name}@example.com", hashed_password="x", role=role))
    s.add(ProxmoxHost(id=1, name="h1", hostname="h1.invalid", username="root@pam", is_active=True))
    s.flush()
    s.add(ProxmoxNode(id=10, host_id=1, node_name="pve-a"))
    s.commit()
    yield s
    s.close()


@pytest.fixture
def client():
    from app.main import app
    return TestClient(app)


def _h(username):
    return {"Authorization": "Bearer " + create_access_token({"sub": username, "tv": 0})}


# ── ISO upload ────────────────────────────────────────────────────────────

def test_upload_stores_file_and_checksum(client, db, tmp_path):
    data = b"ISO-CONTENT" * 1000
    r = client.post(API + "/", headers=_h("oper"),
                    files={"file": ("ubuntu-24.04.iso", data, "application/octet-stream")},
                    params={"os_type": "ubuntu", "version": "24.04"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["filename"] == "ubuntu-24.04.iso"
    assert body["name"] == "ubuntu-24.04"
    assert body["file_size"] == len(data)
    stored = tmp_path / "isos" / "ubuntu-24.04.iso"
    assert "storage_path" not in body
    # Background processing (run by TestClient) copied the file and recorded the checksum.
    assert stored.read_bytes() == data
    db.expire_all()
    iso = db.query(ISOImage).filter_by(id=body["id"]).one()
    assert iso.checksum == hashlib.sha256(data).hexdigest()
    prog = client.get(f"{API}/{body['id']}/progress", headers=_h("viewer")).json()
    assert prog["status"] == "completed" and prog["progress"] == 100


def test_upload_strips_directory_from_filename(client, tmp_path):
    r = client.post(API + "/", headers=_h("oper"),
                    files={"file": ("../../evil.iso", b"x", "application/octet-stream")})
    assert r.status_code == 201, r.text
    assert r.json()["filename"] == "evil.iso"
    assert (tmp_path / "isos" / "evil.iso").exists()
    assert not (tmp_path / "evil.iso").exists()


def test_upload_rejects_non_iso(client):
    r = client.post(API + "/", headers=_h("oper"),
                    files={"file": ("setup.exe", b"x", "application/octet-stream")})
    assert r.status_code == 400


def test_upload_rejects_existing_file(client, tmp_path):
    (tmp_path / "isos").mkdir()
    (tmp_path / "isos" / "dup.iso").write_bytes(b"old")
    r = client.post(API + "/", headers=_h("oper"),
                    files={"file": ("dup.iso", b"new", "application/octet-stream")})
    assert r.status_code == 400
    assert (tmp_path / "isos" / "dup.iso").read_bytes() == b"old"


def test_upload_too_large_is_400(client, monkeypatch, tmp_path):
    from app.core.config import settings
    monkeypatch.setattr(settings, "MAX_ISO_SIZE", 10)
    r = client.post(API + "/", headers=_h("oper"),
                    files={"file": ("big.iso", b"x" * 100, "application/octet-stream")})
    assert r.status_code == 400 and "too large" in r.json()["detail"]
    assert not (tmp_path / "isos" / "big.iso").exists()


def test_upload_requires_operator(client):
    r = client.post(API + "/", headers=_h("viewer"),
                    files={"file": ("a.iso", b"x", "application/octet-stream")})
    assert r.status_code == 403


# ── ISO download from URL ─────────────────────────────────────────────────

@pytest.fixture
def fetched(monkeypatch):
    """Records downloads; `fetched.fail` makes the next one fail."""
    from types import SimpleNamespace

    from app.api import isos
    from app.services.downloads import Downloaded
    state = SimpleNamespace(calls=[], fail=False)

    def fetch(url, target, **kw):
        state.calls.append((url, target, kw))
        if state.fail:
            raise OSError("connection reset")
        return Downloaded(1234, "ab" * 32)
    monkeypatch.setattr(isos, "fetch", fetch)
    monkeypatch.setattr(isos, "check_url", lambda url: url)
    return state


@pytest.mark.parametrize("url,filename,compression", [
    ("https://mirror.example/debian-12.iso", "debian-12.iso", None),
    ("https://mirror.example/debian-12.iso?token=a/b", "debian-12.iso", None),
    ("https://mirror.example/img.iso.gz", "img.iso", "gzip"),
    ("https://mirror.example/img.iso.bz2", "img.iso", "bz2"),
    ("https://mirror.example/download?id=7", "My_Image.iso", None),
])
def test_download_runs_in_the_background(client, db, fetched, tmp_path, url, filename, compression):
    r = client.post(API + "/download", headers=_h("oper"),
                    json={"url": url, "name": "My Image", "os_type": "debian"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["filename"] == filename and body["is_available"] is False and body["checksum"] == "downloading..."
    [(got, target, kw)] = fetched.calls
    from app.core.config import settings
    assert (got, target) == (url, str(tmp_path / "isos" / filename))
    assert kw == {"max_bytes": settings.MAX_ISO_SIZE, "compression": compression}
    iso = db.query(ISOImage).filter_by(id=body["id"]).one()
    assert iso.is_available and iso.checksum == "ab" * 32 and iso.file_size == 1234


def test_a_failed_download_is_recorded(client, db, fetched):
    fetched.fail = True
    r = client.post(API + "/download", headers=_h("oper"),
                    json={"url": "https://mirror.example/a.iso", "name": "a", "os_type": "other"})
    iso = db.query(ISOImage).filter_by(id=r.json()["id"]).one()
    assert iso.checksum == "error" and iso.is_available is False


def test_download_refuses_the_servers_own_services(client, db):
    for url in ("http://127.0.0.1:8000/x.iso", "http://169.254.169.254/x.iso", "file:///etc/passwd"):
        r = client.post(API + "/download", headers=_h("oper"), json={"url": url, "name": "a", "os_type": "other"})
        assert r.status_code == 400, url
    assert db.query(ISOImage).count() == 0


def test_download_name_cannot_escape_storage(client, fetched, tmp_path):
    r = client.post(API + "/download", headers=_h("oper"),
                    json={"url": "https://mirror.example/get", "name": "../../etc/evil", "os_type": "other"})
    assert r.status_code == 201, r.text
    assert r.json()["filename"] == "evil.iso"
    assert fetched.calls[0][1] == str(tmp_path / "isos" / "evil.iso")


def test_download_refuses_duplicate(client, db, fetched):
    db.add(ISOImage(name="x", filename="dup.iso", os_type=OSType.OTHER, storage_path="/nonexistent/dup.iso"))
    db.commit()
    r = client.post(API + "/download", headers=_h("oper"),
                    json={"url": "https://mirror.example/dup.iso", "name": "x", "os_type": "other"})
    assert r.status_code == 400 and fetched.calls == []


def test_download_requires_operator(client, fetched):
    r = client.post(API + "/download", headers=_h("viewer"),
                    json={"url": "https://mirror.example/a.iso", "name": "a", "os_type": "other"})
    assert r.status_code == 403 and fetched.calls == []


# ── Deploy from ISO: fake Proxmox ─────────────────────────────────────────

class FakePVE:
    """Records proxmoxer calls; answers the few reads the ISO deploy makes."""

    def __init__(self, storage_isos=(), virtio_after_download=True):
        self.calls = []
        self.storage_isos = list(storage_isos)   # volids present in ISO storage
        self.virtio_after_download = virtio_after_download

    def __getattr__(self, name):
        return _P(self, (name,))

    def handle(self, method, path, kw):
        self.calls.append((method, path, kw))
        if method == "GET" and path[-1] == "content":
            return [{"volid": v} for v in self.storage_isos]
        if method == "POST" and path[-1] == "download_url":
            if self.virtio_after_download:
                self.storage_isos.append(f"{path[3]}:iso/{kw['filename']}")
            return "UPID:pve-a:1:1:1:download::root@pam:"
        if method == "POST" and path[-1] == "qemu":
            return "UPID:pve-a:2:2:2:qmcreate:%s:root@pam:" % kw["vmid"]
        if method == "GET" and path[-1] == "status" and "tasks" in path:
            return {"status": "stopped", "exitstatus": "OK"}
        if method == "GET" and path[-1] == "current":
            return {"status": "stopped"}
        if method == "POST" and path[-1] == "start":
            return "UPID:pve-a:3:3:3:qmstart:%s:root@pam:" % VMID
        return {}

    def posts(self, last):
        return [kw for m, p, kw in self.calls if m == "POST" and p[-1] == last]


class _P:
    def __init__(self, sim, path):
        self._sim, self._path = sim, path

    def __getattr__(self, name):
        return _P(self._sim, self._path + (name,))

    def __call__(self, *args):
        return _P(self._sim, self._path + tuple(str(a) for a in args))

    def get(self, **kw):
        return self._sim.handle("GET", self._path, kw)

    def post(self, **kw):
        return self._sim.handle("POST", self._path, kw)


@pytest.fixture
def pve(monkeypatch):
    sim = FakePVE()
    uploads = []

    class FakeService(dep.ProxmoxService):
        def __init__(self, host):   # no proxmoxer connection
            self.host = host
            self.proxmox = sim

        def upload_iso(self, node_name, storage, iso_path, filename, progress_callback=None):
            uploads.append(dict(node_name=node_name, storage=storage, iso_path=iso_path, filename=filename))
            sim.storage_isos.append(f"{storage}:iso/{filename}")
            return True

        def start_vm(self, node_name, vmid):
            sim.handle("POST", ("nodes", node_name, "qemu", str(vmid), "status", "start"), {})
            return True

    monkeypatch.setattr(dep, "ProxmoxService", FakeService)
    monkeypatch.setattr(dep, "reserve_vmid", lambda _pve: VMID)
    monkeypatch.setattr("time.sleep", lambda s: None)
    sim.uploads = uploads
    return sim


def _vm(db, os_type, iso_filename=None, **kw):
    iso_id = None
    if iso_filename:
        iso = ISOImage(name=iso_filename, filename=iso_filename, os_type=os_type,
                       storage_path=f"/srv/isos/{iso_filename}")
        db.add(iso)
        db.flush()
        iso_id = iso.id
    vm = VirtualMachine(name="vm1", hostname="vm1", proxmox_host_id=1, node_id=10, iso_id=iso_id,
                        os_type=os_type, cpu_sockets=1, cpu_cores=4, memory=4096, disk_size=40,
                        username="u", password="p", created_by=1, **kw)
    db.add(vm)
    db.commit()
    return vm


def test_linux_iso_deploy_uploads_then_attaches(db, pve):
    vm = _vm(db, OSType.UBUNTU, "ubuntu 24.04 (server).iso", storage="local-lvm", iso_storage="nas")
    assert dep.DeploymentService(db).deploy_linux_vm(vm.id) is True
    # The ISO was missing on Proxmox, so it was uploaded under a Proxmox-safe name.
    assert pve.uploads == [dict(node_name="pve-a", storage="nas",
                                iso_path="/srv/isos/ubuntu 24.04 (server).iso",
                                filename="ubuntu_24.04__server_.iso")]
    [create] = pve.posts("qemu")
    assert create == {
        "vmid": VMID, "name": "vm1", "sockets": 1, "cores": 4, "memory": 4096,
        "scsihw": "virtio-scsi-pci", "scsi0": "local-lvm:40", "net0": "virtio,bridge=vmbr0",
        "ostype": "l26", "agent": 1, "boot": "order=ide2;scsi0;net0",
        "ide2": "nas:iso/ubuntu_24.04__server_.iso,media=cdrom",
    }
    assert pve.posts("start") == [{}]
    db.refresh(vm)
    assert vm.vmid == VMID and vm.status == VMStatus.RUNNING


def test_linux_iso_already_on_proxmox_is_not_reuploaded(db, pve):
    pve.storage_isos.append("local:iso/debian-12.iso")
    vm = _vm(db, OSType.DEBIAN, "debian-12.iso", boot_order="dcn", bios_type="ovmf", machine_type="q35")
    assert dep.DeploymentService(db).deploy_linux_vm(vm.id) is True
    assert pve.uploads == []
    [create] = pve.posts("qemu")
    assert create["ide2"] == "local:iso/debian-12.iso,media=cdrom"
    assert create["scsi0"] == "local:40"            # default storage
    assert create["boot"] == "order=scsi0;ide2;net0"
    assert create["bios"] == "ovmf" and create["machine"] == "q35"


def test_linux_without_iso_has_no_cdrom(db, pve):
    vm = _vm(db, OSType.UBUNTU)
    assert dep.DeploymentService(db).deploy_linux_vm(vm.id) is True
    [create] = pve.posts("qemu")
    assert "ide2" not in create and pve.uploads == []


def test_linux_iso_upload_failure_marks_vm_error(db, pve, monkeypatch):
    monkeypatch.setattr(dep.ProxmoxService, "upload_iso", lambda self, **kw: False)
    vm = _vm(db, OSType.UBUNTU, "ubuntu.iso")
    assert dep.DeploymentService(db).deploy_linux_vm(vm.id) is False
    assert pve.posts("qemu") == []
    db.refresh(vm)
    assert vm.status == VMStatus.ERROR and "Failed to upload ISO" in vm.error_message


def test_windows_iso_deploy_attaches_install_and_virtio_isos(db, pve):
    pve.storage_isos.append("isostore:iso/virtio-win.iso")
    vm = _vm(db, OSType.WINDOWS_SERVER_2022, "Win Server 2022.iso", storage="local-zfs",
             iso_storage="isostore", network_bridge="vmbr1")
    assert dep.DeploymentService(db).deploy_windows_vm(vm.id) is True
    [create] = pve.posts("qemu")
    assert create == {
        "vmid": VMID, "name": "vm1", "cores": 4, "memory": 4096,
        "scsihw": "virtio-scsi-pci", "scsi0": "local-zfs:40", "net0": "virtio,bridge=vmbr1",
        "ostype": "win10", "agent": 1, "cpu": "host", "bios": "ovmf",
        "ide2": "isostore:iso/Win_Server_2022.iso,media=cdrom",
        "ide0": "isostore:iso/virtio-win.iso,media=cdrom",
    }
    assert pve.posts("download_url") == []          # VirtIO ISO already present
    db.refresh(vm)
    assert vm.status == VMStatus.STOPPED and vm.vmid == VMID


def test_windows_downloads_virtio_iso_when_missing(db, pve):
    vm = _vm(db, OSType.WINDOWS_11, "win11.iso")
    assert dep.DeploymentService(db).deploy_windows_vm(vm.id) is True
    assert pve.posts("download_url") == [{
        "content": "iso", "filename": "virtio-win.iso",
        "url": "https://fedorapeople.org/groups/virt/virtio-win/direct-downloads/stable-virtio/virtio-win.iso",
    }]
    [create] = pve.posts("qemu")
    assert create["ide0"] == "local:iso/virtio-win.iso,media=cdrom"
    assert create["ide2"] == "local:iso/win11.iso,media=cdrom"


def test_windows_without_virtio_still_creates_vm(db, pve):
    pve.virtio_after_download = False                 # download never lands -> times out
    vm = _vm(db, OSType.WINDOWS_10, "win10.iso")
    assert dep.DeploymentService(db).deploy_windows_vm(vm.id) is True
    [create] = pve.posts("qemu")
    assert "ide0" not in create and create["ide2"] == "local:iso/win10.iso,media=cdrom"


def test_deploy_releases_vmid_reservation(db, pve, monkeypatch):
    released = []
    monkeypatch.setattr(dep, "release_vmid", released.append)
    vm = _vm(db, OSType.WINDOWS_11, "w.iso")
    dep.DeploymentService(db).deploy_windows_vm(vm.id)
    assert released == [VMID]


def test_windows_iso_missing_on_proxmox_is_uploaded_first(db, pve):
    # Before 2.2.123 the Windows path referenced the ISO on Proxmox storage without uploading it.
    pve.storage_isos.append("isostore:iso/virtio-win.iso")
    vm = _vm(db, OSType.WINDOWS_11, "Win 11 (x64).iso", iso_storage="isostore")
    assert dep.DeploymentService(db).deploy_windows_vm(vm.id) is True
    assert pve.uploads == [dict(node_name="pve-a", storage="isostore", iso_path="/srv/isos/Win 11 (x64).iso",
                                filename="Win_11__x64_.iso")]
    [create] = pve.posts("qemu")
    assert create["ide2"] == "isostore:iso/Win_11__x64_.iso,media=cdrom"


def test_windows_iso_already_on_proxmox_is_not_reuploaded(db, pve):
    pve.storage_isos += ["local:iso/win11.iso", "local:iso/virtio-win.iso"]
    vm = _vm(db, OSType.WINDOWS_11, "win11.iso")
    assert dep.DeploymentService(db).deploy_windows_vm(vm.id) is True
    assert pve.uploads == []


def test_windows_iso_upload_failure_creates_nothing(db, pve, monkeypatch):
    monkeypatch.setattr(dep.ProxmoxService, "upload_iso", lambda self, **kw: False)
    vm = _vm(db, OSType.WINDOWS_11, "win11.iso")
    assert dep.DeploymentService(db).deploy_windows_vm(vm.id) is False
    assert pve.posts("qemu") == []
    db.refresh(vm)
    assert vm.status == VMStatus.ERROR and "Failed to upload ISO" in vm.error_message

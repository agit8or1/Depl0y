"""Cloud image catalogue: upstream support, CPU baseline, and the sync to existing installs."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.api.cloud_images import (
    CLOUD_IMAGE_CATALOGUE, RETIRED_CLOUD_IMAGES, sync_cloud_image_catalogue,
)
from app.core.database import SessionLocal, engine
from app.models.database import (
    Base, CloudImage, OSType, ProxmoxHost, ProxmoxNode, User, UserRole, VirtualMachine,
)
from app.services.cloudinit import (
    CPUBaselineError, check_cpu_baseline, cpu_type_level_ok, required_x86_level,
)
from tests.auth_headers import BearerHeaders

CAT = {i["filename"]: i for i in CLOUD_IMAGE_CATALOGUE}


# ── catalogue contents ────────────────────────────────────────────────────────

def test_catalogue_has_current_releases_and_no_retired_ones():
    names = {i["name"] for i in CLOUD_IMAGE_CATALOGUE}
    for wanted in ("Ubuntu 26.04 LTS (Resolute)", "Debian 13 (Trixie)", "Rocky Linux 10",
                   "AlmaLinux 10 (x86-64-v2)", "CentOS Stream 10", "openSUSE Leap 16.0",
                   "Fedora Cloud 44", "Alpine Linux 3.25"):
        assert wanted in names
    assert not RETIRED_CLOUD_IMAGES & set(CAT)
    assert len(CAT) == len(CLOUD_IMAGE_CATALOGUE)  # filenames are unique


# ── x86-64 level ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("filename,level", [
    ("Rocky-10-GenericCloud-Base.latest.x86_64.qcow2", 3),
    ("CentOS-Stream-GenericCloud-10.qcow2", 3),
    ("AlmaLinux-10-GenericCloud-latest.x86_64_v2.qcow2", 0),   # the v2 build
    ("Rocky-9-GenericCloud-Base.latest.x86_64.qcow2", 0),
    ("AlmaLinux-8-GenericCloud-latest.x86_64.qcow2", 0),
    ("Fedora-Cloud-Base-44.qcow2", 0),
    ("debian-13-generic-amd64.qcow2", 0),
    ("resolute-server-cloudimg-amd64.img", 0),
])
def test_required_level_of_catalogue_images(filename, level):
    i = CAT[filename]
    assert required_x86_level(i["os_type"], i["name"], i["filename"]) == level


def test_required_level_for_custom_rows():
    assert required_x86_level("other", "My Rocky Linux 10.1", "rocky10.qcow2") == 3
    assert required_x86_level("alma", "AlmaLinux 10", "AlmaLinux-10-GenericCloud-latest.x86_64.qcow2") == 3
    assert required_x86_level("alma", "AlmaLinux 8.10", "alma8.qcow2") == 0   # 8.10 is not 10
    assert required_x86_level("ubuntu", "Ubuntu 10.04", "x.img") == 0         # not the EL family


@pytest.mark.parametrize("cpu,ok", [
    ("host", True), (None, True), ("max", True), ("x86-64-v3", True), ("x86-64-v4", True),
    ("x86-64-v3-AES", True), ("Haswell", True), ("EPYC-Rome", True), ("host,flags=+aes", True),
    ("x86-64-v2-AES", False), ("x86-64-v2", False), ("kvm64", False), ("qemu64", False),
    ("SandyBridge", False), ("IvyBridge-IBRS", False), ("Opteron_G5", False),
])
def test_cpu_type_level(cpu, ok):
    assert cpu_type_level_ok(cpu, 3) is ok
    assert cpu_type_level_ok(cpu, 0) is True


def test_check_cpu_baseline_message():
    with pytest.raises(CPUBaselineError, match="x86-64-v3.*x86-64-v2-AES"):
        check_cpu_baseline("rocky", "Rocky Linux 10", "Rocky-10.qcow2", "x86-64-v2-AES")
    assert check_cpu_baseline("rocky", "Rocky Linux 10", "Rocky-10.qcow2", "host") == 3
    assert check_cpu_baseline("rocky", "Rocky Linux 9", "Rocky-9.qcow2", "kvm64") == 0


def test_deploy_fails_fast_on_low_cpu_type():
    from app.services.deployment import DeploymentService
    svc = DeploymentService(MagicMock())
    vm = SimpleNamespace(status=None, status_message="", error_message=None, storage="local",
                         network_bridge="vmbr0", hostname="h", name="h", username="u",
                         password=None, ssh_key=None, cloud_init_config=None, cpu_type="kvm64")
    image = SimpleNamespace(id=1, name="Rocky Linux 10", os_type="rocky",
                            filename="Rocky-10-GenericCloud-Base.latest.x86_64.qcow2")
    proxmox = MagicMock()
    assert svc._deploy_from_cloud_image(vm, MagicMock(), MagicMock(), proxmox, 100, image) is False
    assert "x86-64-v3" in vm.error_message and "kvm64" in vm.error_message
    proxmox.proxmox.nodes.assert_not_called()


# ── DB fixtures ───────────────────────────────────────────────────────────────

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


def _shipped(filename):
    """A URL Depl0y shipped for this filename (previous catalogue first)."""
    from app.api.cloud_images import _PREVIOUSLY_SHIPPED_URLS
    prev = [u for f, u in _PREVIOUSLY_SHIPPED_URLS if f == filename]
    return prev[0] if prev else (CAT[filename]["download_url"] if filename in CAT else "https://example.invalid/old")


def _row(db, filename, **kw):
    base = dict(name="old", os_type="other", version="0", architecture="amd64",
                download_url=_shipped(filename), download_status="pending",
                is_downloaded=False, is_available=True)
    base.update(kw)
    r = CloudImage(filename=filename, **base)
    db.add(r)
    db.commit()
    return r


# ── sync ──────────────────────────────────────────────────────────────────────

def test_sync_fills_an_empty_table_and_is_idempotent(db):
    first = sync_cloud_image_catalogue(db)
    assert len(first["added"]) == len(CLOUD_IMAGE_CATALOGUE)
    assert db.query(CloudImage).count() == len(CLOUD_IMAGE_CATALOGUE)
    again = sync_cloud_image_catalogue(db)
    assert again == {"added": [], "updated": [], "removed": [], "kept_in_use": []}


def test_sync_updates_unused_catalogue_rows_only(db):
    fresh = _row(db, "debian-12-generic-amd64.qcow2", name="Debian 12", version="12", os_type="other")
    busy = _row(db, "noble-server-cloudimg-amd64.img", download_url="https://old.mirror/noble.img",
                is_downloaded=True, download_status="completed", storage_path="/x")
    sync_cloud_image_catalogue(db)
    db.refresh(fresh)
    db.refresh(busy)
    assert fresh.download_url == CAT["debian-12-generic-amd64.qcow2"]["download_url"]
    assert fresh.os_type == "debian" and fresh.name == "Debian 12 (Bookworm)"
    assert busy.download_url == "https://old.mirror/noble.img"      # downloaded: untouched


def test_sync_keeps_rows_that_are_downloading_or_used_by_a_vm(db):
    dl = _row(db, "jammy-server-cloudimg-amd64.img", download_status="downloading")
    used = _row(db, "debian-13-generic-amd64.qcow2")
    db.add(VirtualMachine(name="v", hostname="v", proxmox_host_id=1, node_id=10, os_type=OSType.DEBIAN,
                          cpu_cores=1, memory=512, disk_size=8, username="u", password="p",
                          created_by=1, cloud_image_id=used.id))
    db.commit()
    out = sync_cloud_image_catalogue(db)
    assert {"old"} == set(out["kept_in_use"])
    db.refresh(dl)
    db.refresh(used)
    assert dl.name == used.name == "old"   # untouched


def test_sync_removes_unused_retired_rows_and_keeps_used_or_custom_ones(db):
    _row(db, "focal-server-cloudimg-amd64.img")                                   # retired, unused
    kept = _row(db, "debian-11-generic-amd64.qcow2", is_downloaded=True,
                download_status="completed")                                     # retired, downloaded
    custom = _row(db, "my-appliance.qcow2", name="Appliance")                    # user-added
    out = sync_cloud_image_catalogue(db)
    names = {r.filename for r in db.query(CloudImage).all()}
    assert "focal-server-cloudimg-amd64.img" not in names
    assert kept.filename in names and custom.filename in names
    assert out["removed"] == ["old"]
    db.refresh(custom)
    assert custom.name == "Appliance" and custom.download_url == "https://example.invalid/old"


def test_fetch_latest_runs_the_sync(db, monkeypatch):
    import requests
    monkeypatch.setattr(requests, "head", lambda *a, **k: SimpleNamespace(status_code=404, url=""))
    _row(db, "focal-server-cloudimg-amd64.img")
    from app.main import app
    r = TestClient(app).post("/api/v1/cloud-images/fetch-latest", headers=BearerHeaders("admin"))
    assert r.status_code == 200, r.text
    statuses = {u["status"] for u in r.json()["updated_images"]}
    assert {"added", "removed (end of life)"} <= statuses
    assert db.query(CloudImage).filter_by(filename="resolute-server-cloudimg-amd64.img").count() == 1


def test_create_vm_refuses_v3_image_on_low_cpu_type(db, monkeypatch):
    from app.services.deployment import DeploymentService
    monkeypatch.setattr(DeploymentService, "deploy_linux_vm", lambda self, vm_id: None)
    sync_cloud_image_catalogue(db)
    rocky10 = db.query(CloudImage).filter_by(filename="Rocky-10-GenericCloud-Base.latest.x86_64.qcow2").one()
    body = {"name": "r10", "hostname": "r10", "proxmox_host_id": 1, "node_id": 10, "os_type": "rocky",
            "cpu_cores": 1, "memory": 1024, "disk_size": 10, "username": "u", "password": "Passw0rd!x",
            "cloud_image_id": rocky10.id}
    from app.main import app
    client = TestClient(app)
    r = client.post("/api/v1/vms/", headers=BearerHeaders("admin"), json={**body, "cpu_type": "x86-64-v2-AES"})
    assert r.status_code == 400 and "x86-64-v3" in r.json()["detail"]
    r = client.post("/api/v1/vms/", headers=BearerHeaders("admin"), json={**body, "cpu_type": "host"})
    assert r.status_code in (200, 201), r.text


def test_sync_never_overwrites_an_admin_edited_url(db):
    # An admin pointed a catalogue image at a local mirror (PUT /cloud-images/{id}).
    mirror = _row(db, "debian-12-generic-amd64.qcow2", name="Debian 12 (local mirror)",
                  download_url="http://mirror.lan/debian-12-generic-amd64.qcow2")
    out = sync_cloud_image_catalogue(db)
    db.refresh(mirror)
    assert mirror.download_url == "http://mirror.lan/debian-12-generic-amd64.qcow2"
    assert mirror.name == "Debian 12 (local mirror)"
    assert out["kept_user_modified"] == ["Debian 12 (local mirror)"]
    again = sync_cloud_image_catalogue(db)       # and on every later start
    db.refresh(mirror)
    assert mirror.download_url == "http://mirror.lan/debian-12-generic-amd64.qcow2"
    assert again["updated"] == []


def test_sync_keeps_a_retired_row_an_admin_repointed(db):
    _row(db, "focal-server-cloudimg-amd64.img", download_url="http://mirror.lan/focal.img")
    out = sync_cloud_image_catalogue(db)
    assert "focal-server-cloudimg-amd64.img" in {r.filename for r in db.query(CloudImage).all()}
    assert out["removed"] == []


def test_previously_shipped_urls_cover_every_old_catalogue_filename():
    from app.api.cloud_images import _PREVIOUSLY_SHIPPED_URLS, RETIRED_CLOUD_IMAGES
    shipped = {f for f, _ in _PREVIOUSLY_SHIPPED_URLS}
    assert RETIRED_CLOUD_IMAGES <= shipped        # every retired image was shipped before
    assert all(u.startswith("https://") for _, u in _PREVIOUSLY_SHIPPED_URLS)


# ── legacy and end-of-life labels (duplicate "Flatcar Container Linux") ───────

def test_legacy_flatcar_row_is_labelled_not_deployable_and_names_become_unique(db):
    # What an older install has: the QEMU Flatcar build, downloaded under the same name.
    old = _row(db, "flatcar_production_qemu_image.img", name="Flatcar Container Linux",
               download_url="https://stable.release.flatcar-linux.net/amd64-usr/current/flatcar_production_qemu_image.img",
               is_downloaded=True, download_status="completed", storage_path="/x")
    out = sync_cloud_image_catalogue(db)
    db.refresh(old)
    assert old.name == ("Flatcar Container Linux (legacy QEMU build, not deployable — "
                        "use the Proxmox VE image)")
    assert old.is_downloaded and old.download_url.endswith("qemu_image.img")       # file untouched
    names = [r.name for r in db.query(CloudImage).filter(CloudImage.name.like("Flatcar%")).all()]
    assert len(names) == 2 and len(set(names)) == 2
    assert out["relabelled"] == [old.name]


def test_other_legacy_rows_get_a_legacy_label_and_relabelling_is_idempotent(db):
    fedora = _row(db, "Fedora-Cloud-Base-41.qcow2", name="Fedora Cloud 41",
                  is_downloaded=True, download_status="completed", storage_path="/x")
    pending = _row(db, "Rocky-9-GenericCloud.latest.x86_64.qcow2", name="Rocky Linux 9")  # not downloaded
    sync_cloud_image_catalogue(db)
    again = sync_cloud_image_catalogue(db)
    db.refresh(fedora); db.refresh(pending)
    assert fedora.name == "Fedora Cloud 41 (legacy)"
    assert pending.name == "Rocky Linux 9 (legacy)"          # labelled, never deleted
    assert "relabelled" not in again


def test_retired_rows_kept_in_use_are_labelled_end_of_life(db):
    kept = _row(db, "focal-server-cloudimg-amd64.img", name="Ubuntu 20.04 LTS (Focal)",
                is_downloaded=True, download_status="completed", storage_path="/x")
    sync_cloud_image_catalogue(db)
    sync_cloud_image_catalogue(db)
    db.refresh(kept)
    assert kept.name == "Ubuntu 20.04 LTS (Focal) (end of life)"


def test_user_added_rows_with_a_catalogue_name_are_not_relabelled(db):
    mine = _row(db, "my-flatcar.img", name="Flatcar Container Linux")
    sync_cloud_image_catalogue(db)
    db.refresh(mine)
    assert mine.name == "Flatcar Container Linux"


def test_legacy_list_is_disjoint_from_the_current_catalogue():
    from app.api.cloud_images import LEGACY_CLOUD_IMAGES, LEGACY_NOT_DEPLOYABLE, RETIRED_CLOUD_IMAGES
    current = {i["filename"] for i in CLOUD_IMAGE_CATALOGUE}
    legacy = set(LEGACY_CLOUD_IMAGES) | set(LEGACY_NOT_DEPLOYABLE)
    assert not (legacy & current) and not (legacy & RETIRED_CLOUD_IMAGES)


def test_deploy_still_refuses_the_flatcar_qemu_build():
    from app.services.cloudinit import resolve_os_family
    import pytest as _pytest
    with _pytest.raises(Exception, match="Proxmox VE image"):
        resolve_os_family("flatcar", "Flatcar Container Linux (legacy QEMU build)", "flatcar_production_qemu_image.img")

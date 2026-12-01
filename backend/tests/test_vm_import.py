"""OVA/OVF/VMDK file import: OVF parsing, safe archive extraction, disk detection and the
qemu-img conversion command.

Fixtures are small OVF/OVA files built in tmp_path. qemu-img is never run: the async
subprocess and `subprocess.run` are replaced by recorders.
"""
import asyncio
import io
import json
import os
import tarfile
import zipfile
from types import SimpleNamespace

import pytest

from app.services import vm_import_service as vis

OVF = """<?xml version="1.0" encoding="UTF-8"?>
<Envelope xmlns="http://schemas.dmtf.org/ovf/envelope/1"
          xmlns:ovf="http://schemas.dmtf.org/ovf/envelope/1"
          xmlns:rasd="http://schemas.dmtf.org/wbem/wscim/1/cim-schema/2/CIM_ResourceAllocationSettingData">
  <References>
    <File ovf:id="file1" ovf:href="{disk_file}" ovf:size="1024"/>
  </References>
  <DiskSection>
    <Info>Virtual disks</Info>
    <Disk ovf:diskId="vmdisk1" ovf:capacity="{capacity}" {cap_units} ovf:fileRef="file1"/>
  </DiskSection>
  <VirtualSystem ovf:id="vm">
    <Name>{name}</Name>
    <Description>{description}</Description>
    <VirtualHardwareSection>
      <Item>
        <rasd:AllocationUnits>hertz * 10^6</rasd:AllocationUnits>
        <rasd:ResourceType>3</rasd:ResourceType>
        <rasd:VirtualQuantity>{cpus}</rasd:VirtualQuantity>
      </Item>
      <Item>
        <rasd:AllocationUnits>{mem_units}</rasd:AllocationUnits>
        <rasd:ResourceType>4</rasd:ResourceType>
        <rasd:VirtualQuantity>{memory}</rasd:VirtualQuantity>
      </Item>
    </VirtualHardwareSection>
  </VirtualSystem>
</Envelope>
"""


def make_ovf(path, name="Ubuntu Server 24.04", description="", cpus=2, memory=4096,
             mem_units="byte * 2^20", capacity=40, cap_units='ovf:capacityAllocationUnits="byte * 2^30"',
             disk_file="disk1.vmdk"):
    path.write_text(OVF.format(name=name, description=description, cpus=cpus, memory=memory,
                               mem_units=mem_units, capacity=capacity, cap_units=cap_units,
                               disk_file=disk_file))
    return str(path)


def _add_bytes(tar, name, data=b"", **attrs):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    for k, v in attrs.items():
        setattr(info, k, v)
    tar.addfile(info, io.BytesIO(data))


# ── OVF parsing ───────────────────────────────────────────────────────────

def test_parse_vmware_style_ovf(tmp_path):
    specs = vis.parse_ovf(make_ovf(tmp_path / "a.ovf"))
    assert specs["name"] == "Ubuntu-Server-24-04"
    assert specs["cpu_cores"] == 2
    assert specs["memory_mb"] == 4096
    assert specs["os_type"] == "ubuntu"
    assert specs["disks"] == [{"id": "vmdisk1", "capacity_gb": 40, "file_ref": "file1", "filename": "disk1.vmdk"}]


@pytest.mark.parametrize("units,qty,expected", [
    ("byte * 2^20", 2048, 2048),
    ("byte * 2^30", 8, 8192),      # GiB in DMTF programmatic units
    ("MegaBytes", 1024, 1024),
    ("GigaBytes", 4, 4096),
    ("byte", 2 * 1024 ** 3, 2048),
    ("MegaBytes", 128, 512),       # floor of 512 MB
])
def test_parse_memory_units(tmp_path, units, qty, expected):
    specs = vis.parse_ovf(make_ovf(tmp_path / "m.ovf", mem_units=units, memory=qty))
    assert specs["memory_mb"] == expected


@pytest.mark.parametrize("capacity,cap_units,expected", [
    (40, 'ovf:capacityAllocationUnits="byte * 2^30"', 40),
    (40960, 'ovf:capacityAllocationUnits="byte * 2^20"', 40),
    (20 * 1024 ** 3, "", 20),
    (16, 'ovf:capacityAllocationUnits="GigaBytes"', 16),
])
def test_parse_disk_capacity(tmp_path, capacity, cap_units, expected):
    specs = vis.parse_ovf(make_ovf(tmp_path / "d.ovf", capacity=capacity, cap_units=cap_units))
    assert specs["disks"][0]["capacity_gb"] == expected


@pytest.mark.parametrize("name,description,os_type", [
    ("Windows Server 2022", "", "windows"),
    ("appliance", "Debian 12 bookworm", "debian"),
    ("Rocky-9", "", "rocky"),
    ("fw", "pfSense CE", "pfsense"),
    ("box", "", "other"),
])
def test_parse_os_detection(tmp_path, name, description, os_type):
    specs = vis.parse_ovf(make_ovf(tmp_path / "o.ovf", name=name, description=description))
    assert specs["os_type"] == os_type


def test_parse_garbage_falls_back_to_defaults(tmp_path):
    p = tmp_path / "bad.ovf"
    p.write_text("not xml <<<")
    specs = vis.parse_ovf(str(p))
    assert specs == {"name": "imported-vm", "cpu_cores": 1, "memory_mb": 512, "disks": [],
                     "os_type": "other", "description": ""}


def test_parse_refuses_xml_entity_expansion(tmp_path):
    p = tmp_path / "bomb.ovf"
    p.write_text('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaaaaaaaa">'
                 '<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]>'
                 '<Envelope><VirtualSystem><Name>&b;</Name></VirtualSystem></Envelope>')
    specs = vis.parse_ovf(str(p))
    assert specs["name"] == "imported-vm"     # defusedxml refused; defaults kept


# ── OVA extraction ────────────────────────────────────────────────────────

def _ova(tmp_path, build):
    path = tmp_path / "in.ova"
    with tarfile.open(path, "w") as tar:
        build(tar)
    return str(path)


def test_extract_plain_ova(tmp_path):
    ovf = (tmp_path / "src.ovf")
    make_ovf(ovf)

    def build(tar):
        tar.add(ovf, arcname="vm.ovf")
        _add_bytes(tar, "vm-disk1.vmdk", b"KDMV" + b"\0" * 100)
    dest = tmp_path / "out"
    found = vis.extract_ova(_ova(tmp_path, build), str(dest))
    assert found == str(dest / "vm.ovf")
    assert sorted(os.listdir(dest)) == ["vm-disk1.vmdk", "vm.ovf"]


def test_extract_refuses_traversal_absolute_and_links(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    dest = tmp_path / "out"

    def build(tar):
        _add_bytes(tar, "vm.ovf", b"<Envelope/>")
        _add_bytes(tar, "../escaped.txt", b"x")
        _add_bytes(tar, "sub/../../escaped2.txt", b"x")
        _add_bytes(tar, str(outside / "abs.txt"), b"x")
        _add_bytes(tar, "evil-link", type=tarfile.SYMTYPE, linkname=str(outside))
        _add_bytes(tar, "evil-link/through.txt", b"x")
        _add_bytes(tar, "hard", type=tarfile.LNKTYPE, linkname="/etc/passwd")
        _add_bytes(tar, "dev", type=tarfile.CHRTYPE)
    found = vis.extract_ova(_ova(tmp_path, build), str(dest))
    assert found == str(dest / "vm.ovf")
    assert os.listdir(outside) == []
    assert not (tmp_path / "escaped.txt").exists() and not (tmp_path / "escaped2.txt").exists()
    for name in ("evil-link", "hard", "dev"):
        assert not os.path.islink(dest / name) and not (dest / name).is_file()
    for root, dirs, files in os.walk(dest):
        for n in dirs + files:
            p = os.path.join(root, n)
            assert not os.path.islink(p)
            assert os.path.realpath(p).startswith(str(dest) + os.sep)


def test_extract_refuses_member_through_preexisting_symlink(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    dest = tmp_path / "out"
    dest.mkdir()
    os.symlink(outside, dest / "trap")
    vis.extract_ova(_ova(tmp_path, lambda tar: _add_bytes(tar, "trap/x.txt", b"x")), str(dest))
    assert os.listdir(outside) == []


def test_safe_tar_members_filters(tmp_path):
    path = _ova(tmp_path, lambda tar: [
        _add_bytes(tar, "ok.vmdk", b"x"),
        _add_bytes(tar, "/abs", b"x"),
        _add_bytes(tar, "../up", b"x"),
        _add_bytes(tar, "lnk", type=tarfile.SYMTYPE, linkname="ok.vmdk"),
    ])
    with tarfile.open(path) as tar:
        assert [m.name for m in vis._safe_tar_members(tar, str(tmp_path / "d"))] == ["ok.vmdk"]


def test_extract_zip_fallback_refuses_traversal(tmp_path):
    path = tmp_path / "in.ova"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("vm.ovf", "<Envelope/>")
        zf.writestr("disk.vmdk", b"KDMV")
        zf.writestr("../escaped.txt", "x")
        zf.writestr(zipfile.ZipInfo("/abs.txt"), "x")
    dest = tmp_path / "out"
    assert vis.extract_ova(str(path), str(dest)) == str(dest / "vm.ovf")
    assert sorted(os.listdir(dest)) == ["disk.vmdk", "vm.ovf"]
    assert not (tmp_path / "escaped.txt").exists()
    with zipfile.ZipFile(path) as zf:
        assert [i.filename for i in vis._safe_zip_members(zf, str(dest))] == ["vm.ovf", "disk.vmdk"]


def test_extract_unreadable_archive_returns_none(tmp_path):
    p = tmp_path / "junk.ova"
    p.write_bytes(b"neither tar nor zip")
    assert vis.extract_ova(str(p), str(tmp_path / "out")) is None


# ── disk discovery ────────────────────────────────────────────────────────

def test_find_disk_files_orders_and_skips_descriptors(tmp_path):
    (tmp_path / "small.qcow2").write_bytes(b"q" * 20_000)
    (tmp_path / "big.vhdx").write_bytes(b"v" * 50_000)
    (tmp_path / "sparse.vmdk").write_bytes(b"KDMV" + b"\0" * 100)       # tiny binary VMDK: kept
    (tmp_path / "desc.vmdk").write_text('# Disk DescriptorFile\nRW 10 FLAT "x-flat.vmdk" 0\n')  # text: skipped
    (tmp_path / "vm.ovf").write_text("<Envelope/>")
    (tmp_path / "dir.raw").mkdir()
    found = [os.path.basename(p) for p in vis.find_disk_files(str(tmp_path))]
    assert found == ["big.vhdx", "small.qcow2", "sparse.vmdk"]


# ── qemu-img ──────────────────────────────────────────────────────────────

class FakeProc:
    def __init__(self, rc=0, stderr=b""):
        self.returncode, self._stderr = rc, stderr

    async def communicate(self):
        return b"", self._stderr


@pytest.fixture
def exec_calls(monkeypatch):
    class Calls(list):
        pass
    calls = Calls()
    state = SimpleNamespace(rc=0, stderr=b"")

    async def fake_exec(*args, **kw):
        calls.append(args)
        return FakeProc(state.rc, state.stderr)
    monkeypatch.setattr(vis.asyncio, "create_subprocess_exec", fake_exec)
    calls.state = state
    return calls


@pytest.mark.parametrize("src,fmt", [
    ("/i/disk.vmdk", "vmdk"), ("/i/disk.VHD", "vpc"), ("/i/disk.vhdx", "vhdx"), ("/i/disk.qcow2", "qcow2"),
])
def test_convert_disk_command(exec_calls, src, fmt):
    job = {}
    asyncio.run(vis.convert_disk(src, "/i/out.qcow2", job))
    assert exec_calls == [("qemu-img", "convert", "-f", fmt, "-O", "qcow2", src, "/i/out.qcow2")]
    assert fmt in job["status_message"]


def test_convert_raw_probes_format(exec_calls, monkeypatch):
    probes = []

    def fake_run(cmd, **kw):
        probes.append(cmd)
        return SimpleNamespace(returncode=0, stdout=json.dumps({"format": "raw", "virtual-size": 5 * 1024 ** 3}))
    monkeypatch.setattr(vis.subprocess, "run", fake_run)
    asyncio.run(vis.convert_disk("/i/disk.img", "/i/out.qcow2", {}))
    assert probes == [["qemu-img", "info", "--output=json", "/i/disk.img"]]
    assert exec_calls[0][3] == "raw"
    assert vis._disk_virtual_size_gb("/i/out.qcow2") == 5


def test_qemu_img_missing_defaults(monkeypatch):
    def boom(cmd, **kw):
        raise FileNotFoundError("qemu-img")
    monkeypatch.setattr(vis.subprocess, "run", boom)
    assert vis._qemu_format("/i/x.raw") == "raw"
    assert vis._disk_virtual_size_gb("/i/x.qcow2") == 20


def test_convert_same_qcow2_is_skipped(exec_calls):
    job = {}
    asyncio.run(vis.convert_disk("/i/a.qcow2", "/i/a.qcow2", job))
    assert exec_calls == [] and "skipping" in job["status_message"]


def test_convert_failure_raises_with_stderr(exec_calls):
    exec_calls.state.rc, exec_calls.state.stderr = 1, b"bad vmdk header\n"
    with pytest.raises(RuntimeError, match="bad vmdk header"):
        asyncio.run(vis.convert_disk("/i/a.vmdk", "/i/o.qcow2", {}))


# ── job store ─────────────────────────────────────────────────────────────

def test_job_lifecycle_removes_import_dir(tmp_path):
    jid = vis.create_import_job()
    job = vis.get_import_job(jid)
    assert job["status"] == "uploading" and job in vis.list_import_jobs()
    d = tmp_path / "imp"
    d.mkdir()
    (d / "x.vmdk").write_bytes(b"x")
    job["import_dir"] = str(d)
    vis.delete_import_job(jid)
    assert vis.get_import_job(jid) is None and not d.exists()


def test_run_import_job_without_disks_fails_cleanly(tmp_path):
    jid = vis.create_import_job()
    d = tmp_path / "empty"
    d.mkdir()
    vis.get_import_job(jid)["import_dir"] = str(d)
    asyncio.run(vis.run_import_job(jid, {"proxmox_host_id": 1, "node_id": 1, "storage": "local"}, None))
    job = vis.get_import_job(jid)
    assert job["status"] == "error" and "No disk image files" in job["error"]
    assert not d.exists()       # temp files always cleaned up
    vis.delete_import_job(jid)

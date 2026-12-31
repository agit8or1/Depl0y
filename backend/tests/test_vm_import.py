"""OVA/OVF/VMDK file import: OVF parsing, safe archive extraction, disk detection and the
qemu-img conversion command.

Fixtures are small OVF/OVA files built in tmp_path. qemu-img is replaced by a recorder, except
in the last test, which needs the real one.
"""
import asyncio
import io
import json
import os
import shutil
import subprocess
import tarfile
import zipfile
from types import SimpleNamespace

import pytest

from app.core.errors import PublicError
from app.services import disk_image, execution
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
    found = vis.extract_archive(_ova(tmp_path, build), str(dest))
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
    found = vis.extract_archive(_ova(tmp_path, build), str(dest))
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
    vis.extract_archive(_ova(tmp_path, lambda tar: _add_bytes(tar, "trap/x.txt", b"x")), str(dest))
    assert os.listdir(outside) == []


def test_extract_ignores_modes_and_reports_conflicting_names(tmp_path):
    def with_modes(tar):
        info = tarfile.TarInfo("sub/tool.vmdk")
        info.size, info.mode = 1, 0o6777
        tar.addfile(info, io.BytesIO(b"x"))

    dest = tmp_path / "modes"
    vis.extract_archive(_ova(tmp_path, with_modes), str(dest))
    assert (dest / "sub" / "tool.vmdk").read_bytes() == b"x"
    assert (dest / "sub" / "tool.vmdk").stat().st_mode & 0o7111 == 0

    def conflicting(tar):
        _add_bytes(tar, "a", b"file")
        _add_bytes(tar, "a/b", b"needs a to be a folder")

    with pytest.raises(PublicError):
        vis.extract_archive(_ova(tmp_path, conflicting), str(tmp_path / "conflict"))


def test_extract_zip_fallback_refuses_traversal(tmp_path):
    path = tmp_path / "in.ova"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("vm.ovf", "<Envelope/>")
        zf.writestr("disk.vmdk", b"KDMV")
        zf.writestr("../escaped.txt", "x")
        zf.writestr(zipfile.ZipInfo("/abs.txt"), "x")
    dest = tmp_path / "out"
    assert vis.extract_archive(str(path), str(dest)) == str(dest / "vm.ovf")
    assert sorted(os.listdir(dest)) == ["disk.vmdk", "vm.ovf"]
    assert not (tmp_path / "escaped.txt").exists()


def test_extract_unreadable_archive_is_reported(tmp_path):
    p = tmp_path / "junk.ova"
    p.write_bytes(b"neither tar nor zip")
    with pytest.raises(PublicError, match="damaged"):
        vis.extract_archive(str(p), str(tmp_path / "out"))


def _many_entries(tar):
    for i in range(5):
        _add_bytes(tar, f"f{i}", b"x" * 100)


@pytest.mark.parametrize("limit,value", [("MAX_ARCHIVE_ENTRIES", 4), ("MAX_EXTRACTED", 499)])
@pytest.mark.parametrize("kind", ["tar", "zip"])
def test_archive_limits(tmp_path, monkeypatch, limit, value, kind):
    if kind == "tar":
        path = _ova(tmp_path, _many_entries)
    else:
        path = str(tmp_path / "in.zip")
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for i in range(5):
                z.writestr(f"f{i}", b"x" * 100)
    monkeypatch.setattr(disk_image, limit, value)
    with pytest.raises(PublicError) as caught:
        vis.extract_archive(path, str(tmp_path / "out"))
    assert caught.value.status_code == 413
    assert os.listdir(tmp_path / "out") == []


def test_archive_needs_free_space(tmp_path, monkeypatch):
    monkeypatch.setattr(disk_image.shutil, "disk_usage", lambda p: SimpleNamespace(free=disk_image.RESERVE + 499))
    with pytest.raises(PublicError) as caught:
        vis.extract_archive(_ova(tmp_path, _many_entries), str(tmp_path / "out"))
    assert caught.value.status_code == 507 and os.listdir(tmp_path / "out") == []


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

GIB = 1 << 30


@pytest.fixture
def qemu(monkeypatch, tmp_path):
    """Records qemu-img calls; `info` maps a file name to its `qemu-img info` answer."""
    state = SimpleNamespace(calls=[], info={}, convert_ok=True)

    def run_local(argv, *, timeout, **kw):
        assert timeout and argv[0] == "qemu-img"
        state.calls.append(argv[1:])
        name = os.path.basename(argv[-1])
        if argv[1] == "info":
            answer = state.info.get(name)
            return execution.Result(0 if answer else 1, json.dumps(answer), "" if answer else "bad header /secret/path")
        if argv[1] == "measure":
            return execution.Result(0, json.dumps({"required": 1000}), "")
        return execution.Result(0 if state.convert_ok else 1, "", "write error /secret/path")
    monkeypatch.setattr(disk_image, "run_local", run_local)

    def image(name, fmt, **extra):
        path = tmp_path / name
        path.write_bytes(b"x")
        if fmt == "vmdk":
            extra.setdefault("format-specific", {"data": {"extents": [{"filename": str(path)}]}})
        state.info[name] = {"format": fmt, "virtual-size": 5 * GIB, **extra}
        return str(path)
    state.image = image
    state.prepare = lambda path: asyncio.run(vis.prepare_disk(path, str(tmp_path), {}))
    return state


@pytest.mark.parametrize("name,fmt", [("d.vmdk", "vmdk"), ("d.VHD", "vpc"), ("d.vhdx", "vhdx"), ("d.raw", "raw"),
                                      ("d-flat.vmdk", "raw"), ("d.img", "raw")])
def test_disks_are_converted_with_an_explicit_format(qemu, tmp_path, name, fmt):
    path = qemu.image(name, fmt)
    image = qemu.prepare(path)
    out = str(tmp_path / "import-disk.qcow2")
    assert qemu.calls[-1] == ["convert", "-f", fmt, "-O", "qcow2", path, out]
    assert (image.path, image.format, image.size_gb) == (out, "qcow2", 5)


@pytest.mark.parametrize("name", ["d.qcow2", "cloud.img"])
def test_qcow2_is_checked_and_kept(qemu, name):
    path = qemu.image(name, "qcow2")
    assert qemu.prepare(path).path == path
    assert ["info", "--output=json", "-f", "qcow2", path] in qemu.calls
    assert not any(c[0] == "convert" for c in qemu.calls)


@pytest.mark.parametrize("name,fmt,extra", [
    ("d.qcow2", "qcow2", {"backing-filename": "/etc/hostname"}),
    ("d.qcow2", "qcow2", {"full-backing-filename": "/etc/hostname"}),
    ("d.img", "qcow2", {"backing-filename": "/etc/hostname"}),
    ("d.qcow2", "qcow2", {"format-specific": {"data": {"data-file": "/etc/hostname"}}}),
    ("d.vmdk", "vmdk", {"format-specific": {"data": {"extents": [{"filename": "/etc/hostname"}]}}}),
    ("d.vmdk", "vmdk", {"format-specific": {"data": {}}}),
    ("d.qcow2", "qcow2", {"encrypted": True}),
    ("d.qcow2", "qcow2", {"virtual-size": 1 << 60}),
    ("d.qcow2", "qcow2", {"virtual-size": 0}),
    ("d.img", "nbd", {}),
])
def test_unsafe_images_are_refused_before_anything_reads_them(qemu, name, fmt, extra):
    """2.2.145 and earlier converted them, which copied files of the Depl0y server into the VM's disk."""
    with pytest.raises(PublicError):
        qemu.prepare(qemu.image(name, fmt, **extra))
    assert {c[0] for c in qemu.calls} == {"info"}


def test_errors_do_not_show_tool_output(qemu, tmp_path):
    path = qemu.image("d.raw", "raw")
    qemu.convert_ok = False
    with pytest.raises(PublicError) as caught:
        qemu.prepare(path)
    assert "secret" not in str(caught.value)
    (tmp_path / "bad.vmdk").write_bytes(b"x")
    with pytest.raises(PublicError) as caught:
        qemu.prepare(str(tmp_path / "bad.vmdk"))
    assert "secret" not in str(caught.value)


def test_linked_disk_files_are_ignored(tmp_path):
    os.symlink("/etc/hostname", tmp_path / "d.raw")
    assert vis.find_disk_files(str(tmp_path)) == []
    with pytest.raises(PublicError):
        disk_image.inspect(str(tmp_path / "d.raw"))


QEMU_IMG = os.environ.get("DEPL0Y_TEST_QEMU_IMG") or shutil.which("qemu-img")


@pytest.mark.skipif(not QEMU_IMG, reason="qemu-img is not installed")
def test_with_the_real_qemu_img(tmp_path, monkeypatch):
    monkeypatch.setattr(disk_image, "QEMU_IMG", QEMU_IMG)

    def create(*args):
        subprocess.run([QEMU_IMG, "create", "-q", *map(str, args)], check=True)
    base = tmp_path / "base.raw"
    base.write_bytes(b"marker" + b"\0" * (1 << 20))
    create("-f", "qcow2", "-b", base, "-F", "raw", tmp_path / "linked.qcow2")
    shutil.copy(tmp_path / "linked.qcow2", tmp_path / "linked.img")
    create("-f", "qcow2", "-o", f"data_file={tmp_path}/data.raw,data_file_raw=on", tmp_path / "external.qcow2", "1M")
    create("-f", "vmdk", "-o", "subformat=monolithicFlat", tmp_path / "flat.vmdk", "1M")
    for name in ("linked.qcow2", "linked.img", "external.qcow2", "flat.vmdk"):
        with pytest.raises(PublicError, match="refers to other files"):
            disk_image.inspect(str(tmp_path / name))
    create("-f", "vmdk", tmp_path / "whole.vmdk", "8M")
    for name in ("whole.vmdk", "base.raw", "flat-flat.vmdk"):
        image = asyncio.run(vis.prepare_disk(str(tmp_path / name), str(tmp_path), {}))
        assert disk_image.inspect(image.path).format == "qcow2"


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

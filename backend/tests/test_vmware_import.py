"""VMware ESXi / vCenter import (vmware_service) against a fake pyVmomi.

No ESXi host is contacted: SmartConnect/Disconnect, the `vim` type namespace, the TLS
pinning context and the datastore HTTP downloads are all replaced. The fake inventory
is built from plain objects whose classes stand in for vim.VirtualMachine,
vim.Datacenter and vim.vm.device.VirtualDisk, so the service's isinstance() checks run
for real.
"""
import os
import sys
import types
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlparse

import pytest
import requests

# CI installs pyvmomi from requirements.txt; fall back to stub modules so the module
# under test still imports where it is missing (the tests never use the real one).
try:
    import pyVmomi  # noqa: F401
    import pyVim.connect  # noqa: F401
except ImportError:  # pragma: no cover
    _pv = types.ModuleType("pyVmomi")
    _pv.vim = SimpleNamespace()
    _pvim = types.ModuleType("pyVim")
    _conn = types.ModuleType("pyVim.connect")
    _conn.SmartConnect = _conn.Disconnect = lambda *a, **k: None
    _pvim.connect = _conn
    sys.modules.update({"pyVmomi": _pv, "pyVim": _pvim, "pyVim.connect": _conn})

from app.services import vmware_service as vs  # noqa: E402


# ── fake vim ──────────────────────────────────────────────────────────────

class FakeVirtualMachine:
    def __init__(self, moid, name, guest_id, guest_full, cpus, mem, disks, parent=None, power="poweredOff"):
        self._moId = moid
        self.name = name
        self.parent = parent
        self.runtime = SimpleNamespace(powerState=power)
        self.config = SimpleNamespace(
            guestId=guest_id, guestFullName=guest_full,
            hardware=SimpleNamespace(numCPU=cpus, memoryMB=mem, device=disks),
        )


class FakeDatacenter:
    def __init__(self, name, parent=None):
        self.name, self.parent = name, parent


class FakeVirtualDisk:
    def __init__(self, label, cap_gb, backing):
        self.capacityInKB = cap_gb * 1024 * 1024
        self.deviceInfo = SimpleNamespace(label=label)
        self.backing = SimpleNamespace(fileName=backing)


class FakeNic:
    deviceInfo = SimpleNamespace(label="Network adapter 1")


FAKE_VIM = SimpleNamespace(
    VirtualMachine=FakeVirtualMachine,
    Datacenter=FakeDatacenter,
    vm=SimpleNamespace(device=SimpleNamespace(VirtualDisk=FakeVirtualDisk)),
)


class BrokenVM:
    name = "broken"
    _moId = "vm-999"

    @property
    def config(self):
        raise RuntimeError("no permission to read config")


class FakeContainer:
    def __init__(self, view):
        self.view = view
        self.destroyed = False

    def Destroy(self):
        self.destroyed = True


class FakeSI:
    def __init__(self, vms):
        self.vms = {vm._moId: vm for vm in vms if hasattr(vm, "_moId")}
        self.container = FakeContainer(list(vms))
        self.view_args = None
        root = object()
        self.content = SimpleNamespace(
            about=SimpleNamespace(fullName="VMware ESXi 8.0.2 build-22380479", version="8.0.2",
                                  build="22380479", apiType="HostAgent"),
            rootFolder=root,
            viewManager=SimpleNamespace(CreateContainerView=self._view),
            searchIndex=SimpleNamespace(FindByMOID=lambda moid: self.vms.get(moid)),
        )

    def _view(self, folder, types_, recursive):
        self.view_args = (folder, types_, recursive)
        return self.container

    def RetrieveContent(self):
        return self.content


@pytest.fixture
def esxi(monkeypatch):
    """Patch pyVmomi + TLS; returns a state object the test fills with VMs."""
    state = SimpleNamespace(vms=[], si=None, connects=[], disconnects=0)

    def smart_connect(**kw):
        state.connects.append(kw)
        state.si = FakeSI(state.vms)
        return state.si

    def disconnect(si):
        assert si is state.si
        state.disconnects += 1

    monkeypatch.setattr(vs, "vim", FAKE_VIM)
    monkeypatch.setattr(vs, "SmartConnect", smart_connect)
    monkeypatch.setattr(vs, "Disconnect", disconnect)
    monkeypatch.setattr(vs.tls_trust, "websocket_ssl_context", lambda h, p: ("pinned-ctx", h, p))
    return state


class FakeResp:
    def __init__(self, url, status=200, body=b""):
        self.url, self.status_code, self._body = url, status, body
        self.headers = {"Content-Length": str(len(body))}

    @property
    def text(self):
        return self._body.decode()

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} for {self.url}", response=self)

    def iter_content(self, chunk_size):
        for i in range(0, len(self._body), 3):    # several chunks
            yield self._body[i:i + 3]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def datastore(monkeypatch):
    """Fake datastore HTTP: maps (dsName, path) -> bytes; records requests."""
    files, gets = {}, []

    def fake_get(url, auth=None, verify=None, stream=False, timeout=None):
        u = urlparse(url)
        q = parse_qs(u.query)
        key = (q["dsName"][0], unquote(u.path[len("/folder/"):]))
        gets.append(dict(url=url, key=key, dc=q["dcPath"][0], auth=auth, verify=verify, stream=stream))
        if key not in files:
            return FakeResp(url, 404)
        return FakeResp(url, 200, files[key])

    monkeypatch.setattr(vs.requests, "get", fake_get)
    return SimpleNamespace(files=files, gets=gets)


def _std_vm(parent=None, disks=None):
    dc = FakeDatacenter("DC-East")
    folder = SimpleNamespace(name="vm", parent=dc)
    return FakeVirtualMachine(
        "vm-42", "web 01 (prod)", "ubuntu64Guest", "Ubuntu Linux (64-bit)", 4, 8192,
        disks if disks is not None else [
            FakeVirtualDisk("Hard disk 1", 40, "[datastore1] web01/web01.vmdk"),
            FakeNic(),
        ],
        parent=parent or folder, power="poweredOn",
    )


FLAT_DESC = b'''# Disk DescriptorFile
version=1
createType="vmfs"
# Extent description
RW 83886080 VMFS "web01-flat.vmdk"
'''


# ── connect / test_connection ─────────────────────────────────────────────

def test_test_connection_reports_about_and_disconnects(esxi):
    info = vs.test_connection("esxi.invalid", "root", "pw", 443, verify_ssl=False)
    assert info == {"full_name": "VMware ESXi 8.0.2 build-22380479", "version": "8.0.2",
                    "build": "22380479", "api_type": "HostAgent"}
    [kw] = esxi.connects
    assert kw["host"] == "esxi.invalid" and kw["user"] == "root" and kw["pwd"] == "pw"
    # Unverified mode uses the TLS-pinning context, never an unchecked one.
    assert kw["sslContext"] == ("pinned-ctx", "esxi.invalid", 443)
    assert esxi.disconnects == 1


def test_verify_ssl_uses_ca_verifying_context(esxi):
    import ssl
    vs.test_connection("esxi.invalid", "root", "pw", 8443, verify_ssl=True)
    ctx = esxi.connects[0]["sslContext"]
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    assert esxi.connects[0]["port"] == 8443


def test_connect_failure_propagates(esxi, monkeypatch):
    def refuse(**kw):
        raise vs.ssl.SSLError("certificate changed")
    monkeypatch.setattr(vs, "SmartConnect", refuse)
    with pytest.raises(vs.ssl.SSLError):
        vs.test_connection("esxi.invalid", "root", "pw")


# ── list_vms ──────────────────────────────────────────────────────────────

def test_list_vms(esxi):
    win = FakeVirtualMachine("vm-7", "dc01", "windows2019srv_64Guest", "Microsoft Windows Server 2019", 2, 4096,
                             [FakeVirtualDisk("Hard disk 1", 60, "[ds2] dc01/dc01.vmdk"),
                              FakeVirtualDisk("Hard disk 2", 100, "[ds2] dc01/dc01_1.vmdk")])
    esxi.vms[:] = [_std_vm(), win, BrokenVM()]
    vms = vs.list_vms("esxi.invalid", "root", "pw")
    assert esxi.si.view_args[1] == [FakeVirtualMachine] and esxi.si.view_args[2] is True
    assert esxi.si.container.destroyed and esxi.disconnects == 1
    assert [v["moref"] for v in vms] == ["vm-42", "vm-7"]           # broken VM skipped, not fatal
    web, dc = vms
    assert web == {
        "moref": "vm-42", "name": "web 01 (prod)", "cpu_cores": 4, "memory_mb": 8192,
        "os": "Ubuntu Linux (64-bit)", "guest_id": "ubuntu64Guest", "os_type": "ubuntu",
        "power_state": "poweredOn",
        "disks": [{"label": "Hard disk 1", "capacity_gb": 40, "backing": "[datastore1] web01/web01.vmdk"}],
        "total_disk_gb": 40,
    }
    assert dc["os_type"] == "windows" and dc["total_disk_gb"] == 160


@pytest.mark.parametrize("guest_id,os_type", [
    ("debian12_64Guest", "debian"), ("centos8_64Guest", "centos"), ("rhel9_64Guest", "centos"),
    ("rockylinux_64Guest", "rocky"), ("almalinux_64Guest", "alma"), ("freebsd13_64Guest", "freebsd"),
    ("otherLinux64Guest", "other"), ("", "other"), (None, "other"),
])
def test_os_from_guest_id(guest_id, os_type):
    assert vs._os_from_guest_id(guest_id) == os_type


# ── VMDK helpers ──────────────────────────────────────────────────────────

def test_parse_vmdk_extents_variants():
    text = '''# Disk DescriptorFile
RW 4192256 SPARSE "big-s001.vmdk"
RW 4192256 SPARSE "big-s002.vmdk"
RDONLY 2048 FLAT "base-flat.vmdk" 0
NOACCESS 10 ZERO
ddb.adapterType = "lsilogic"
'''
    assert vs._parse_vmdk_extents(text) == ["big-s001.vmdk", "big-s002.vmdk", "base-flat.vmdk"]


def test_datastore_url_and_datacenter_path(esxi):
    url = vs._datastore_url("esxi.invalid", 443, "DC East", "datastore 1", "my vm/my vm.vmdk")
    assert url == ("https://esxi.invalid:443/folder/my%20vm/my%20vm.vmdk"
                   "?dcPath=DC%20East&dsName=datastore%201")
    assert vs._vmdk_folder("a/b/c.vmdk") == "a/b/" and vs._vmdk_folder("c.vmdk") == ""
    vm = _std_vm()
    assert vs._get_datacenter_path(None, vm) == "DC-East"
    orphan = _std_vm(parent=SimpleNamespace(parent=None))
    assert vs._get_datacenter_path(None, orphan) == "ha-datacenter"


# ── cold copy (download_vm_disks) ─────────────────────────────────────────

def test_download_flat_vmdk(esxi, datastore, tmp_path):
    esxi.vms[:] = [_std_vm()]
    payload = b"0123456789" * 10
    datastore.files[("datastore1", "web01/web01.vmdk")] = FLAT_DESC
    datastore.files[("datastore1", "web01/web01-flat.vmdk")] = payload
    job = {}
    vs.download_vm_disks("job1", "esxi.invalid", "root", "pw", 443, False, "vm-42", str(tmp_path), job)

    assert (tmp_path / "disk0.vmdk").read_bytes() == FLAT_DESC
    assert (tmp_path / "web01-flat.vmdk").read_bytes() == payload
    assert job["disk_files"] == ["web01-flat.vmdk"]
    assert job["progress"] == 55 and "Download complete" in job["status_message"]
    assert job["specs"] == {
        "name": "web-01--prod-", "cpu_cores": 4, "memory_mb": 8192, "os_type": "ubuntu",
        "description": "Imported from VMware (esxi.invalid): web 01 (prod)",
        "disks": [{"id": "disk0", "capacity_gb": 40, "file_ref": "disk0", "filename": "web01.vmdk"}],
    }
    assert [g["key"] for g in datastore.gets] == [("datastore1", "web01/web01.vmdk"),
                                                    ("datastore1", "web01/web01-flat.vmdk")]
    assert all(g["dc"] == "DC-East" and g["auth"] == ("root", "pw") for g in datastore.gets)
    assert datastore.gets[1]["stream"] is True
    assert esxi.disconnects == 1


def test_download_multi_extent_multi_disk(esxi, datastore, tmp_path):
    vm = _std_vm(disks=[
        FakeVirtualDisk("Hard disk 1", 4, "[ds1] big/big.vmdk"),
        FakeVirtualDisk("Hard disk 2", 1, "[ds2] big/data.vmdk"),
    ])
    esxi.vms[:] = [vm]
    datastore.files[("ds1", "big/big.vmdk")] = b'RW 4 SPARSE "big-s001.vmdk"\nRW 4 SPARSE "big-s002.vmdk"\n'
    datastore.files[("ds1", "big/big-s001.vmdk")] = b"AAAA"
    datastore.files[("ds1", "big/big-s002.vmdk")] = b"BBBB"
    datastore.files[("ds2", "big/data.vmdk")] = b"# no extents listed\n"
    datastore.files[("ds2", "big/data-flat.vmdk")] = b"DDDD"      # conventional fallback name
    job = {}
    vs.download_vm_disks("j", "esxi.invalid", "root", "pw", 443, False, "vm-42", str(tmp_path), job)
    assert job["disk_files"] == ["big-s001.vmdk", "big-s002.vmdk", "data-flat.vmdk"]
    assert [d["capacity_gb"] for d in job["specs"]["disks"]] == [4, 1]
    assert (tmp_path / "data-flat.vmdk").read_bytes() == b"DDDD"


def test_missing_extent_falls_back_to_descriptor(esxi, datastore, tmp_path):
    esxi.vms[:] = [_std_vm()]
    datastore.files[("datastore1", "web01/web01.vmdk")] = b"# streamOptimized, no extent lines\n"
    job = {}
    vs.download_vm_disks("j", "esxi.invalid", "root", "pw", 443, False, "vm-42", str(tmp_path), job)
    assert job["disk_files"] == ["disk0.vmdk"]


def test_unknown_moref(esxi, datastore, tmp_path):
    esxi.vms[:] = [_std_vm()]
    with pytest.raises(RuntimeError, match="not found"):
        vs.download_vm_disks("j", "esxi.invalid", "root", "pw", 443, False, "vm-1", str(tmp_path), {})
    assert esxi.disconnects == 1 and datastore.gets == []


def test_vm_without_disks(esxi, datastore, tmp_path):
    esxi.vms[:] = [_std_vm(disks=[FakeNic()])]
    with pytest.raises(RuntimeError, match="No virtual disks"):
        vs.download_vm_disks("j", "esxi.invalid", "root", "pw", 443, False, "vm-42", str(tmp_path), {})


def test_descriptor_download_error(esxi, datastore, tmp_path):
    esxi.vms[:] = [_std_vm()]
    with pytest.raises(RuntimeError, match="VMDK descriptor"):
        vs.download_vm_disks("j", "esxi.invalid", "root", "pw", 443, False, "vm-42", str(tmp_path), {})
    assert esxi.disconnects == 1


@pytest.mark.parametrize("extent", ["../../escape.vmdk", "/etc/cron.d/evil", "sub/x.vmdk", ".."])
def test_unsafe_extent_names_are_refused(esxi, datastore, tmp_path, extent):
    dest = tmp_path / "import"
    dest.mkdir()
    esxi.vms[:] = [_std_vm()]
    datastore.files[("datastore1", "web01/web01.vmdk")] = f'RW 8 FLAT "{extent}" 0\n'.encode()
    with pytest.raises(RuntimeError, match="unsafe VMDK extent"):
        vs.download_vm_disks("j", "esxi.invalid", "root", "pw", 443, False, "vm-42", str(dest), {})
    assert sorted(os.listdir(dest)) == ["disk0.vmdk"]
    assert not (tmp_path / "escape.vmdk").exists()
    assert len(datastore.gets) == 1          # the extent was never requested

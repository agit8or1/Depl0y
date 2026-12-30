"""Operators manage guests; options that reach the Proxmox node itself are for administrators.

2.2.145 and earlier forwarded any option to Proxmox under Depl0y's own (usually root) account.
"""
from types import SimpleNamespace as NS

import pytest

from app.core import guest_options as go
from app.core.errors import PublicError
from app.models import UserRole
from tests.test_vm_config_edit import API, MINE, client, db, hdr, pve  # noqa: F401 - fixtures

OPERATOR, ADMIN = NS(role=UserRole.OPERATOR), NS(role=UserRole.ADMIN)
NODE = f"{API}/pve-node/{MINE}/nodes/pve-a"
VM = f"{API}/pve-vm/{MINE}/pve-a/101"
VOLUME = "local-lvm:vm-101-disk-0"

REACHES_THE_NODE = [
    (go.VM, {"args": "-device x"}), (go.VM, {"hookscript": "local:snippets/x.sh"}), (go.VM, {"hostpci0": "0000:01:00.0"}),
    (go.VM, {"hostpci12": "0000:01:00.0"}), (go.VM, {"parallel0": "/dev/parport0"}), (go.VM, {"skiplock": 1}),
    (go.VM, {"lock": "backup"}), (go.VM, {"virtiofs0": "share"}), (go.VM, {"future-option": 1}),
    (go.VM, {"serial0": "/dev/ttyS0"}), (go.VM, {"usb0": "host=046d:c52b"}), (go.VM, {"usb0": "spice,host=1-1"}),
    (go.VM, {"rng0": "source=/dev/sda"}), (go.VM, {"rng0": "/dev/sda"}),
    (go.VM, {"scsi0": "/dev/sda"}), (go.VM, {"scsi0": "file=/dev/sda"}), (go.VM, {"ide2": "cdrom,media=cdrom"}),
    (go.VM, {"scsi1": "local-lvm:0,import-from=/etc/shadow"}), (go.VM, {"scsi1": "local:../../etc/shadow"}),
    (go.VM, {"scsi1": "local:/etc/shadow"}), (go.VM, {"scsi1": f"{VOLUME},unknown=1"}), (go.VM, {"efidisk0": "/dev/sdb"}),
    (go.VM, {"delete": "hookscript"}), (go.VM, {"delete": "cores,args"}),
    (go.VM_CREATE, {"archive": "/etc/passwd"}), (go.VM_CREATE, {"archive": "-"}),
    (go.CONTAINER, {"mp0": "/etc,mp=/mnt"}), (go.CONTAINER, {"mp0": "volume=/etc,mp=/mnt"}), (go.CONTAINER, {"rootfs": "/dev/sda"}),
    (go.CONTAINER, {"dev0": "/dev/sda"}), (go.CONTAINER, {"hookscript": "local:snippets/x.sh"}),
    (go.CONTAINER, {"lxc.mount.entry": "/etc mnt none bind"}), (go.CONTAINER, {"features": "nesting=1,mknod=1"}),
    (go.CONTAINER, {"features": "mount=nfs"}), (go.CONTAINER, {"debug": 1}),
    (go.CONTAINER_CREATE, {"ostemplate": "/root/x.tar"}),
    (go.BACKUP, {"script": "/tmp/x"}), (go.BACKUP, {"dumpdir": "/etc"}), (go.BACKUP, {"tmpdir": "/etc"}),
    (go.BACKUP, {"exclude-path": "/x"}), (go.BACKUP, {"prune-backups": "keep-last=0"}), (go.BACKUP, {"remove": 1}),
    (go.BACKUP, {"maxfiles": 1}), (go.BACKUP, {"keep-last": 1}), (go.BACKUP, {"stdexcludes": 0}),
    (go.REPLICATION, {"remove_job": "full"}),
]


@pytest.mark.parametrize("allowed,options", REACHES_THE_NODE)
def test_operator_is_refused_what_an_administrator_may_set(allowed, options):
    with pytest.raises(PublicError) as caught:
        go.check_options(options, allowed, OPERATOR)
    assert caught.value.status_code == 403 and "administrator" in caught.value.detail
    assert go.check_options(options, allowed, ADMIN) == options


@pytest.mark.parametrize("allowed,options", [
    (go.VM, {"cores": 4, "description": "a, b=c\nsecond line", "tags": "a;b", "onboot": True, "cpu": "host,flags=+aes"}),
    (go.VM, {"scsi0": f"{VOLUME},size=32G,discard=on,ssd=1,iothread=1", "net12": "virtio=AA:BB:CC:00:11:22,bridge=vmbr0"}),
    (go.VM, {"ide2": "none,media=cdrom", "scsi1": "local-lvm:32", "virtio0": "local:101/vm-101-disk-0.qcow2"}),
    (go.VM, {"ide2": "local:iso/Windows 11 (x64).iso,media=cdrom", "rng0": "source=/dev/urandom,max_bytes=1024"}),
    (go.VM, {"scsi0": "ceph:0,import-from=local:import/disk.vmdk,format=raw", "serial0": "socket", "usb0": "host=spice,usb3=1"}),
    (go.VM, {"efidisk0": "local-lvm:1,efitype=4m,pre-enrolled-keys=1", "tpmstate0": "local-lvm:1,version=v2.0"}),
    (go.VM, {"cicustom": "user=local:snippets/a.yml", "delete": "ide2,unused0,net1", "ipconfig0": "ip=dhcp"}),
    (go.VM_CREATE, {"vmid": 101, "archive": "pbs:backup/vm/100/2026-12-01T00:00:00Z", "storage": "local-lvm", "unique": 1}),
    (go.CONTAINER, {"mp0": "local-lvm:10,mp=/mnt/data,acl=1", "rootfs": "local-lvm:8", "features": "nesting=1,keyctl=1"}),
    (go.CONTAINER, {"delete": "mp0", "hostname": "web", "unprivileged": 1}),
    (go.BACKUP, {"vmid": "101", "storage": "pbs", "mode": "snapshot", "compress": "zstd", "node": "pve-a"}),
    (go.FIREWALL_RULE, {"type": "in", "action": "ACCEPT", "proto": "tcp", "dport": "22", "enable": 1}),
])
def test_everyday_options_still_work_for_operators(allowed, options):
    assert go.check_options(options, allowed, OPERATOR) == options


@pytest.mark.parametrize("options", [{"cores": {"a": 1}}, {"cores": [1, 2]}, {"a b": 1}, {"": 1}, {"x\n": 1}, {"-x": 1}])
@pytest.mark.parametrize("user", [OPERATOR, ADMIN])
def test_malformed_options_are_refused_for_everyone(options, user):
    with pytest.raises(PublicError) as caught:
        go.check_options(options, go.VM, user)
    assert caught.value.status_code == 422


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com/x", "https://", "https://a b/x"])
def test_download_urls(url):
    with pytest.raises(PublicError):
        go.check_options({"url": url}, go.DOWNLOAD, OPERATOR)
    assert go.check_options({"url": "http://192.0.2.10/internal/mirror.iso"}, go.DOWNLOAD, OPERATOR)


# ── every route applies them ────────────────────────────────────────────────

ROUTES = [
    ("PUT", f"{VM}/config", {"args": "-x"}), ("PUT", f"{VM}/config", {"hookscript": "local:snippets/x"}),
    ("PUT", f"{VM}/config", {"efidisk0": "/dev/sdb"}), ("PUT", f"{VM}/cloudinit", {"cicustom": "user=/etc/shadow:snippets/x"}),
    ("POST", f"{VM}/usb", {"host": "046d:c52b"}), ("POST", f"{VM}/serial", {"type": "/dev/ttyS0"}),
    ("POST", f"{VM}/pci", {"pciid": "0000:01:00.0"}), ("POST", f"{VM}/backup", {"storage": "pbs", "remove": 1}),
    ("PUT", f"{VM}/firewall/options", {"nope": 1}),
    ("POST", f"{NODE}/qemu", {"vmid": 101, "args": "-x"}), ("POST", f"{NODE}/qemu/101/restore", {"archive": "/etc/passwd"}),
    ("POST", f"{NODE}/lxc", {"vmid": 150, "ostemplate": "local:vztmpl/a.tar", "hookscript": "x"}),
    ("POST", f"{NODE}/lxc", {"vmid": 150, "ostemplate": "local:vztmpl/a.tar", "features": "nesting=1"}),    # privileged
    ("POST", f"{NODE}/lxc/150/restore", {"archive": "/etc/passwd"}),
    ("PUT", f"{NODE}/lxc/150/config", {"mp0": "/etc,mp=/x"}), ("PUT", f"{NODE}/lxc/150/config", {"features": "nesting=1"}),
    ("POST", f"{NODE}/lxc/150/clone", {"newid": 151, "nope": 1}), ("POST", f"{NODE}/lxc/150/resize", {"disk": "rootfs", "nope": 1}),
    ("POST", f"{NODE}/lxc/150/snapshots", {"snapname": "a", "nope": 1}),
    ("POST", f"{NODE}/lxc/150/firewall/rules", {"type": "in", "nope": 1}),
    ("PUT", f"{NODE}/lxc/150/firewall/rules/0", {"nope": 1}), ("PUT", f"{NODE}/lxc/150/firewall/options", {"nope": 1}),
    ("POST", f"{NODE}/vzdump", {"vmid": "101", "script": "/tmp/x"}),
    ("POST", f"{API}/pve-node/{MINE}/cluster/backup/job1/run", {"node": "pve-a", "dumpdir": "/etc"}),
    ("POST", f"{NODE}/storage/local/download-url", {"url": "https://example.com/x", "nope": 1}),
    ("POST", f"{API}/cluster/{MINE}/replication", {"guest": 101, "nope": 1}),
    ("PUT", f"{API}/cluster/{MINE}/replication/101-0", {"remove_job": "full"}),
]


@pytest.mark.parametrize("method,url,body", ROUTES)
def test_routes_refuse_operators_before_any_write(client, pve, monkeypatch, method, url, body):  # noqa: F811
    from app.api import cluster
    monkeypatch.setattr(cluster, "_pve", lambda host: pve)
    pve.reply("GET", "nodes/pve-a/lxc/150/config", {"hostname": "ct"})        # a privileged container
    r = client.request(method, url, headers=hdr("oper"), json=body)
    assert r.status_code == 403, r.text
    assert pve.writes() == []


def test_unprivileged_containers_may_nest(client, pve):  # noqa: F811
    pve.reply("GET", "nodes/pve-a/lxc/150/config", {"unprivileged": 1})
    assert client.put(f"{NODE}/lxc/150/config", headers=hdr("oper"), json={"features": "nesting=1"}).status_code == 200
    assert pve.writes() == [("PUT", "nodes/pve-a/lxc/150/config", {"features": "nesting=1"})]


def test_restore_uses_the_names_proxmox_expects(client, pve):  # noqa: F811
    archive = "local:backup/vzdump-lxc-150.tar.zst"
    assert client.post(f"{NODE}/lxc/150/restore", headers=hdr("oper"),
                       json={"archive": archive, "storage": "local-lvm"}).status_code == 200
    assert client.post(f"{NODE}/qemu/101/restore", headers=hdr("oper"),
                       json={"archive": "local:backup/x.vma.zst", "live": 1}).status_code == 200
    assert [w[2] for w in pve.writes()] == [
        {"vmid": 150, "storage": "local-lvm", "ostemplate": archive, "restore": 1},
        {"vmid": 101, "archive": "local:backup/x.vma.zst", "live-restore": 1}]


@pytest.mark.parametrize("suffix,body", [
    ("/network", {"bridge": "vmbr0,firewall=0"}), ("/network", {"bridge": ""}), ("/network", {"bridge": "vmbr0", "model": "virtio,x=1"}),
    ("/network", {"bridge": "vmbr0", "mac": "AA:BB:CC:00:11:22,x=1"}), ("/disk", {"storage": "local,import-from=/etc/shadow", "size": 1}),
    ("/disk", {"storage": "/dev/sda", "size": 1}), ("/disk", {"storage": "local", "size": 1, "bus": "args"}),
    ("/disk", {"storage": "local", "size": 1, "format": "raw,import-from=/etc/shadow"}), ("/disk", {"storage": "local", "size": 0}),
    ("/pci", {"pciid": "0000:01:00.0,romfile=/x"}), ("/serial", {"type": "socket,x"}), ("/usb", {"host": "1-1,x=1"}),
    ("/tpm", {"storage": "local", "version": "v2.0,x=1"}), ("/efidisk", {"storage": "local:x"}),
])
def test_built_option_strings_cannot_be_extended(client, pve, suffix, body):  # noqa: F811
    assert client.post(VM + suffix, headers=hdr("admin"), json=body).status_code == 422
    assert pve.writes() == []


@pytest.mark.parametrize("suffix", ["/disk/args/resize", "/network/args"])
def test_device_names_in_paths(client, pve, suffix):  # noqa: F811
    r = client.put(VM + suffix, headers=hdr("admin"), json={"size": "+1G", "bridge": "vmbr0"})
    assert r.status_code == 422 and pve.writes() == []


CREATE = {"name": "a", "hostname": "a", "proxmox_host_id": MINE, "node_id": 1, "os_type": "ubuntu", "cpu_cores": 1,
          "memory": 1024, "disk_size": 10, "username": "u", "password": "p"}


@pytest.mark.parametrize("field,value", [
    ("storage", "local,import-from=/etc/shadow"), ("storage", "/dev/sda"), ("iso_storage", "a b"), ("network_bridge", "vmbr0,x=1"),
    ("cpu_type", "host,hidden=1"), ("cpu_flags", "+aes,x=1"), ("boot_order", "order=scsi0,x"), ("machine_type", "pc,x=1"),
    ("vga_type", "std,x=1"), ("network_interfaces", [{"bridge": "vmbr0,x=1"}]), ("network_interfaces", [{"model": "e1000,x=1"}]),
])
def test_vm_wizard_fields(field, value):
    from pydantic import ValidationError

    from app.api.vms import VMCreate
    with pytest.raises(ValidationError):
        VMCreate(**{**CREATE, field: value})


def test_vm_wizard_accepts_what_the_form_sends():
    from app.api.vms import VMCreate
    vm = VMCreate(**CREATE, storage="", iso_storage=None, network_bridge="vmbr0", cpu_flags="", cpu_type="x86-64-v2-AES",
                  machine_type="q35", boot_order="cdn", network_interfaces=[{"bridge": "vnet1", "model": "e1000", "vlan": 5}])
    assert vm.network_interfaces[0].model_dump() == {"bridge": "vnet1", "model": "e1000", "vlan": 5}
    assert VMCreate(**CREATE, cpu_flags="+aes;-pcid", boot_order="scsi0;ide2;net0").boot_order == "scsi0;ide2;net0"

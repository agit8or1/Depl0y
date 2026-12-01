"""VM and LXC snapshots (guests.snapshots): create, list, rollback, delete and the
snapshot config view, over HTTP against a recorded Proxmox API."""
import pytest

from tests.test_vm_config_edit import (  # noqa: F401  (fixtures)
    API, DENIED, MINE, OTHER, UPID, PveError, client, db, hdr, pve,
)

VM = f"{API}/pve-vm/{MINE}/pve-a/101"
CT = f"{API}/pve-node/{MINE}/nodes/pve-a/lxc/150"
SNAPS = [{"name": "before-upgrade", "snaptime": 1700000000, "vmstate": 0}, {"name": "current"}]


# ── VM ──────────────────────────────────────────────────────────────────────

def test_list_vm_snapshots_is_cached(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/snapshot", SNAPS)
    for _ in range(2):
        assert client.get(f"{VM}/snapshots", headers=hdr("viewer")).json() == SNAPS
    assert pve._calls == [("GET", "nodes/pve-a/qemu/101/snapshot", {})]


def test_create_vm_snapshot_sends_params_registers_task_and_drops_cache(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/snapshot", SNAPS)
    client.get(f"{VM}/snapshots", headers=hdr())
    r = client.post(f"{VM}/snapshots", headers=hdr(),
                    json={"snapname": "pre-patch", "description": "before patching", "vmstate": True})
    assert r.json() == {"upid": UPID}
    assert pve.writes() == [("POST", "nodes/pve-a/qemu/101/snapshot",
                             {"snapname": "pre-patch", "description": "before patching", "vmstate": 1})]
    assert pve.tasks == [(UPID, MINE, "pve-a", "Snapshot VM 101: pre-patch",
                          {"user_id": 2, "vmid": 101, "task_type": "qmsnapshot"})]
    client.get(f"{VM}/snapshots", headers=hdr())
    assert sum(1 for c in pve._calls if c[0] == "GET") == 2  # cache cleared by the write


def test_create_vm_snapshot_defaults(client, pve):
    client.post(f"{VM}/snapshots", headers=hdr(), json={"snapname": "s1"})
    assert pve.writes() == [("POST", "nodes/pve-a/qemu/101/snapshot",
                             {"snapname": "s1", "description": "", "vmstate": 0})]


def test_create_vm_snapshot_requires_name(client, pve):
    r = client.post(f"{VM}/snapshots", headers=hdr(), json={"description": "x"})
    assert r.status_code == 422 and pve._calls == []


def test_create_vm_snapshot_proxmox_error(client, pve):
    pve.reply("POST", "nodes/pve-a/qemu/101/snapshot", PveError("snapshot name 'current' is reserved"))
    r = client.post(f"{VM}/snapshots", headers=hdr(), json={"snapname": "current"})
    assert r.status_code == 500 and "reserved" in r.json()["detail"] and pve.tasks == []


def test_rollback_vm_snapshot(client, pve):
    r = client.post(f"{VM}/snapshots/before-upgrade/rollback", headers=hdr())
    assert r.json() == {"upid": UPID}
    assert pve.writes() == [("POST", "nodes/pve-a/qemu/101/snapshot/before-upgrade/rollback", {})]
    assert pve.tasks[0][3] == "Rollback VM 101 to before-upgrade" and pve.tasks[0][4]["task_type"] == "qmrollback"


def test_delete_vm_snapshot(client, pve):
    r = client.delete(f"{VM}/snapshots/before-upgrade", headers=hdr())
    assert r.json() == {"upid": UPID}
    assert pve.writes() == [("DELETE", "nodes/pve-a/qemu/101/snapshot/before-upgrade", {})]
    assert pve.tasks[0][3] == "Delete snapshot before-upgrade VM 101"


def test_rollback_and_delete_errors(client, pve):
    pve.reply("POST", "nodes/pve-a/qemu/101/snapshot/gone/rollback", PveError("snapshot 'gone' does not exist"))
    pve.reply("DELETE", "nodes/pve-a/qemu/101/snapshot/gone", PveError("snapshot 'gone' does not exist"))
    for r in (client.post(f"{VM}/snapshots/gone/rollback", headers=hdr()),
              client.delete(f"{VM}/snapshots/gone", headers=hdr())):
        assert r.status_code == 500 and "does not exist" in r.json()["detail"]
    assert pve.tasks == []


def test_snapshot_config_view(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/101/snapshot/s1/config", {"memory": 1024, "snaptime": 1})
    assert client.get(f"{VM}/snapshot/s1/config", headers=hdr("viewer")).json() == {"memory": 1024, "snaptime": 1}


# ── LXC ─────────────────────────────────────────────────────────────────────

def test_list_ct_snapshots(client, pve):
    pve.reply("GET", "nodes/pve-a/lxc/150/snapshot", SNAPS)
    assert client.get(f"{CT}/snapshots", headers=hdr("viewer")).json() == SNAPS


def test_list_ct_snapshots_error(client, pve):
    pve.reply("GET", "nodes/pve-a/lxc/150/snapshot", PveError("CT 150 does not exist"))
    r = client.get(f"{CT}/snapshots", headers=hdr("viewer"))
    assert r.status_code == 500 and "does not exist" in r.json()["detail"]


def test_create_ct_snapshot_passes_body_through(client, pve):
    r = client.post(f"{CT}/snapshots", headers=hdr(), json={"snapname": "pre", "description": "d"})
    assert r.status_code == 200 and r.json() == {"upid": UPID}
    assert pve.writes() == [("POST", "nodes/pve-a/lxc/150/snapshot", {"snapname": "pre", "description": "d"})]
    assert pve.tasks == [(UPID, MINE, "pve-a", "Snapshot LXC 150: pre",
                          {"user_id": 2, "vmid": 150, "task_type": "vzsnapshot"})]


def test_rollback_and_delete_ct_snapshot(client, pve):
    assert client.post(f"{CT}/snapshots/pre/rollback", headers=hdr()).json() == {"upid": UPID}
    assert client.delete(f"{CT}/snapshots/pre", headers=hdr()).json() == {"upid": UPID}
    assert pve.writes() == [("POST", "nodes/pve-a/lxc/150/snapshot/pre/rollback", {}),
                            ("DELETE", "nodes/pve-a/lxc/150/snapshot/pre", {})]
    assert pve.tasks[0][3] == "Rollback LXC 150 to pre" and pve.tasks[0][4]["task_type"] == "vzrollback"


def test_ct_snapshot_proxmox_error(client, pve):
    pve.reply("POST", "nodes/pve-a/lxc/150/snapshot", PveError("snapshot feature is not available"))
    r = client.post(f"{CT}/snapshots", headers=hdr(), json={"snapname": "x"})
    assert r.status_code == 500 and "not available" in r.json()["detail"]


# ── roles and host scoping ──────────────────────────────────────────────────

WRITES = [
    ("POST", f"{VM}/snapshots", {"snapname": "s"}),
    ("POST", f"{VM}/snapshots/s/rollback", None),
    ("DELETE", f"{VM}/snapshots/s", None),
    ("POST", f"{CT}/snapshots", {"snapname": "s"}),
    ("POST", f"{CT}/snapshots/s/rollback", None),
    ("DELETE", f"{CT}/snapshots/s", None),
]


@pytest.mark.parametrize("method,url,body", WRITES)
def test_viewer_cannot_change_snapshots(client, pve, method, url, body):
    r = client.request(method, url, headers=hdr("viewer"), json=body)
    assert r.status_code == 403 and r.json()["detail"] == "Operator privileges required"
    assert pve._calls == []


@pytest.mark.parametrize("method,url,body", WRITES + [("GET", f"{VM}/snapshots", None),
                                                      ("GET", f"{CT}/snapshots", None)])
def test_operator_refused_on_ungranted_host(client, pve, method, url, body):
    url = url.replace(f"/{MINE}/", f"/{OTHER}/")
    r = client.request(method, url, headers=hdr("oper"), json=body)
    assert r.status_code == 403 and r.json()["detail"] == DENIED and pve._calls == []


def test_unauthenticated_is_refused(client, pve):
    assert client.get(f"{VM}/snapshots").status_code == 401
    assert client.post(f"{CT}/snapshots", json={"snapname": "s"}).status_code == 401
    assert pve._calls == []

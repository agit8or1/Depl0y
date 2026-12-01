"""Clone and template (guests.clone-template): VM clone and convert-to-template in
vm_config.py and LXC clone in node.py, over HTTP against a recorded Proxmox API."""
import pytest

from tests.test_vm_config_edit import (  # noqa: F401  (fixtures)
    API, DENIED, MINE, OTHER, UPID, PveError, client, db, hdr, pve,
)

VM = f"{API}/pve-vm/{MINE}/pve-a/9000"
CT = f"{API}/pve-node/{MINE}/nodes/pve-a/lxc/150"


def test_full_clone_to_other_node_and_storage(client, pve):
    r = client.post(f"{VM}/clone", headers=hdr(), json={
        "newid": 123, "name": "web-01", "storage": "ceph", "target": "pve-b"})
    assert r.json() == {"upid": UPID}
    assert pve.writes() == [("POST", "nodes/pve-a/qemu/9000/clone",
                             {"newid": 123, "name": "web-01", "full": 1, "storage": "ceph", "target": "pve-b"})]
    assert pve.tasks == [(UPID, MINE, "pve-a", "Clone VM 9000 → 123",
                          {"user_id": 2, "vmid": 9000, "task_type": "qmclone"})]
    assert pve.webhooks == [("vm.create", "pve-a", 123, {"name": "web-01", "cloned_from": 9000})]


def test_linked_clone_omits_storage_and_target(client, pve):
    client.post(f"{VM}/clone", headers=hdr(), json={"newid": 124, "name": "web-02", "full": False})
    assert pve.writes() == [("POST", "nodes/pve-a/qemu/9000/clone", {"newid": 124, "name": "web-02", "full": 0})]


@pytest.mark.parametrize("body", [{"name": "x"}, {"newid": 5}, {"newid": "abc", "name": "x"}])
def test_clone_validation(client, pve, body):
    assert client.post(f"{VM}/clone", headers=hdr(), json=body).status_code == 422
    assert pve._calls == []


def test_clone_proxmox_error_sends_no_webhook(client, pve):
    pve.reply("POST", "nodes/pve-a/qemu/9000/clone", PveError("VM 123 already exists"))
    r = client.post(f"{VM}/clone", headers=hdr(), json={"newid": 123, "name": "dup"})
    assert r.status_code == 500 and "already exists" in r.json()["detail"]
    assert pve.tasks == [] and pve.webhooks == []


def test_clone_clears_cached_vm_data(client, pve):
    pve.reply("GET", "nodes/pve-a/qemu/9000/config", {"template": 1})
    client.get(f"{VM}/config", headers=hdr())
    client.post(f"{VM}/clone", headers=hdr(), json={"newid": 125, "name": "c"})
    client.get(f"{VM}/config", headers=hdr())
    assert sum(1 for c in pve._calls if c[0] == "GET") == 2


def test_convert_to_template(client, pve):
    r = client.post(f"{VM}/template", headers=hdr())
    assert r.json() == {"success": True}
    assert pve.writes() == [("POST", "nodes/pve-a/qemu/9000/template", {})]


def test_convert_to_template_error(client, pve):
    pve.reply("POST", "nodes/pve-a/qemu/9000/template", PveError("you can't convert a running VM to a template"))
    r = client.post(f"{VM}/template", headers=hdr())
    assert r.status_code == 500 and "running VM" in r.json()["detail"]


def test_lxc_clone_passes_body_and_registers_task(client, pve):
    body = {"newid": 151, "hostname": "ct-copy", "full": 1, "storage": "local-lvm", "target": "pve-b"}
    r = client.post(f"{CT}/clone", headers=hdr(), json=body)
    assert r.status_code == 200 and r.json() == {"upid": UPID}
    assert pve.writes() == [("POST", "nodes/pve-a/lxc/150/clone", body)]
    assert pve.tasks == [(UPID, MINE, "pve-a", "Clone LXC 150 → 151",
                          {"user_id": 2, "vmid": 150, "task_type": "vzclone"})]


def test_lxc_clone_error(client, pve):
    pve.reply("POST", "nodes/pve-a/lxc/150/clone", PveError("CT 151 already exists"))
    r = client.post(f"{CT}/clone", headers=hdr(), json={"newid": 151})
    assert r.status_code == 500 and "already exists" in r.json()["detail"] and pve.tasks == []


WRITES = [
    (f"{VM}/clone", {"newid": 1, "name": "x"}),
    (f"{VM}/template", None),
    (f"{CT}/clone", {"newid": 151}),
]


@pytest.mark.parametrize("url,body", WRITES)
def test_viewer_refused(client, pve, url, body):
    r = client.post(url, headers=hdr("viewer"), json=body)
    assert r.status_code == 403 and r.json()["detail"] == "Operator privileges required" and pve._calls == []


@pytest.mark.parametrize("url,body", WRITES)
def test_operator_refused_on_ungranted_host(client, pve, url, body):
    r = client.post(url.replace(f"/{MINE}/", f"/{OTHER}/"), headers=hdr("oper"), json=body)
    assert r.status_code == 403 and r.json()["detail"] == DENIED and pve._calls == []


def test_admin_clones_on_any_host(client, pve):
    r = client.post(f"{API}/pve-vm/{OTHER}/pve-b/9000/clone", headers=hdr("admin"), json={"newid": 9, "name": "a"})
    assert r.status_code == 200 and pve.hosts == [OTHER]

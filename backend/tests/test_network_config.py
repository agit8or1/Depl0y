"""Node network configuration: interface CRUD plus apply/revert of pending
changes, against a simulated Proxmox API."""
import re

import pytest

from tests.pve_route_harness import ADMIN, DENIED, MINE, OPER, OTHER, VIEWER, PVEError, env  # noqa: F401

NET = f"/api/v1/pve-node/{MINE}/nodes/pve1/network"


def test_list_reads_all_interfaces_and_caches(env):
    ifaces = [{"iface": "vmbr0", "type": "bridge"}, {"iface": "eno1", "type": "eth"}]
    env.pve.reply("GET", "nodes/pve1/network", ifaces)
    assert env.client.get(NET, headers=VIEWER).json() == ifaces
    assert env.client.get(NET, headers=VIEWER).json() == ifaces
    assert env.pve.calls == [("GET", "nodes/pve1/network", {})]


def test_create_bridge_sends_body_verbatim(env):
    body = {"iface": "vmbr1", "type": "bridge", "bridge_ports": "eno2", "autostart": 1,
            "cidr": "10.10.0.2/24", "bridge_vlan_aware": 1}
    r = env.client.post(NET, headers=ADMIN, json=body)
    assert r.status_code == 200 and r.json() == {"success": True}
    assert env.pve.writes == [("POST", "nodes/pve1/network", body)]


def test_update_and_delete_target_the_interface(env):
    env.client.put(f"{NET}/vmbr1", headers=ADMIN, json={"type": "bridge", "comments": "lab"})
    env.client.delete(f"{NET}/vmbr1", headers=ADMIN)
    assert env.pve.writes == [("PUT", "nodes/pve1/network/vmbr1", {"type": "bridge", "comments": "lab"}),
                              ("DELETE", "nodes/pve1/network/vmbr1", {})]


def test_apply_is_put_and_revert_is_delete_on_the_collection(env):
    assert env.client.put(NET, headers=ADMIN).json() == {"success": True}
    assert env.client.delete(NET, headers=ADMIN).json() == {"success": True}
    assert env.pve.writes == [("PUT", "nodes/pve1/network", {}), ("DELETE", "nodes/pve1/network", {})]


def test_every_write_invalidates_the_cached_list(env):
    env.pve.reply("GET", "nodes/pve1/network", [])
    for method, url, kw in (("post", NET, {"json": {"iface": "vmbr9", "type": "bridge"}}),
                            ("put", f"{NET}/vmbr9", {"json": {"type": "bridge"}}),
                            ("delete", f"{NET}/vmbr9", {}),
                            ("put", NET, {}),
                            ("delete", NET, {})):
        env.client.get(NET, headers=VIEWER)
        getattr(env.client, method)(url, headers=ADMIN, **kw)
    env.client.get(NET, headers=VIEWER)
    assert len([c for c in env.pve.calls if c[0] == "GET"]) == 6


@pytest.mark.parametrize("method,url,kw", [
    ("post", NET, {"json": {"iface": "vmbr1", "type": "bridge"}}),
    ("put", f"{NET}/vmbr1", {"json": {"type": "bridge"}}),
    ("delete", f"{NET}/vmbr1", {}),
    ("put", NET, {}),
    ("delete", NET, {}),
])
def test_changes_are_admin_only(env, method, url, kw):
    for who in (OPER, VIEWER):
        r = getattr(env.client, method)(url, headers=who, **kw)
        assert r.status_code == 403 and r.json()["detail"] == "Admin privileges required"
    assert env.pve.calls == []


def test_create_needs_a_json_object(env):
    assert env.client.post(NET, headers=ADMIN, json=["vmbr1"]).status_code == 422
    assert env.client.put(f"{NET}/vmbr1", headers=ADMIN).status_code == 422
    assert env.pve.calls == []


def test_proxmox_errors_become_500_with_message(env):
    env.pve.reply("PUT", "nodes/pve1/network", PVEError("ifreload failed: bridge port missing"))
    r = env.client.put(NET, headers=ADMIN)
    assert r.status_code == 500 and "ifreload failed" in r.json()["detail"]
    env.pve.reply("POST", "nodes/pve1/network", PVEError("interface already exists"))
    r = env.client.post(NET, headers=ADMIN, json={"iface": "vmbr0", "type": "bridge"})
    assert r.status_code == 500 and "interface already exists" in r.json()["detail"] and re.search(r"\(ref [0-9a-f]{8}\)$", r.json()["detail"])


def test_host_scoping(env):
    r = env.client.get(f"/api/v1/pve-node/{OTHER}/nodes/pve1/network", headers=VIEWER)
    assert r.status_code == 403 and r.json()["detail"] == DENIED
    # admins reach every host; an unknown host is 404
    env.pve.reply("GET", "nodes/pve1/network", [])
    assert env.client.get(f"/api/v1/pve-node/{OTHER}/nodes/pve1/network", headers=ADMIN).status_code == 200
    assert env.client.put("/api/v1/pve-node/99/nodes/pve1/network", headers=ADMIN).status_code == 404
    assert env.hosts_used == [OTHER]

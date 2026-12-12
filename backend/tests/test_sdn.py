"""SDN: VNets, zones, subnets (create / update / delete) and apply, against a
simulated Proxmox API."""
import pytest

from tests.pve_route_harness import ADMIN, DENIED, MINE, OPER, OTHER, VIEWER, PVEError, env  # noqa: F401

SDN = f"/api/v1/sdn/{MINE}"


def test_list_vnets_and_zones(env):
    env.pve.reply("GET", "cluster/sdn/vnets", [{"vnet": "v1", "zone": "z1"}])
    env.pve.reply("GET", "cluster/sdn/zones", None)
    assert env.client.get(f"{SDN}/vnets", headers=VIEWER).json() == [{"vnet": "v1", "zone": "z1"}]
    assert env.client.get(f"{SDN}/zones", headers=VIEWER).json() == []


def test_vnet_crud_paths_and_params(env):
    r = env.client.post(f"{SDN}/vnets", headers=ADMIN, json={"vnet": "v1", "zone": "z1", "tag": 100})
    assert r.status_code == 201 and r.json() == {"status": "created", "vnet": "v1"}
    env.client.put(f"{SDN}/vnets/v1", headers=ADMIN, json={"alias": "lab"})
    assert env.client.delete(f"{SDN}/vnets/v1", headers=ADMIN).status_code == 204
    assert env.pve.writes == [
        ("POST", "cluster/sdn/vnets", {"vnet": "v1", "zone": "z1", "tag": 100}),
        ("PUT", "cluster/sdn/vnets/v1", {"alias": "lab"}),
        ("DELETE", "cluster/sdn/vnets/v1", {}),
    ]


def test_zone_options_are_sent_with_proxmox_hyphenated_names(env):
    body = {"zone": "evpn1", "type": "evpn", "vrf_vxlan": 10000, "controller": "ctl", "rt_import": "65000:1",
            "rt_export": "65000:2", "exitnodes": "pve1", "mtu": 1450}
    assert env.client.post(f"{SDN}/zones", headers=ADMIN, json=body).status_code == 201
    env.client.post(f"{SDN}/zones", headers=ADMIN, json={"zone": "vl", "type": "vlan", "bridge": "vmbr0",
                                                         "vlan_protocol": "802.1ad",
                                                         "bridge_disable_mac_learning": 1})
    env.client.put(f"{SDN}/zones/evpn1", headers=ADMIN, json={"vrf_vxlan": 10001, "nodes": "pve1,pve2"})
    env.client.delete(f"{SDN}/zones/evpn1", headers=ADMIN)
    assert env.pve.writes == [
        ("POST", "cluster/sdn/zones", {"zone": "evpn1", "type": "evpn", "mtu": 1450, "vrf-vxlan": 10000,
                                       "controller": "ctl", "rt-import": "65000:1", "rt-export": "65000:2",
                                       "exitnodes": "pve1"}),
        ("POST", "cluster/sdn/zones", {"zone": "vl", "type": "vlan", "bridge": "vmbr0",
                                       "bridge-disable-mac-learning": 1, "vlan-protocol": "802.1ad"}),
        ("PUT", "cluster/sdn/zones/evpn1", {"nodes": "pve1,pve2", "vrf-vxlan": 10001}),
        ("DELETE", "cluster/sdn/zones/evpn1", {}),
    ]


def test_zone_requires_type(env):
    assert env.client.post(f"{SDN}/zones", headers=ADMIN, json={"zone": "z"}).status_code == 422
    assert env.pve.calls == []


def test_create_subnet_translates_options(env):
    body = {"subnet": "10.0.0.0/24", "vnet": "v1", "gateway": "10.0.0.1", "snat": True,
            "dhcp_range": "10.0.0.100-10.0.0.200", "dns_nameservers": "10.0.0.53"}
    r = env.client.post(f"{SDN}/subnets", headers=ADMIN, json=body)
    assert r.status_code == 201 and r.json() == {"status": "created", "subnet": "10.0.0.0/24", "vnet": "v1"}
    assert env.pve.writes == [("POST", "cluster/sdn/vnets/v1/subnets", {
        "subnet": "10.0.0.0/24", "type": "subnet", "gateway": "10.0.0.1", "snat": 1,
        "dhcp-range": "start-address=10.0.0.100,end-address=10.0.0.200", "dhcp-dns-server": "10.0.0.53"})]


def test_dhcp_range_already_in_proxmox_format_is_kept(env):
    rng = "start-address=10.0.0.5,end-address=10.0.0.9"
    env.client.post(f"{SDN}/subnets", headers=ADMIN, json={"subnet": "10.0.0.0/24", "vnet": "v1", "dhcp_range": rng})
    assert env.pve.writes[0][2]["dhcp-range"] == rng


def test_update_subnet(env):
    r = env.client.put(f"{SDN}/subnets/z1-10.0.0.0-24?vnet=v1", headers=ADMIN,
                       json={"gateway": "10.0.0.254", "snat": 0, "dhcp_range": "10.0.0.50-10.0.0.60",
                             "delete": "dhcp-dns-server"})
    assert r.status_code == 200 and r.json() == {"status": "updated", "subnet": "z1-10.0.0.0-24", "vnet": "v1"}
    assert env.pve.writes == [("PUT", "cluster/sdn/vnets/v1/subnets/z1-10.0.0.0-24", {
        "gateway": "10.0.0.254", "snat": 0, "dhcp-range": "start-address=10.0.0.50,end-address=10.0.0.60",
        "delete": "dhcp-dns-server"})]


def test_update_subnet_refuses_empty_missing_vnet_and_traversal(env):
    url = f"{SDN}/subnets/z1-10.0.0.0-24"
    r = env.client.put(f"{url}?vnet=v1", headers=ADMIN, json={})
    assert r.status_code == 422 and r.json()["detail"] == "Nothing to update"
    assert env.client.put(url, headers=ADMIN, json={"gateway": "10.0.0.1"}).status_code == 422
    r = env.client.put(f"{SDN}/subnets/%2E%2E/%2E%2E/%2E%2E/%2E%2E/access/users/x?vnet=v1", headers=ADMIN,
                       json={"gateway": "10.0.0.1"})
    assert r.status_code == 422 and r.json()["detail"] == "Invalid subnet ID"
    assert env.pve.calls == []


def test_update_subnet_proxmox_error_keeps_status(env):
    env.pve.reply("PUT", "cluster/sdn/vnets/v1/subnets/nope", PVEError("subnet 'nope' does not exist", 400))
    r = env.client.put(f"{SDN}/subnets/nope?vnet=v1", headers=ADMIN, json={"gateway": "10.0.0.1"})
    assert r.status_code == 400 and r.json()["detail"].startswith("SDN update subnet failed: 400 subnet 'nope' does not exist (ref ")


def test_delete_subnet(env):
    assert env.client.delete(f"{SDN}/subnets/z1-10.0.0.0-24?vnet=v1", headers=ADMIN).status_code == 204
    assert env.pve.writes == [("DELETE", "cluster/sdn/vnets/v1/subnets/z1-10.0.0.0-24", {})]
    r = env.client.delete(f"{SDN}/subnets/%2E%2E/%2E%2E/access?vnet=v1", headers=ADMIN)
    assert r.status_code == 422 and len(env.pve.writes) == 1
    assert env.client.delete(f"{SDN}/subnets/x", headers=ADMIN).status_code == 422  # vnet required


def test_list_subnets_one_vnet_or_all(env):
    env.pve.reply("GET", "cluster/sdn/vnets/v1/subnets", [{"subnet": "z-10.0.0.0-24"}])
    assert env.client.get(f"{SDN}/subnets?vnet=v1", headers=VIEWER).json() == [{"subnet": "z-10.0.0.0-24"}]
    env.pve.reset()
    env.pve.reply("GET", "cluster/sdn/vnets", [{"vnet": "v1"}, {"vnet": "v2"}, {"alias": "no id"}])
    env.pve.reply("GET", "cluster/sdn/vnets/v2/subnets", PVEError("broken"))
    # v1 subnets are tagged with their vnet; a failing vnet is skipped
    assert env.client.get(f"{SDN}/subnets", headers=VIEWER).json() == [{"subnet": "z-10.0.0.0-24", "vnet": "v1"}]
    assert [p for _, p, _ in env.pve.calls] == ["cluster/sdn/vnets", "cluster/sdn/vnets/v1/subnets",
                                                "cluster/sdn/vnets/v2/subnets"]


def test_apply_is_put_on_cluster_sdn(env):
    env.pve.reply("PUT", "cluster/sdn", "UPID:reload")
    r = env.client.post(f"{SDN}/apply", headers=ADMIN)
    assert r.json() == {"status": "applied", "result": "UPID:reload"}
    assert env.pve.writes == [("PUT", "cluster/sdn", {})]


def test_errors_carry_proxmox_status(env):
    env.pve.reply("POST", "cluster/sdn/vnets", PVEError("vnet v1 already exists", 400))
    r = env.client.post(f"{SDN}/vnets", headers=ADMIN, json={"vnet": "v1", "zone": "z1"})
    assert r.status_code == 400 and r.json()["detail"].startswith("SDN create vnet failed: 400 vnet v1 already exists (ref ")
    env.pve.reply("PUT", "cluster/sdn", PVEError("no quorum"))
    r = env.client.post(f"{SDN}/apply", headers=ADMIN)
    assert r.status_code == 500 and r.json()["detail"].startswith("SDN apply SDN failed: 500 no quorum (ref ")


@pytest.mark.parametrize("method,path,body", [
    ("post", "/vnets", {"vnet": "v1", "zone": "z1"}),
    ("put", "/vnets/v1", {"alias": "a"}),
    ("delete", "/vnets/v1", None),
    ("post", "/zones", {"zone": "z", "type": "simple"}),
    ("put", "/zones/z", {"mtu": 1400}),
    ("delete", "/zones/z", None),
    ("post", "/subnets", {"subnet": "10.0.0.0/24", "vnet": "v1"}),
    ("put", "/subnets/s?vnet=v1", {"gateway": "10.0.0.1"}),
    ("delete", "/subnets/s?vnet=v1", None),
    ("post", "/apply", None),
])
def test_changes_are_admin_only(env, method, path, body):
    kw = {"json": body} if body is not None else {}
    for who in (OPER, VIEWER):
        r = env.client.request(method.upper(), SDN + path, headers=who, **kw)
        assert r.status_code == 403
    assert env.pve.calls == []


def test_host_scoping_and_unknown_host(env):
    r = env.client.get(f"/api/v1/sdn/{OTHER}/vnets", headers=OPER)
    assert r.status_code == 403 and r.json()["detail"] == DENIED
    r = env.client.get("/api/v1/sdn/99/vnets", headers=ADMIN)
    assert r.status_code == 404 and env.pve.calls == []


def test_subnet_routes_registered():
    from app.main import app
    paths = app.openapi()["paths"]
    assert set(paths["/api/v1/sdn/{host_id}/subnets/{subnet}"]) == {"put", "delete"}

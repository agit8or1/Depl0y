"""Proxmox firewall: IP sets, aliases, security groups, cluster/node rules and
options (pve_firewall.py), datacenter rules (node.py) and per-VM / per-CT rules,
against a simulated Proxmox API."""
import pytest

from tests.pve_route_harness import ADMIN, DENIED, MINE, OPER, OTHER, VIEWER, PVEError, env  # noqa: F401

FW = f"/api/v1/pve-firewall/{MINE}"
NODE = f"/api/v1/pve-node/{MINE}"
VM = f"/api/v1/pve-vm/{MINE}/pve1/101"
CT = f"{NODE}/nodes/pve1/lxc/201"

RULE = {"type": "in", "action": "ACCEPT", "proto": "tcp", "dport": "22", "enable": 1}


# ── cluster objects (admin) ─────────────────────────────────────────────────

CLUSTER_WRITES = [
    ("POST", "/ipsets", {"name": "trusted", "comment": "office"}, ("POST", "cluster/firewall/ipset")),
    ("DELETE", "/ipsets/trusted", None, ("DELETE", "cluster/firewall/ipset/trusted")),
    ("POST", "/ipsets/trusted", {"cidr": "10.0.0.0/24"}, ("POST", "cluster/firewall/ipset/trusted")),
    ("DELETE", "/ipsets/trusted/10.0.0.5", None, ("DELETE", "cluster/firewall/ipset/trusted/10.0.0.5")),
    ("POST", "/aliases", {"name": "gw", "cidr": "10.0.0.1"}, ("POST", "cluster/firewall/aliases")),
    ("PUT", "/aliases/gw", {"cidr": "10.0.0.254"}, ("PUT", "cluster/firewall/aliases/gw")),
    ("DELETE", "/aliases/gw", None, ("DELETE", "cluster/firewall/aliases/gw")),
    ("PUT", "/cluster/firewall/rules/3", {"enable": 0}, ("PUT", "cluster/firewall/rules/3")),
    ("PUT", "/cluster/firewall/options", {"enable": 1, "policy_in": "DROP"}, ("PUT", "cluster/firewall/options")),
    ("POST", "/security-groups", {"group": "web"}, ("POST", "cluster/firewall/groups")),
    ("DELETE", "/security-groups/web", None, ("DELETE", "cluster/firewall/groups/web")),
    ("POST", "/security-groups/web", RULE, ("POST", "cluster/firewall/groups/web")),
    ("PUT", "/security-groups/web/2", {"moveto": 0}, ("PUT", "cluster/firewall/groups/web/2")),
    ("DELETE", "/security-groups/web/2", None, ("DELETE", "cluster/firewall/groups/web/2")),
    ("POST", "/nodes/pve1/firewall/rules", RULE, ("POST", "nodes/pve1/firewall/rules")),
    ("PUT", "/nodes/pve1/firewall/rules/0", {"enable": 0}, ("PUT", "nodes/pve1/firewall/rules/0")),
    ("DELETE", "/nodes/pve1/firewall/rules/0", None, ("DELETE", "nodes/pve1/firewall/rules/0")),
    ("PUT", "/nodes/pve1/firewall/options", {"enable": 1}, ("PUT", "nodes/pve1/firewall/options")),
]


@pytest.mark.parametrize("method,path,body,call", CLUSTER_WRITES)
def test_cluster_writes_exact_calls_and_admin_only(env, method, path, body, call):
    kw = {"json": body} if body is not None else {}
    for who in (OPER, VIEWER):
        r = env.client.request(method, FW + path, headers=who, **kw)
        assert r.status_code == 403 and r.json()["detail"] == "Admin privileges required"
    assert env.pve.calls == []
    r = env.client.request(method, FW + path, headers=ADMIN, **kw)
    assert r.status_code == 200 and r.json() == {"success": True}
    assert env.pve.writes == [(call[0], call[1], body or {})]


CLUSTER_READS = [
    ("/ipsets", "cluster/firewall/ipset"),
    ("/ipsets/trusted", "cluster/firewall/ipset/trusted"),
    ("/aliases", "cluster/firewall/aliases"),
    ("/cluster/firewall/options", "cluster/firewall/options"),
    ("/security-groups", "cluster/firewall/groups"),
    ("/security-groups/web", "cluster/firewall/groups/web"),
    ("/nodes/pve1/firewall/rules", "nodes/pve1/firewall/rules"),
    ("/nodes/pve1/firewall/options", "nodes/pve1/firewall/options"),
]


@pytest.mark.parametrize("path,pve_path", CLUSTER_READS)
def test_reads_open_to_viewers_and_proxied(env, path, pve_path):
    env.pve.reply("GET", pve_path, [{"x": 1}])
    r = env.client.get(FW + path, headers=VIEWER)
    assert r.status_code == 200 and r.json() == [{"x": 1}]
    assert env.pve.calls == [("GET", pve_path, {})]


def test_remove_ipset_cidr_with_mask(env):
    # The UI sends encodeURIComponent("10.0.0.0/24"); it used to 404 before reaching Proxmox.
    r = env.client.delete(f"{FW}/ipsets/trusted/10.0.0.0%2F24", headers=ADMIN)
    assert r.status_code == 200 and r.json() == {"success": True}
    assert env.pve.writes == [("DELETE", "cluster/firewall/ipset/trusted/10.0.0.0%2F24", {})]


def test_cluster_errors_are_500_with_message(env):
    env.pve.reply("DELETE", "cluster/firewall/ipset/trusted", PVEError("IPSet 'trusted' is not empty"))
    r = env.client.delete(f"{FW}/ipsets/trusted", headers=ADMIN)
    assert r.status_code == 500 and r.json()["detail"] == "IPSet 'trusted' is not empty"


def test_positions_must_be_integers(env):
    assert env.client.delete(f"{FW}/security-groups/web/abc", headers=ADMIN).status_code == 422
    assert env.client.put(f"{FW}/nodes/pve1/firewall/rules/x", headers=ADMIN, json={}).status_code == 422
    assert env.pve.calls == []


# ── datacenter rules (node.py) ──────────────────────────────────────────────

def test_datacenter_rules(env):
    env.pve.reply("GET", "cluster/firewall/rules", [{"pos": 0}])
    assert env.client.get(f"{NODE}/cluster/firewall/rules", headers=VIEWER).json() == [{"pos": 0}]
    assert env.client.post(f"{NODE}/cluster/firewall/rules", headers=OPER, json=RULE).status_code == 403
    assert env.client.delete(f"{NODE}/cluster/firewall/rules/0", headers=OPER).status_code == 403
    env.client.post(f"{NODE}/cluster/firewall/rules", headers=ADMIN, json=RULE)
    env.client.delete(f"{NODE}/cluster/firewall/rules/0", headers=ADMIN)
    assert env.pve.writes == [("POST", "cluster/firewall/rules", RULE), ("DELETE", "cluster/firewall/rules/0", {})]


# ── per-VM rules (vm_config.py, operator) ────────────────────────────────────

def test_vm_rule_crud_drops_unset_fields(env):
    env.pve.reply("GET", "nodes/pve1/qemu/101/firewall/rules", [{"pos": 0}])
    assert env.client.get(f"{VM}/firewall/rules", headers=VIEWER).json() == [{"pos": 0}]
    assert env.client.post(f"{VM}/firewall/rules", headers=OPER,
                           json={"type": "in", "action": "DROP", "source": "+trusted"}).json() == {"success": True}
    env.client.put(f"{VM}/firewall/rules/0", headers=OPER, json={"type": "out", "action": "ACCEPT", "enable": 0})
    env.client.delete(f"{VM}/firewall/rules/0", headers=OPER)
    assert env.pve.writes == [
        ("POST", "nodes/pve1/qemu/101/firewall/rules", {"type": "in", "action": "DROP", "source": "+trusted",
                                                        "enable": 1}),
        ("PUT", "nodes/pve1/qemu/101/firewall/rules/0", {"type": "out", "action": "ACCEPT", "enable": 0}),
        ("DELETE", "nodes/pve1/qemu/101/firewall/rules/0", {}),
    ]


def test_vm_rule_requires_type_and_action(env):
    for body in ({"action": "ACCEPT"}, {"type": "in"}):
        assert env.client.post(f"{VM}/firewall/rules", headers=OPER, json=body).status_code == 422
    assert env.pve.calls == []


def test_vm_rules_cache_cleared_on_change(env):
    env.pve.reply("GET", "nodes/pve1/qemu/101/firewall/rules", [])
    env.client.get(f"{VM}/firewall/rules", headers=VIEWER)
    env.client.get(f"{VM}/firewall/rules", headers=VIEWER)
    assert len(env.pve.calls) == 1  # cached
    env.client.delete(f"{VM}/firewall/rules/0", headers=OPER)
    env.client.get(f"{VM}/firewall/rules", headers=VIEWER)
    assert [c[0] for c in env.pve.calls] == ["GET", "DELETE", "GET"]


def test_vm_options(env):
    env.pve.reply("GET", "nodes/pve1/qemu/101/firewall/options", {"enable": 0})
    assert env.client.get(f"{VM}/firewall/options", headers=VIEWER).json() == {"enable": 0}
    env.client.put(f"{VM}/firewall/options", headers=OPER, json={"enable": 1, "policy_in": "DROP"})
    assert env.pve.writes == [("PUT", "nodes/pve1/qemu/101/firewall/options", {"enable": 1, "policy_in": "DROP"})]


@pytest.mark.parametrize("method,path,body", [
    ("POST", "/firewall/rules", RULE),
    ("PUT", "/firewall/rules/0", RULE),
    ("DELETE", "/firewall/rules/0", None),
    ("PUT", "/firewall/options", {"enable": 1}),
])
def test_vm_and_ct_changes_need_operator(env, method, path, body):
    kw = {"json": body} if body is not None else {}
    for base in (VM, CT):
        r = env.client.request(method, base + path, headers=VIEWER, **kw)
        assert r.status_code == 403 and r.json()["detail"] == "Operator privileges required"
    assert env.pve.calls == []


# ── per-CT rules (node.py, operator) ─────────────────────────────────────────

def test_ct_rule_crud_and_options(env):
    env.pve.reply("GET", "nodes/pve1/lxc/201/firewall/rules", [{"pos": 0}])
    env.pve.reply("GET", "nodes/pve1/lxc/201/firewall/options", {"enable": 1})
    assert env.client.get(f"{CT}/firewall/rules", headers=VIEWER).json() == [{"pos": 0}]
    assert env.client.get(f"{CT}/firewall/options", headers=VIEWER).json() == {"enable": 1}
    env.client.post(f"{CT}/firewall/rules", headers=OPER, json=RULE)
    env.client.put(f"{CT}/firewall/rules/1", headers=OPER, json={"enable": 0})
    env.client.delete(f"{CT}/firewall/rules/1", headers=OPER)
    env.client.put(f"{CT}/firewall/options", headers=OPER, json={"enable": 0})
    assert env.pve.writes == [
        ("POST", "nodes/pve1/lxc/201/firewall/rules", RULE),
        ("PUT", "nodes/pve1/lxc/201/firewall/rules/1", {"enable": 0}),
        ("DELETE", "nodes/pve1/lxc/201/firewall/rules/1", {}),
        ("PUT", "nodes/pve1/lxc/201/firewall/options", {"enable": 0}),
    ]


def test_guest_rule_errors_are_500(env):
    env.pve.reply("POST", "nodes/pve1/lxc/201/firewall/rules", PVEError("invalid port '99999'"))
    r = env.client.post(f"{CT}/firewall/rules", headers=OPER, json={**RULE, "dport": "99999"})
    assert r.status_code == 500 and r.json()["detail"] == "invalid port '99999'"
    env.pve.reply("POST", "nodes/pve1/qemu/101/firewall/rules", PVEError("no such VM"))
    r = env.client.post(f"{VM}/firewall/rules", headers=OPER, json=RULE)
    assert r.status_code == 500 and r.json()["detail"] == "no such VM"


@pytest.mark.parametrize("url", [
    f"/api/v1/pve-firewall/{OTHER}/ipsets",
    f"/api/v1/pve-node/{OTHER}/cluster/firewall/rules",
    f"/api/v1/pve-vm/{OTHER}/pve1/101/firewall/rules",
    f"/api/v1/pve-node/{OTHER}/nodes/pve1/lxc/201/firewall/rules",
])
def test_other_host_is_refused(env, url):
    r = env.client.get(url, headers=OPER)
    assert r.status_code == 403 and r.json()["detail"] == DENIED
    r = env.client.post(url, headers=OPER, json=RULE)
    assert r.status_code == 403
    assert env.pve.calls == []

"""Topology map (app.api.topology /graph) against simulated Proxmox/PBS services, and the
draw.io export in frontend/src/views/Topology.vue run under node against a real graph."""
import json
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import idrac as idrac_api
from app.api import topology
from app.core.database import SessionLocal, engine
from app.core.security import create_access_token
from app.models.database import (
    Base, PBSServer, ProxmoxHost, ProxmoxNode, StandaloneBMC, User, UserHostPermission, UserRole,
)

API = "/api/v1/topology/graph"
GiB = 1024 ** 3

# Proxmox inventory per host id: node -> {vms, cts, cfg, ifaces, storage}
INVENTORY = {
    1: {
        "pve1": {
            "vms": [{"vmid": 100, "name": "web", "status": "running", "cpus": 2, "maxmem": 4 * GiB, "maxdisk": 32 * GiB},
                    {"vmid": 101, "name": "old", "status": "stopped", "cpus": 1, "maxmem": GiB}],
            "cts": [{"vmid": 200, "name": "dns", "status": "running", "cpus": 1, "maxmem": GiB // 2}],
            "cfg": {100: {"net0": "virtio=BC:24:11:00:00:01,bridge=vmbr0,firewall=1", "net1": "virtio,bridge=vmbr1,tag=50",
                          "scsi0": "local-lvm:vm-100-disk-0,size=32G", "ide2": "local:iso/ubuntu.iso,media=cdrom",
                          "efidisk0": "local-lvm:vm-100-disk-1,size=4M", "ipconfig0": "ip=192.0.2.50/24,gw=192.0.2.1"},
                    101: {"net0": "virtio,bridge=vmbr0", "scsi0": "nfs-backup:101/vm-101-disk-0.qcow2"}},
            "ifaces": [
                {"iface": "vmbr0", "type": "bridge", "active": 1, "address": "192.0.2.21", "bridge_ports": "bond0"},
                {"iface": "vmbr1", "type": "bridge", "active": 1, "bridge_ports": "eno3.50", "bridge_vlan_aware": 1},
                {"iface": "bond0", "type": "bond", "bond_mode": "802.3ad", "bond_slaves": "eno1 eno2"},
                {"iface": "eno1", "type": "eth", "active": 1, "exists": 1},
                {"iface": "eno2", "type": "eth", "active": 1, "exists": 1},
                {"iface": "eno3.50", "type": "vlan", "vlan-id": 50},
            ],
            "storage": [{"storage": "local-lvm", "type": "lvmthin", "content": "images,rootdir", "total": 100},
                        {"storage": "nfs-backup", "type": "nfs", "shared": 1}],
        },
        # a node with no guests at all (it used to vanish from the graph)
        "pve2": {"vms": [], "cts": [], "cfg": {},
                 "ifaces": [{"iface": "vmbr0", "type": "bridge", "bridge_ports": "eno1"},
                            {"iface": "eno1", "type": "eth", "active": 1}],
                 "storage": [{"storage": "local-lvm", "type": "lvmthin"}]},
    },
    2: {"pve9": {"vms": [{"vmid": 900, "name": "secret", "status": "running"}], "cts": [], "cfg": {},
                 "ifaces": [], "storage": []}},
}
CALLS = []


class FakeProxmox:
    def __init__(self, host):
        self.inv = INVENTORY[host.id]
        self.host = host

    def get_nodes(self):
        CALLS.append(("nodes", self.host.id))
        if self.host.hostname == "down.invalid":
            raise ConnectionError("595 Errors during connection establishment")
        return [{"node": n, "status": "online"} for n in self.inv]

    def get_node_resources(self, node):
        return {"cpu_cores": 16, "memory_total": 64 * GiB, "uptime": 1000}

    def get_vms(self, node):
        return self.inv[node]["vms"]

    def get_vm_config(self, node, vmid):
        return self.inv[node]["cfg"].get(vmid, {})

    def get_lxc(self, node):
        return self.inv[node]["cts"]

    def get_network_interfaces(self, node):
        return self.inv[node]["ifaces"]

    def get_storage_list(self, node):
        return self.inv[node]["storage"]


class FakePBS:
    DATA = {
        "pbs1": {"datastores": [{"store": "main"}], "remotes": [{"name": "offsite", "host": "192.0.2.9:8007"}],
                 "sync": [{"id": "s-1", "remote": "offsite", "store": "main", "remote-store": "main",
                           "schedule": "daily", "last-run-state": "error: connection refused"}]},
        "pbs2": {"datastores": [], "remotes": [{"name": "gone", "host": "203.0.113.5"}],
                 "sync": [{"id": "s-2", "remote": "gone", "store": "x"}]},
    }

    def __init__(self, server):
        if server.name == "broken":
            raise ValueError("no credentials")
        self.d = self.DATA[server.name]

    def get_datastores(self):
        return self.d["datastores"]

    def get_sync_jobs(self):
        return self.d["sync"]

    def get_remotes(self):
        return self.d["remotes"]


@pytest.fixture(autouse=True)
def env(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    monkeypatch.setattr(topology, "ProxmoxService", FakeProxmox)
    monkeypatch.setattr(topology, "PBSService", FakePBS)
    monkeypatch.setattr(idrac_api, "bmc_status_cache", {
        "node:1": {"power_state": "On", "health": "OK", "model": "PowerEdge R740xd"}})
    topology._topology_cache.clear()
    CALLS.clear()
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    for uid, name, role in ((1, "admin", UserRole.ADMIN), (2, "oper", UserRole.OPERATOR), (3, "viewer", UserRole.VIEWER)):
        s.add(User(id=uid, username=name, email=f"{name}@example.com", hashed_password="x", role=role))
    s.add(ProxmoxHost(id=1, name="cluster", hostname="pve.invalid", username="root@pam", is_active=True))
    s.add(ProxmoxHost(id=2, name="lab", hostname="lab.invalid", username="root@pam", is_active=True))
    s.add(ProxmoxHost(id=3, name="retired", hostname="old.invalid", username="root@pam", is_active=False))
    s.flush()
    s.add_all([
        UserHostPermission(user_id=2, host_id=1, can_view=True),
        UserHostPermission(user_id=3, host_id=1, can_view=True),
        ProxmoxNode(id=1, host_id=1, node_name="pve1", idrac_hostname="192.0.2.121", idrac_type="idrac"),
        ProxmoxNode(id=2, host_id=2, node_name="pve9", idrac_hostname="192.0.2.129"),
        PBSServer(id=1, name="pbs1", hostname="192.0.2.8", username="root@pam", is_active=True,
                  idrac_hostname="192.0.2.149"),
        PBSServer(id=2, name="pbs2", hostname="192.0.2.9", username="root@pam", is_active=True),
        StandaloneBMC(id=1, name="firewall", idrac_hostname="192.0.2.111", idrac_username="root",
                      idrac_password="x", idrac_type="idrac", is_active=True),
    ])
    s.commit()
    s.close()
    yield
    topology._topology_cache.clear()


def get(user="admin", **params):
    from app.main import app
    token = create_access_token({"sub": user, "tv": 0})
    r = TestClient(app).get(API, params=params, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text
    return r.json()


def by_id(graph):
    return {n["id"]: n for n in graph["nodes"]}


def edge_set(graph):
    return {(e["from"], e["to"], e["kind"]) for e in graph["edges"]}


# ── helpers ─────────────────────────────────────────────────────────────────

def test_config_parsing_helpers():
    cfg = INVENTORY[1]["pve1"]["cfg"][100]
    assert topology._extract_bridges(cfg) == ["vmbr0", "vmbr1"]
    assert topology._extract_storage_refs(cfg) == ["local-lvm"]          # CD-ROM is not a disk
    assert topology._extract_storage_refs({"ide2": "none,media=cdrom", "unused0": "ceph:vm-1-disk-2"}) == ["ceph"]


# ── infrastructure view ─────────────────────────────────────────────────────

def test_infrastructure_graph_for_an_admin():
    g = get()
    n, e = by_id(g), edge_set(g)
    assert n["host:1"]["type"] == "pve_host" and n["node:1:pve1"]["data"]["cpu_cores"] == 16
    vm = n["vm:1:pve1:100"]
    assert vm["label"] == "web (100)" and vm["data"]["memory_mb"] == 4096 and vm["data"]["ip"] == "192.0.2.50"
    assert "vm:1:pve1:101" not in n                                  # stopped VMs are hidden by default
    assert n["ct:1:pve1:200"]["type"] == "lxc"
    assert {("host:1", "node:1:pve1", "contains"), ("node:1:pve1", "vm:1:pve1:100", "hosts"),
            ("node:1:pve1", "ct:1:pve1:200", "hosts"),
            ("vm:1:pve1:100", "bridge:1:pve1:vmbr0", "attached"), ("vm:1:pve1:100", "bridge:1:pve1:vmbr1", "attached"),
            ("vm:1:pve1:100", "storage:1:pve1:local-lvm", "disk-on"), ("node:1:pve1", "storage:1:pve1:nfs-backup", "uses"),
            ("node:1:pve1", "bridge:1:pve1:vmbr0", "has-bridge")} <= e
    # the empty node is still drawn with its bridge and storage
    assert {("host:1", "node:1:pve2", "contains"), ("node:1:pve2", "bridge:1:pve2:vmbr0", "has-bridge"),
            ("node:1:pve2", "storage:1:pve2:local-lvm", "uses")} <= e
    # no port-level detail in the infrastructure view
    assert not any(x["type"] in ("bond", "nic", "vlan") for x in g["nodes"])
    # BMCs: per node (with cached status), per PBS, standalone
    assert n["bmc:node:1"]["data"]["model"] == "PowerEdge R740xd" and n["bmc:node:1"]["data"]["power_state"] == "On"
    assert {("node:1:pve1", "bmc:node:1", "bmc"), ("node:2:pve9", "bmc:node:2", "bmc"),
            ("pbs:1", "bmc:pbs:1", "bmc")} <= e and "bmc:standalone:1" in n
    # PBS sync resolves the remote's host to the registered pbs2; unknown remotes are dropped
    sync = [x for x in g["edges"] if x["kind"] == "sync"]
    assert [(x["from"], x["to"], x["label"]) for x in sync] == [("pbs:1", "pbs:2", "s-1")]
    assert sync[0]["data"]["last_run_state"].startswith("error")
    assert n["pbs:1"]["data"]["sync_job_count"] == 1
    assert "host:3" not in n                                          # inactive host
    assert all(x["from"] in n and x["to"] in n for x in g["edges"])  # no dangling edges
    assert g["stats"] == {"node_count": len(g["nodes"]), "edge_count": len(g["edges"]), "host_count": 2}
    assert g["errors"] == []


def test_filters():
    g = get(include_stopped=True, include_lxc=False, include_storage=False, include_bmc=False,
            include_pbs=False)
    n = by_id(g)
    assert "vm:1:pve1:101" in n and "ct:1:pve1:200" not in n
    assert not any(x["type"] in ("storage", "bmc", "pbs") for x in g["nodes"])
    assert not any(x["kind"] == "disk-on" for x in g["edges"])


# ── network view ────────────────────────────────────────────────────────────

def test_network_view_explodes_ports_and_links_l2_peers():
    g = get(view_mode="network")
    n, e = by_id(g), edge_set(g)
    assert n["bond:1:pve1:bond0"]["data"]["bond_mode"] == "802.3ad"
    assert {("bridge:1:pve1:vmbr0", "bond:1:pve1:bond0", "bridge-port"),
            ("bond:1:pve1:bond0", "nic:1:pve1:eno1", "bond-slave"), ("bond:1:pve1:bond0", "nic:1:pve1:eno2", "bond-slave"),
            ("bridge:1:pve1:vmbr1", "nic:1:pve1:eno3.50", "bridge-port"),
            ("bridge:1:pve2:vmbr0", "nic:1:pve2:eno1", "bridge-port")} <= e
    assert n["nic:1:pve1:eno3.50"]["type"] == "vlan" and n["nic:1:pve1:eno3.50"]["data"]["vlan_id"] == 50
    peers = [x for x in g["edges"] if x["kind"] == "l2-peer"]
    assert {(x["from"], x["to"]) for x in peers} in ({("bridge:1:pve1:vmbr0", "bridge:1:pve2:vmbr0")},
                                                     {("bridge:1:pve2:vmbr0", "bridge:1:pve1:vmbr0")})
    assert not any(x["type"] in ("storage", "bmc") for x in g["nodes"])   # forced off in network view


def test_unknown_view_mode_falls_back_to_infrastructure():
    g = get(view_mode="weird")
    assert not any(x["type"] == "bond" for x in g["nodes"]) and any(x["type"] == "storage" for x in g["nodes"])


# ── scoping, caching, errors, roles ─────────────────────────────────────────

def test_users_only_see_their_hosts_and_the_cache_is_per_scope():
    admin = by_id(get())
    assert "vm:2:pve9:900" in admin and "bmc:node:2" in admin
    for user in ("oper", "viewer"):
        g = get(user)
        n = by_id(g)
        assert "host:2" not in n and "vm:2:pve9:900" not in n and "bmc:node:2" not in n
        assert "vm:1:pve1:100" in n and g["stats"]["host_count"] == 1


def test_graph_is_cached_for_a_minute_unless_refreshed():
    get()
    assert sorted(CALLS) == [("nodes", 1), ("nodes", 2)]
    get()
    assert len(CALLS) == 2
    get(refresh=True)
    assert len(CALLS) == 4


def test_a_failing_host_or_pbs_is_marked_not_fatal(monkeypatch):
    with SessionLocal() as s:
        s.get(ProxmoxHost, 2).hostname = "down.invalid"
        s.add(PBSServer(id=3, name="broken", hostname="192.0.2.99", username="root@pam", is_active=True))
        s.commit()
    n = by_id(get())
    assert "get_nodes failed" in n["host:2"]["data"]["error"] and "node:2:pve9" not in n
    assert "vm:1:pve1:100" in n
    assert n["pbs:3"]["data"]["error"].startswith("init failed: internal error (ref ")


def test_login_required():
    from app.main import app
    assert TestClient(app).get(API).status_code == 401


# ── draw.io export (frontend) ───────────────────────────────────────────────

VUE = Path(__file__).resolve().parents[2] / "frontend" / "src" / "views" / "Topology.vue"


def _js_function(src, header, end):
    start = src.index(header)
    return src[start:src.index(end, start) + len(end)]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is needed to run the frontend exporter")
def test_drawio_export_of_a_real_graph(tmp_path):
    g = get(include_stopped=True)
    # one hostile label to check escaping
    g["nodes"][0]["label"] = 'a<b & "c">'
    positions = {nd["id"]: {"x": 10 * i, "y": 20 * i} for i, nd in enumerate(g["nodes"])}
    src = VUE.read_text()
    style_fn = _js_function(src, "function styleForNode (type, status) {", "\n}\n")
    export_fn = _js_function(src, "    function exportDrawio () {", "\n    }\n")
    script = tmp_path / "run.mjs"
    script.write_text("\n".join([
        style_fn,
        f"const graph = {{ value: {json.dumps(g)} }}",
        f"const network = {{ getPositions: () => ({json.dumps(positions)}) }}",
        "class Blob { constructor (parts, opts) { this.parts = parts; this.type = opts.type } }",
        "let out = null",
        "function downloadBlob (blob, name) { out = { name, type: blob.type, xml: blob.parts.join('') } }",
        "function timestamp () { return 'T' }",
        export_fn,
        "exportDrawio()",
        "console.log(JSON.stringify(out))",
    ]))
    res = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    out = json.loads(res.stdout)
    assert out["name"] == "topology-T.drawio" and out["type"].startswith("application/xml")

    root = ET.fromstring(out["xml"])                     # well-formed XML
    assert root.tag == "mxfile" and root.find("diagram").get("name") == "Topology"
    cells = root.find("diagram/mxGraphModel/root").findall("mxCell")
    assert [c.get("id") for c in cells[:2]] == ["0", "1"]
    vertices = [c for c in cells if c.get("vertex") == "1"]
    edges = [c for c in cells if c.get("edge") == "1"]
    assert len(vertices) == len(g["nodes"]) and len(edges) == len(g["edges"])
    ids = {c.get("id") for c in vertices}
    assert len(ids) == len(vertices) and all(c.get("source") in ids and c.get("target") in ids for c in edges)
    assert vertices[0].get("value") == 'a<b & "c">'      # escaped in the file, intact once parsed

    by_label = {c.get("value"): c for c in vertices}
    web, old = by_label["web (100)"], by_label["old (101)"]
    assert "fillColor=#10b981" in web.get("style") and "fillColor=#ef4444" in old.get("style")
    assert by_label["pve1"].find("mxGeometry").get("width") == "120"
    i = next(k for k, nd in enumerate(g["nodes"]) if nd["label"] == "web (100)")
    geo = web.find("mxGeometry")
    assert (geo.get("x"), geo.get("y")) == (str(10 * i - 50), str(20 * i - 20))   # centred on the canvas position

    sync = [c for c in edges if "dashed=1" in c.get("style")]
    assert len(sync) == 1 and sync[0].get("value") == "s-1"
    assert "strokeColor=#EF4444" in sync[0].get("style")  # last run failed
    assert re.search(r"endArrow=none", edges[0].get("style"))

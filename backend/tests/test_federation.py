"""Multi-endpoint federation summary (/proxmox/federation/summary).

Each registered, active Proxmox host is queried in parallel through a fake
ProxmoxService. The tests check the calls made per host, the per-host and
total figures, that one failing host is reported offline without breaking
the rest, the 60 s cache, and that non-admins only see granted hosts.
"""
import threading
import types

import pytest
from fastapi.testclient import TestClient

from app.core.database import SessionLocal, engine
from app.core.security import create_access_token
from app.models.database import Base, ProxmoxHost, User, UserHostPermission, UserRole
from tests.test_ha_failover import FakePVE

URL = "/api/v1/proxmox/federation/summary"
GB = 1024 ** 3


def cluster(name, nodes, quorate=1):
    return ([{"type": "cluster", "name": name, "quorate": quorate, "nodes": len(nodes)}]
            + [{"type": "node", "name": n, "online": 1} for n in nodes])


H1_RESOURCES = [
    {"type": "node", "node": "a1", "cpu": 0.10, "maxmem": 64 * GB, "mem": 16 * GB},
    {"type": "node", "node": "a2", "cpu": 0.30, "maxmem": 64 * GB, "mem": 48 * GB},
    {"type": "qemu", "vmid": 100, "name": "web", "template": 0},
    {"type": "qemu", "vmid": 101, "name": "db", "template": 0},
    {"type": "qemu", "vmid": 9000, "name": "ubuntu-cloud", "template": 1},
    {"type": "lxc", "vmid": 200},
    {"type": "storage", "storage": "local", "maxdisk": 100 * GB, "disk": 25 * GB},
    {"type": "storage", "storage": "nfs", "maxdisk": 400 * GB, "disk": 100 * GB},
]
H2_RESOURCES = [
    {"type": "node", "node": "b1", "cpu": 0.5, "maxmem": 32 * GB, "mem": 8 * GB},
    {"type": "qemu", "vmid": 300, "template": 0},
    {"type": "storage", "maxdisk": 50 * GB, "disk": 10 * GB},
]


@pytest.fixture
def fed(monkeypatch):
    from app.api import proxmox as proxmox_api
    from app.core.cache import pve_cache
    from app.core.config import settings
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    pve_cache.delete("federation:summary")
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    for uid, name, role in ((1, "admin", UserRole.ADMIN), (2, "oper", UserRole.OPERATOR),
                            (3, "viewer", UserRole.VIEWER), (4, "nobody", UserRole.VIEWER)):
        s.add(User(id=uid, username=name, email=f"{name}@example.com", hashed_password="x", role=role))
    s.add(ProxmoxHost(id=1, name="east", hostname="east.invalid", port=8006, username="root@pam",
                      latitude=40.7, longitude=-74.0))
    s.add(ProxmoxHost(id=2, name="west", hostname="west.invalid", port=8443, username="root@pam"))
    s.add(ProxmoxHost(id=3, name="down", hostname="down.invalid", username="root@pam"))
    s.add(ProxmoxHost(id=4, name="retired", hostname="retired.invalid", username="root@pam", is_active=False))
    s.flush()
    s.add_all([UserHostPermission(user_id=2, host_id=2, can_manage=True),
               UserHostPermission(user_id=3, host_id=1, can_view=True),
               UserHostPermission(user_id=3, host_id=3, can_view=True)])
    s.commit()
    s.close()

    state = types.SimpleNamespace()
    state.fakes = {
        1: FakePVE(replies={("GET", "cluster/status"): cluster("east-cl", ["a1", "a2"]),
                            ("GET", "cluster/resources"): H1_RESOURCES}),
        2: FakePVE(replies={("GET", "cluster/status"): [{"type": "node", "name": "b1"}],
                            ("GET", "cluster/resources"): H2_RESOURCES}),
        3: FakePVE(replies={("GET", "cluster/status"): ConnectionError("No route to host")}),
    }
    state.constructed = []
    state.threads = set()
    lock = threading.Lock()

    class FakeService:
        def __init__(self, host):
            with lock:
                state.constructed.append(host.id)
                state.threads.add(threading.get_ident())
            self.proxmox = state.fakes[host.id]

    monkeypatch.setattr(proxmox_api, "ProxmoxService", FakeService)
    yield state
    pve_cache.delete("federation:summary")


@pytest.fixture
def client(fed):
    from app.main import app
    return TestClient(app)


def _h(username="admin"):
    return {"Authorization": "Bearer " + create_access_token({"sub": username, "tv": 0})}


def _by_id(body):
    return {h["host_id"]: h for h in body["hosts"]}


def test_queries_every_active_host_once(client, fed):
    r = client.get(URL, headers=_h())
    assert r.status_code == 200, r.text
    assert sorted(fed.constructed) == [1, 2, 3]  # inactive host 4 is never contacted
    for hid in (1, 2):
        assert fed.fakes[hid]._calls == [("GET", "cluster/status", {}), ("GET", "cluster/resources", {})]
    # the failing host stops after its first call
    assert fed.fakes[3]._calls == [("GET", "cluster/status", {})]
    assert [h["host_id"] for h in r.json()["hosts"]] == [1, 2, 3]


def test_hosts_are_queried_off_the_request_thread(client, fed):
    client.get(URL, headers=_h())
    assert threading.get_ident() not in fed.threads


def test_per_host_figures(client, fed):
    h = _by_id(client.get(URL, headers=_h()).json())
    east = h[1]
    assert east["status"] == "online" and east["cluster_name"] == "east-cl"
    assert east["quorate"] is True and east["cluster_health"] == "healthy"
    assert east["api_url"] == "https://east.invalid:8006"
    assert (east["latitude"], east["longitude"]) == (40.7, -74.0)
    assert east["node_count"] == 2
    assert east["vm_count"] == 2  # cloud template excluded
    assert east["lxc_count"] == 1
    assert east["cpu_usage_pct"] == 20.0
    assert east["memory_total_bytes"] == 128 * GB and east["memory_used_bytes"] == 64 * GB
    assert east["memory_usage_pct"] == 50.0
    assert (east["storage_total_gb"], east["storage_used_gb"]) == (500.0, 125.0)
    assert isinstance(east["latency_ms"], int)

    west = h[2]  # standalone node: no cluster record
    assert west["api_url"] == "https://west.invalid:8443"
    assert west["cluster_name"] is None and west["quorate"] is None
    assert west["cluster_health"] == "unknown" and west["node_count"] == 1


def test_failing_host_is_reported_offline_without_breaking_others(client, fed):
    body = client.get(URL, headers=_h()).json()
    down = _by_id(body)[3]
    assert down["status"] == "offline" and down["cluster_health"] == "unknown"
    assert down["vm_count"] == 0 and down["latency_ms"] is None
    assert body["online_hosts"] == 2 and body["offline_hosts"] == 1


def test_degraded_when_cluster_not_quorate(client, fed):
    fed.fakes[1]._replies[("GET", "cluster/status")] = cluster("east-cl", ["a1", "a2"], quorate=0)
    east = _by_id(client.get(URL, headers=_h()).json())[1]
    assert east["quorate"] is False and east["cluster_health"] == "degraded"


def test_totals(client, fed):
    body = client.get(URL, headers=_h()).json()
    assert body["total_vms"] == 3 and body["total_lxc"] == 1 and body["total_nodes"] == 3
    assert body["total_storage_total_gb"] == 550.0 and body["total_storage_used_gb"] == 135.0
    assert body["fetched_at"].endswith("Z")


def test_result_is_cached(client, fed):
    first = client.get(URL, headers=_h()).json()
    second = client.get(URL, headers=_h()).json()
    assert sorted(fed.constructed) == [1, 2, 3]  # no second round of Proxmox calls
    assert first == second


@pytest.mark.parametrize("user,visible", [("oper", [2]), ("viewer", [1, 3]), ("nobody", [])])
def test_non_admins_only_see_granted_hosts(client, fed, user, visible):
    body = client.get(URL, headers=_h(user)).json()
    assert [h["host_id"] for h in body["hosts"]] == visible
    hosts = body["hosts"]
    assert body["total_vms"] == sum(h["vm_count"] for h in hosts)
    assert body["total_nodes"] == sum(h["node_count"] for h in hosts)
    assert body["online_hosts"] + body["offline_hosts"] == len(visible)


def test_cached_summary_is_still_scoped(client, fed):
    client.get(URL, headers=_h())  # admin fills the cache with every host
    body = client.get(URL, headers=_h("oper")).json()
    assert [h["host_id"] for h in body["hosts"]] == [2]
    assert body["total_vms"] == 1 and body["total_storage_total_gb"] == 50.0


def test_no_hosts_registered(client, fed):
    s = SessionLocal()
    s.query(UserHostPermission).delete()
    s.query(ProxmoxHost).delete()
    s.commit()
    s.close()
    body = client.get(URL, headers=_h()).json()
    assert body["hosts"] == [] and body["total_vms"] == 0 and body["online_hosts"] == 0
    assert fed.constructed == []


def test_requires_authentication(client, fed):
    assert client.get(URL).status_code == 401
    assert fed.constructed == []

"""Ceph lifecycle management against a simulated Proxmox VE API.

`FakePVE` answers the proxmoxer calls the Ceph routes make and records every
call, so the tests check the exact request shapes sent to Proxmox, that unsafe
requests never reach it, the admin-only restriction, audit entries and task
registration. No Ceph cluster or Proxmox host is involved.
"""
import pytest
from fastapi.testclient import TestClient

from app.core.database import SessionLocal, engine
from app.core.security import create_access_token
from app.models.database import AuditLog, Base, ProxmoxHost, User, UserHostPermission, UserRole
from app.services import ceph as ceph_svc

API = "/api/v1/pve-node"
HOST = 1
NODE = "pve1"
BASE = f"{API}/{HOST}/nodes/{NODE}/ceph"


class PVEError(Exception):
    def __init__(self, msg, status_code=500):
        super().__init__(msg)
        self.status_code = status_code


class _Path:
    def __init__(self, sim, path=()):
        self._sim, self._path = sim, path

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return _Path(self._sim, self._path + (name,))

    def __call__(self, *args):
        return _Path(self._sim, self._path + tuple(str(a) for a in args))

    def get(self, **kw):
        return self._sim.handle("GET", self._path, kw)

    def post(self, **kw):
        return self._sim.handle("POST", self._path, kw)

    def delete(self, **kw):
        return self._sim.handle("DELETE", self._path, kw)


def osd(i, host=NODE, up=True, inn=True):
    return {"id": i, "name": f"osd.{i}", "type": "osd", "status": "up" if up else "down", "in": int(inn),
            "host": host}


def tree(*osds):
    hosts = {}
    for o in osds:
        hosts.setdefault(o["host"], []).append({k: v for k, v in o.items() if k != "host"})
    return {"root": {"leaf": 0, "children": [{"type": "host", "name": h, "children": c} for h, c in hosts.items()]},
            "flags": ""}


def mon(name, host=None, quorum=True):
    return {"name": name, "host": host or name, "quorum": int(quorum), "addr": "10.0.0.1:6789/0"}


DISKS = [
    {"devpath": "/dev/sda", "size": 240 << 30, "type": "ssd", "used": "BIOS boot", "osdid": -1},
    {"devpath": "/dev/sdb", "size": 4 << 40, "type": "hdd", "osdid": -1},
    {"devpath": "/dev/sdc", "size": 4 << 40, "type": "hdd", "used": "LVM", "osdid": 3, "osdid-list": [3]},
    {"devpath": "/dev/sdd", "size": 2 << 40, "type": "hdd", "used": "ZFS", "osdid": -1},
    {"devpath": "/dev/nvme0n1", "size": 1 << 40, "type": "nvme", "osdid": -1},
]


class FakePVE(_Path):
    def __init__(self):
        super().__init__(self)
        self.calls = []
        self.status = {"fsid": "abc-123", "health": {"status": "HEALTH_OK"}}
        self.status_error = None
        self.osd_tree = tree(osd(0), osd(1, up=False, inn=False), osd(2, host="pve2"))
        self.mons = [mon("pve1"), mon("pve2"), mon("pve3")]
        self.mgrs = [{"name": "pve1", "host": "pve1", "state": "active"},
                     {"name": "pve2", "host": "pve2", "state": "standby"}]
        self.mdss = [{"name": "pve1", "host": "pve1", "state": "up:active"}]
        self.fss = [{"name": "cephfs", "data_pool": "cephfs_data", "metadata_pool": "cephfs_metadata"}]
        self.disks = [dict(d) for d in DISKS]
        self.safety = None          # None -> endpoint missing; else {"safe": bool, "status": str}
        self.pool_endpoint = "pool"  # "pools" simulates PVE < 7.2

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]

    def handle(self, method, path, kw):
        p = "/".join(path)
        self.calls.append((method, p, kw))
        prefix = f"nodes/{NODE}/"
        assert p.startswith(prefix), p
        rel = p[len(prefix):]
        if method == "GET":
            if rel == "ceph/status":
                if self.status_error:
                    raise PVEError(self.status_error)
                return self.status
            if rel == "ceph/osd":
                return self.osd_tree
            if rel == "ceph/mon":
                return self.mons
            if rel == "ceph/mgr":
                return self.mgrs
            if rel == "ceph/mds":
                return self.mdss
            if rel == "ceph/fs":
                return self.fss
            if rel == "disks/list":
                return self.disks
            if rel == "ceph/cmd-safety":
                if self.safety is None:
                    raise PVEError("Method 'GET /nodes/pve1/ceph/cmd-safety' not implemented", 501)
                return self.safety
            if rel in ("ceph/pool", "ceph/pools"):
                if rel != f"ceph/{self.pool_endpoint}":
                    raise PVEError("not implemented", 501)
                return [{"pool_name": "rbd"}]
            raise AssertionError(f"unexpected GET {p}")
        if rel.startswith("ceph/pool") and not rel.startswith(f"ceph/{self.pool_endpoint}"):
            raise PVEError("not implemented", 501)
        if rel in ("ceph/init", "ceph/osd/1/in", "ceph/osd/1/out", "ceph/osd/0/out"):
            return None
        kind = rel.split("/")[1]
        return f"UPID:{NODE}:0000AAAA:0000BBBB:65000000:ceph{method.lower()}{kind}:{rel.split('/')[-1]}:root@pam:"


@pytest.fixture
def sim(monkeypatch):
    from app.core.config import settings
    from app.api import node as node_api
    from app.services.task_tracker import task_tracker
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    for uid, name, role in ((1, "admin", UserRole.ADMIN), (2, "oper", UserRole.OPERATOR), (3, "viewer", UserRole.VIEWER)):
        s.add(User(id=uid, username=name, email=f"{name}@example.com", hashed_password="x", role=role))
    s.add(ProxmoxHost(id=HOST, name="h1", hostname="h1.invalid", username="root@pam", is_active=True))
    s.flush()
    s.add_all([UserHostPermission(user_id=2, host_id=HOST, can_manage=True),
               UserHostPermission(user_id=3, host_id=HOST, can_view=True)])
    s.commit()
    s.close()
    fake = FakePVE()
    fake.tasks = []
    monkeypatch.setattr(node_api, "_pve", lambda host: fake)
    monkeypatch.setattr(task_tracker, "register", lambda upid, host_id, node, description, **kw:
                        fake.tasks.append((upid, host_id, node, description, kw)))
    return fake


@pytest.fixture
def client(sim):
    from app.main import app
    return TestClient(app)


def _h(username="admin"):
    return {"Authorization": "Bearer " + create_access_token({"sub": username, "tv": 0})}


def _audit(action):
    s = SessionLocal()
    try:
        return [(a.success, a.details) for a in s.query(AuditLog).filter(AuditLog.action == action).all()]
    finally:
        s.close()


# ── pure safety rules ──────────────────────────────────────────────────────

def test_disk_classification_marks_only_unused_disks_eligible():
    by = {d["devpath"]: d for d in ceph_svc.classify_disks(DISKS)}
    assert by["/dev/sda"]["eligible"] is False and by["/dev/sda"]["os_disk"] is True
    assert "operating system" in by["/dev/sda"]["reason"]
    assert by["/dev/sdb"]["eligible"] is True and by["/dev/sdb"]["reason"] is None
    assert by["/dev/sdc"]["eligible"] is False and by["/dev/sdc"]["reason"] == "Already used by osd.3"
    assert by["/dev/sdd"]["eligible"] is False and "ZFS" in by["/dev/sdd"]["reason"]
    assert by["/dev/nvme0n1"]["eligible"] is True


def test_osd_create_rules():
    assert ceph_svc.osd_create_problem(DISKS, "/dev/sdb") is None
    assert "operating system" in ceph_svc.osd_create_problem(DISKS, "/dev/sda")
    assert "osd.3" in ceph_svc.osd_create_problem(DISKS, "/dev/sdc")
    assert "not a disk" in ceph_svc.osd_create_problem(DISKS, "/dev/sdz")
    assert "different disk" in ceph_svc.osd_create_problem(DISKS, "/dev/sdb", db_dev="/dev/sdb")
    assert "DB device /dev/sda" in ceph_svc.osd_create_problem(DISKS, "/dev/sdb", db_dev="/dev/sda")
    # a DB/WAL disk may already carry other OSDs' volumes
    assert ceph_svc.osd_create_problem(DISKS, "/dev/sdb", db_dev="/dev/nvme0n1", wal_dev="/dev/sdc") is None


def test_osd_destroy_rules():
    t = tree(osd(0), osd(1, up=False, inn=False), osd(4, up=True, inn=False), osd(2, host="pve2", up=False, inn=False))
    assert "still IN" in ceph_svc.osd_destroy_problem(t, 0, NODE)
    assert "still UP" in ceph_svc.osd_destroy_problem(t, 4, NODE)
    assert "lives on node pve2" in ceph_svc.osd_destroy_problem(t, 2, NODE)
    assert "not in the OSD tree" in ceph_svc.osd_destroy_problem(t, 9, NODE)
    assert ceph_svc.osd_destroy_problem(t, 1, NODE) is None
    assert [o["host"] for o in ceph_svc.flatten_osd_tree(t)] == [NODE, NODE, NODE, "pve2"]


def test_monitor_removal_rules():
    three = [mon("pve1"), mon("pve2"), mon("pve3")]
    assert ceph_svc.mon_removal_problem(three, "pve1", "pve1") is None
    assert "last Ceph monitor" in ceph_svc.mon_removal_problem([mon("pve1")], "pve1", "pve1")
    # 3 monitors, one already out of quorum: removing a healthy one leaves 1 of 2 in quorum (needs 2)
    degraded = [mon("pve1"), mon("pve2"), mon("pve3", quorum=False)]
    assert "break quorum" in ceph_svc.mon_removal_problem(degraded, "pve1", "pve1")
    # removing the one that is already out keeps quorum
    assert ceph_svc.mon_removal_problem(degraded, "pve3", "pve3") is None
    assert "runs on node pve2" in ceph_svc.mon_removal_problem(three, "pve2", "pve1")
    assert "does not exist" in ceph_svc.mon_removal_problem(three, "nope", "pve1")


def test_mgr_mds_fs_rules():
    assert "last Ceph manager" in ceph_svc.mgr_removal_problem([{"name": "a", "host": "a"}], "a", "a")
    assert ceph_svc.mgr_removal_problem([{"name": "a", "host": "a"}, {"name": "b", "host": "b"}], "a", "a") is None
    fs = [{"name": "cephfs"}]
    assert "last metadata server" in ceph_svc.mds_removal_problem([{"name": "a", "host": "a"}], fs, "a", "a")
    assert ceph_svc.mds_removal_problem([{"name": "a", "host": "a"}], [], "a", "a") is None
    assert "needs a metadata server" in ceph_svc.fs_create_problem([], [], "x")
    assert "already exists" in ceph_svc.fs_create_problem([{"name": "a"}], fs, "cephfs")


def test_install_command_and_status_classification():
    assert ceph_svc.install_command("squid") == "pveceph install --repository no-subscription --version squid"
    with pytest.raises(ValueError):
        ceph_svc.install_command("squid; rm -rf /")
    assert ceph_svc.classify_status_error("binary not installed: /usr/bin/ceph-mon") == "not_installed"
    assert ceph_svc.classify_status_error("pveceph configuration not initialized") == "not_initialised"
    assert ceph_svc.classify_status_error("rados_connect failed - No such file or directory") == "no_monitor"


# ── setup / init ───────────────────────────────────────────────────────────

def test_setup_state_reports_not_installed_with_command(client, sim):
    sim.status_error = "binary not installed: /usr/bin/ceph-mon"
    r = client.get(f"{BASE}/setup-state", headers=_h("viewer"))
    assert r.status_code == 200
    body = r.json()
    assert body["state"] == "not_installed" and body["installed"] is False
    assert body["install_commands"]["squid"] == "pveceph install --repository no-subscription --version squid"


def test_setup_state_tells_first_monitor_from_lost_quorum(client, sim):
    sim.status_error = "rados_connect failed - No such file or directory"
    assert client.get(f"{BASE}/setup-state", headers=_h()).json()["state"] == "no_quorum"
    sim.mons = []
    body = client.get(f"{BASE}/setup-state", headers=_h()).json()
    assert body["state"] == "no_monitor" and body["initialised"] is True
    sim.status_error = None
    assert client.get(f"{BASE}/setup-state", headers=_h()).json()["state"] == "ok"


def test_init_sends_network_and_is_audited(client, sim):
    sim.status_error = "pveceph configuration not initialized"
    r = client.post(f"{BASE}/init", headers=_h(), json={"network": "10.10.10.0/24",
                                                        "cluster_network": "10.10.20.0/24", "size": 3, "min_size": 2})
    assert r.status_code == 200, r.text
    assert sim.writes() == [("POST", f"nodes/{NODE}/ceph/init",
                             {"network": "10.10.10.0/24", "cluster-network": "10.10.20.0/24", "size": 3, "min_size": 2})]
    assert _audit("ceph_init")[0][0] is True


@pytest.mark.parametrize("status_error,body,code,fragment", [
    (None, {"network": "10.10.10.0/24"}, 409, "already initialised"),
    ("binary not installed: /usr/bin/ceph-mon", {"network": "10.10.10.0/24"}, 409, "pveceph install"),
    ("pveceph configuration not initialized", {"network": "not-a-net"}, 400, "CIDR"),
    ("pveceph configuration not initialized", {"network": "10.0.0.0/8", "size": 2, "min_size": 3}, 400, "min_size"),
])
def test_init_refusals(client, sim, status_error, body, code, fragment):
    sim.status_error = status_error
    r = client.post(f"{BASE}/init", headers=_h(), json=body)
    assert r.status_code == code and fragment in r.json()["detail"], r.text
    assert sim.writes() == []
    assert _audit("ceph_init")[0][0] is False


# ── OSDs ───────────────────────────────────────────────────────────────────

def test_candidate_disks_endpoint(client, sim):
    r = client.get(f"{BASE}/disks", headers=_h("viewer"))
    assert r.status_code == 200
    assert [d["devpath"] for d in r.json() if d["eligible"]] == ["/dev/sdb", "/dev/nvme0n1"]
    assert ("GET", f"nodes/{NODE}/disks/list", {"include-partitions": 0}) in sim.calls


def test_create_osd_request_shape_task_and_audit(client, sim):
    r = client.post(f"{BASE}/osd", headers=_h(), json={
        "dev": "/dev/sdb", "db_dev": "/dev/nvme0n1", "db_dev_size": 60, "encrypted": True,
        "crush_device_class": "hdd"})
    assert r.status_code == 200, r.text
    assert r.json()["upid"].startswith("UPID:")
    assert sim.writes() == [("POST", f"nodes/{NODE}/ceph/osd", {
        "dev": "/dev/sdb", "db_dev": "/dev/nvme0n1", "db_dev_size": 60.0, "encrypted": 1,
        "crush-device-class": "hdd"})]
    assert len(sim.tasks) == 1 and sim.tasks[0][1:3] == (HOST, NODE) and sim.tasks[0][4]["user_id"] == 1
    ok, details = _audit("ceph_osd_create")[0]
    assert ok is True and details["dev"] == "/dev/sdb" and details["upid"] == r.json()["upid"]


@pytest.mark.parametrize("dev,fragment", [
    ("/dev/sda", "operating system"),
    ("/dev/sdc", "osd.3"),
    ("/dev/sdd", "ZFS"),
])
def test_create_osd_refuses_used_disks(client, sim, dev, fragment):
    r = client.post(f"{BASE}/osd", headers=_h(), json={"dev": dev})
    assert r.status_code == 409 and fragment in r.json()["detail"]
    assert sim.writes() == []
    assert _audit("ceph_osd_create")[0][0] is False


def test_create_osd_rejects_non_device_path(client, sim):
    r = client.post(f"{BASE}/osd", headers=_h(), json={"dev": "/etc/passwd"})
    assert r.status_code == 400 and sim.calls == []


def test_destroy_osd_needs_typed_confirmation(client, sim):
    r = client.delete(f"{BASE}/osd/1", headers=_h())
    assert r.status_code == 400 and "osd.1" in r.json()["detail"]
    r = client.delete(f"{BASE}/osd/1?confirm=osd.2", headers=_h())
    assert r.status_code == 400
    assert sim.calls == []


@pytest.mark.parametrize("osdid,fragment", [(0, "still IN"), (2, "lives on node pve2"), (7, "not in the OSD tree")])
def test_destroy_osd_refuses_unsafe(client, sim, osdid, fragment):
    r = client.delete(f"{BASE}/osd/{osdid}?confirm=osd.{osdid}", headers=_h())
    assert r.status_code == 409 and fragment in r.json()["detail"], r.text
    assert sim.writes() == []


def test_destroy_osd_refuses_up_but_out(client, sim):
    sim.osd_tree = tree(osd(5, up=True, inn=False))
    r = client.delete(f"{BASE}/osd/5?confirm=osd.5", headers=_h())
    assert r.status_code == 409 and "still UP" in r.json()["detail"]
    assert sim.writes() == []


def test_destroy_osd_respects_ceph_safe_to_destroy(client, sim):
    sim.safety = {"safe": 0, "status": "4 pgs are still mapped to osd.1"}
    r = client.delete(f"{BASE}/osd/1?confirm=osd.1", headers=_h())
    assert r.status_code == 409 and "4 pgs are still mapped" in r.json()["detail"]
    assert ("GET", f"nodes/{NODE}/ceph/cmd-safety", {"service": "osd", "id": "1", "action": "destroy"}) in sim.calls
    assert sim.writes() == []


def test_destroy_osd_out_and_down(client, sim):
    r = client.delete(f"{BASE}/osd/1?confirm=osd.1&cleanup=true", headers=_h())
    assert r.status_code == 200, r.text
    assert sim.writes() == [("DELETE", f"nodes/{NODE}/ceph/osd/1", {"cleanup": 1})]
    assert r.json()["upid"].startswith("UPID:") and len(sim.tasks) == 1
    ok, details = _audit("ceph_osd_destroy")[0]
    assert ok and details["osdid"] == 1 and details["cleanup"] is True


def test_osd_stop_uses_service_endpoint_and_down_alias(client, sim):
    r = client.post(f"{BASE}/osd/0/down", headers=_h())
    assert r.status_code == 200, r.text
    assert sim.writes() == [("POST", f"nodes/{NODE}/ceph/stop", {"service": "osd.0"})]
    sim.safety = {"safe": False, "status": "not ok-to-stop"}
    r = client.post(f"{BASE}/osd/0/stop", headers=_h())
    assert r.status_code == 409 and "not ok-to-stop" in r.json()["detail"]
    r = client.post(f"{BASE}/osd/0/out", headers=_h())
    assert r.status_code == 200 and sim.writes()[-1] == ("POST", f"nodes/{NODE}/ceph/osd/0/out", {})


# ── monitors / managers / MDS ──────────────────────────────────────────────

def test_create_monitor(client, sim):
    r = client.post(f"{BASE}/mon/pve4", headers=_h(), json={"mon_address": "10.10.10.4"})
    assert r.status_code == 200, r.text
    assert sim.writes() == [("POST", f"nodes/{NODE}/ceph/mon/pve4", {"mon-address": "10.10.10.4"})]
    r = client.post(f"{BASE}/mon/pve1", headers=_h(), json={})
    assert r.status_code == 409 and "already exists" in r.json()["detail"]


def test_remove_last_monitor_refused(client, sim):
    sim.mons = [mon("pve1")]
    r = client.delete(f"{BASE}/mon/pve1", headers=_h())
    assert r.status_code == 409 and "last Ceph monitor" in r.json()["detail"]
    assert sim.writes() == []


def test_remove_monitor_breaking_quorum_refused(client, sim):
    sim.mons = [mon("pve1"), mon("pve2", quorum=False), mon("pve3")]
    r = client.delete(f"{BASE}/mon/pve1", headers=_h())
    assert r.status_code == 409 and "break quorum" in r.json()["detail"]
    assert sim.writes() == []
    assert _audit("ceph_mon_destroy")[0][0] is False


def test_remove_monitor(client, sim):
    r = client.delete(f"{BASE}/mon/pve1", headers=_h())
    assert r.status_code == 200, r.text
    assert sim.writes() == [("DELETE", f"nodes/{NODE}/ceph/mon/pve1", {})]
    assert len(sim.tasks) == 1


def test_managers(client, sim):
    assert client.post(f"{BASE}/mgr/pve1b", headers=_h()).status_code == 200
    assert sim.writes() == [("POST", f"nodes/{NODE}/ceph/mgr/pve1b", {})]
    assert client.delete(f"{BASE}/mgr/pve1", headers=_h()).status_code == 200
    sim.mgrs = [{"name": "pve1", "host": "pve1", "state": "active"}]
    r = client.delete(f"{BASE}/mgr/pve1", headers=_h())
    assert r.status_code == 409 and "last Ceph manager" in r.json()["detail"]
    assert client.post(f"{BASE}/mgr/bad%20id", headers=_h()).status_code == 400


def test_mds_create_and_last_mds_with_fs_refused(client, sim):
    r = client.post(f"{BASE}/mds/pve1b", headers=_h(), json={"hotstandby": True})
    assert r.status_code == 200
    assert sim.writes() == [("POST", f"nodes/{NODE}/ceph/mds/pve1b", {"hotstandby": 1})]
    r = client.delete(f"{BASE}/mds/pve1", headers=_h())
    assert r.status_code == 409 and "cephfs" in r.json()["detail"]
    sim.fss = []
    assert client.delete(f"{BASE}/mds/pve1", headers=_h()).status_code == 200


# ── CephFS / pools ─────────────────────────────────────────────────────────

def test_fs_create(client, sim):
    r = client.post(f"{BASE}/fs/media", headers=_h(), json={"pg_num": 64})
    assert r.status_code == 200, r.text
    assert sim.writes() == [("POST", f"nodes/{NODE}/ceph/fs/media", {"add-storage": 1, "pg_num": 64})]
    sim.mdss = []
    r = client.post(f"{BASE}/fs/other", headers=_h(), json={})
    assert r.status_code == 409 and "metadata server" in r.json()["detail"]


def test_fs_destroy_needs_typed_name(client, sim):
    assert client.delete(f"{BASE}/fs/cephfs", headers=_h()).status_code == 400
    assert client.delete(f"{BASE}/fs/cephfs?confirm=CephFS", headers=_h()).status_code == 400
    assert client.delete(f"{BASE}/fs/nope?confirm=nope", headers=_h()).status_code == 404
    assert sim.writes() == []
    r = client.delete(f"{BASE}/fs/cephfs?confirm=cephfs&remove_pools=true&remove_storages=true", headers=_h())
    assert r.status_code == 200, r.text
    assert sim.writes() == [("DELETE", f"nodes/{NODE}/ceph/fs/cephfs", {"remove-pools": 1, "remove-storages": 1})]
    assert _audit("ceph_fs_destroy")[-1][0] is True


def test_pool_delete_needs_typed_name_and_falls_back_to_old_path(client, sim):
    r = client.delete(f"{BASE}/pools/rbd", headers=_h())
    assert r.status_code == 400 and sim.calls == []
    r = client.delete(f"{BASE}/pools/rbd?confirm=rbd", headers=_h())
    assert r.status_code == 200 and sim.writes() == [("DELETE", f"nodes/{NODE}/ceph/pool/rbd", {})]
    sim.pool_endpoint = "pools"
    r = client.delete(f"{BASE}/pools/rbd?confirm=rbd", headers=_h())
    assert r.status_code == 200
    assert sim.writes()[-2:] == [("DELETE", f"nodes/{NODE}/ceph/pool/rbd", {}),
                                 ("DELETE", f"nodes/{NODE}/ceph/pools/rbd", {})]


# ── permissions ────────────────────────────────────────────────────────────

ADMIN_ROUTES = [
    ("post", "/init", {"network": "10.0.0.0/24"}),
    ("post", "/osd", {"dev": "/dev/sdb"}),
    ("delete", "/osd/1?confirm=osd.1", None),
    ("post", "/osd/1/out", None),
    ("post", "/mon/pve4", {}),
    ("delete", "/mon/pve1", None),
    ("post", "/mgr/pve4", None),
    ("delete", "/mgr/pve1", None),
    ("post", "/mds/pve4", {}),
    ("delete", "/mds/pve1", None),
    ("post", "/fs/x", {}),
    ("delete", "/fs/cephfs?confirm=cephfs", None),
    ("post", "/pools", {"name": "x"}),
    ("delete", "/pools/rbd?confirm=rbd", None),
]


@pytest.mark.parametrize("method,path,body", ADMIN_ROUTES)
@pytest.mark.parametrize("user", ["oper", "viewer"])
def test_changes_are_admin_only(client, sim, method, path, body, user):
    kw = {"json": body} if body is not None else {}
    r = client.request(method.upper(), BASE + path, headers=_h(user), **kw)
    assert r.status_code == 403 and r.json()["detail"] == "Admin privileges required"
    assert sim.calls == []


@pytest.mark.parametrize("path", ["/setup-state", "/disks", "/osd", "/mon", "/mgr", "/mds", "/fs", "/pools"])
def test_reads_open_to_viewers_on_granted_host(client, sim, path):
    assert client.get(BASE + path, headers=_h("viewer")).status_code == 200


def test_reads_refused_on_ungranted_host(client, sim):
    s = SessionLocal()
    s.add(ProxmoxHost(id=2, name="h2", hostname="h2.invalid", username="root@pam", is_active=True))
    s.commit()
    s.close()
    r = client.get(f"{API}/2/nodes/{NODE}/ceph/disks", headers=_h("viewer"))
    assert r.status_code == 403 and r.json()["detail"] == "No access to this Proxmox host"
    assert sim.calls == []

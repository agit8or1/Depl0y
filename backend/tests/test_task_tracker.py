"""Task tracker: the in-memory UPID registry (task_tracker.py) and the /tasks API.

Proxmox is a fake proxmoxer object; the background poller thread is never started -
the tests call `_poll_one` directly. The API runs against the throwaway SQLite database.
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.core.database import SessionLocal, engine
from app.core.security import create_access_token
from app.models.database import Base, ProxmoxHost, ProxmoxNode, User, UserHostPermission, UserRole
from app.services import task_tracker as tt_mod
from app.services.task_tracker import TaskTracker

API = "/api/v1/tasks"
UPID = "UPID:pve-a:0000ABCD:00112233:65F00000:qmstart:113:root@pam:"
UPID_MIG = "UPID:pve-a:0000ABCE:00112234:65F00001:qmmigrate:114:root@pam:"


# ── fake Proxmox ──────────────────────────────────────────────────────────

class FakePVE:
    def __init__(self):
        self.status = {}        # upid -> status dict
        self.logs = {}          # upid -> log lines
        self.active = {}        # node -> active tasks
        self.calls = []

    def __getattr__(self, name):
        return _P(self, (name,))

    def handle(self, method, path, kw):
        self.calls.append((method, path, kw))
        if path == ("nodes",):
            return [{"node": "pve-a", "status": "online"}]
        if len(path) == 3 and path[2] == "tasks":                  # nodes(n).tasks.get
            return self.active.get(path[1], [])
        upid = path[3]
        if method == "DELETE":
            return None
        if path[-1] == "status":
            if upid not in self.status:
                raise RuntimeError("no such task")
            return dict(self.status[upid])
        return list(self.logs.get(upid, []))                      # .log


class _P:
    def __init__(self, sim, path):
        self._sim, self._path = sim, path

    def __getattr__(self, name):
        return _P(self._sim, self._path + (name,))

    def __call__(self, *args):
        return _P(self._sim, self._path + tuple(str(a) for a in args))

    def get(self, **kw):
        return self._sim.handle("GET", self._path, kw)

    def delete(self, **kw):
        return self._sim.handle("DELETE", self._path, kw)


@pytest.fixture
def db(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    for uid, name, role in ((1, "admin", UserRole.ADMIN), (2, "oper", UserRole.OPERATOR),
                            (3, "viewer", UserRole.VIEWER)):
        s.add(User(id=uid, username=name, email=f"{name}@example.com", hashed_password="x", role=role))
    s.add(ProxmoxHost(id=1, name="h1", hostname="h1.invalid", username="root@pam", is_active=True))
    s.flush()
    s.add_all([
        ProxmoxNode(id=10, host_id=1, node_name="pve-a", status="online"),
        ProxmoxNode(id=11, host_id=1, node_name="pve-off", status="offline"),
        UserHostPermission(user_id=2, host_id=1, can_view=True, can_manage=True),
        UserHostPermission(user_id=3, host_id=1, can_view=True),
    ])
    s.commit()
    yield s
    s.close()


@pytest.fixture
def pve(monkeypatch, db):
    sim = FakePVE()
    fake_service = lambda host: SimpleNamespace(proxmox=sim)  # noqa: E731
    import app.services.proxmox as proxmox_mod
    monkeypatch.setattr(proxmox_mod, "ProxmoxService", fake_service)
    from app.api import tasks
    monkeypatch.setattr(tasks, "ProxmoxService", fake_service)
    return sim


@pytest.fixture
def tracker(monkeypatch):
    """A fresh tracker that never starts its poller thread."""
    t = TaskTracker(max_history=3)
    monkeypatch.setattr(t, "_ensure_poller_running", lambda: None)
    return t


# ── registry ──────────────────────────────────────────────────────────────

def test_register_infers_type_and_is_running(tracker):
    info = tracker.register(UPID, host_id=1, node="pve-a", description="Start VM 113", user_id=2, vmid=113)
    assert info["task_type"] == "qmstart" and info["status"] == "running"
    assert info["finished_at"] is None
    assert tracker.get_running() == [info]
    assert tracker.get_task(UPID) == info
    # Callers get copies, not the live dict.
    tracker.get_running()[0]["status"] = "hacked"
    assert tracker.get_task(UPID)["status"] == "running"


def test_explicit_task_type_wins(tracker):
    assert tracker.register("not-a-upid", 1, "n", "d", task_type="vzdump")["task_type"] == "vzdump"
    assert TaskTracker._infer_type("not-a-upid") == "unknown"


def test_completion_moves_task_to_history(tracker):
    tracker.register(UPID, 1, "pve-a", "start", user_id=2)
    tracker.update_status(UPID, "running")              # still running: stays put
    assert len(tracker.get_running()) == 1
    tracker.update_status(UPID, "stopped", "OK")
    assert tracker.get_running() == []
    [done] = tracker.get_history()
    assert done["status"] == "stopped" and done["exit_status"] == "OK" and done["finished_at"]
    assert tracker.get_task(UPID)["exit_status"] == "OK"
    tracker.update_status("UPID:unknown", "stopped")   # unknown UPID is ignored


def test_history_is_bounded_newest_first_and_filterable(tracker):
    for i in range(5):
        upid = f"UPID:pve-a:{i}:0:0:qmstop:{i}:root@pam:"
        tracker.register(upid, 1, "pve-a", f"t{i}", user_id=2 if i % 2 else 3)
        tracker.update_status(upid, "stopped", "OK")
    hist = tracker.get_history()
    assert [t["description"] for t in hist] == ["t4", "t3", "t2"]     # max_history=3
    assert [t["description"] for t in tracker.get_history(user_id=2)] == ["t3"]
    assert len(tracker.get_history(limit=1)) == 1


def test_estimate_progress_time_based_and_capped(tracker):
    info = tracker.register(UPID, 1, "pve-a", "start")                   # qmstart: 15 s
    assert 0 <= tracker.estimate_progress(info) < 20
    info["started_at"] = (datetime.now(timezone.utc) - timedelta(seconds=6)).isoformat()
    assert 35 <= tracker.estimate_progress(info) <= 45
    info["started_at"] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    assert tracker.estimate_progress(info) == 60.0                       # never past 60% on time alone
    info["log_progress"] = 87.5
    assert tracker.estimate_progress(info) == 87.5                       # real log progress wins
    assert tracker.estimate_progress({"status": "stopped"}) == 100.0
    assert tracker.estimate_progress({"status": "running", "started_at": "garbage"}) == 0.0


@pytest.mark.parametrize("log,expected", [
    ([{"n": 1, "t": "migration status: active (transferred 1.2 GiB of 8 GiB), total 25%"},
      {"n": 2, "t": "transferred: 4 GiB of 8 GiB (50.00%)"}], 50.0),
    ({"data": [{"t": "xfer 1500 MB 32%"}]}, 32.0),
    ([{"t": "no numbers here"}, {"t": "500% bogus"}], None),
    ([], None),
    (None, None),
    (["plain string 12.5 %"], 12.5),
])
def test_parse_log_progress(log, expected):
    assert TaskTracker._parse_log_progress(log, "qmmigrate") == expected


# ── poller ────────────────────────────────────────────────────────────────

def test_poll_one_finishes_task(tracker, pve):
    tracker.register(UPID, 1, "pve-a", "start")
    pve.status[UPID] = {"status": "stopped", "exitstatus": "OK"}
    tracker._poll_one(tracker.get_task(UPID))
    assert tracker.get_running() == [] and tracker.get_history()[0]["exit_status"] == "OK"


def test_poll_one_records_monotonic_log_progress(tracker, pve):
    tracker.register(UPID_MIG, 1, "pve-a", "migrate")
    pve.status[UPID_MIG] = {"status": "running"}
    pve.logs[UPID_MIG] = [{"n": 1, "t": "total 40%"}]
    tracker._poll_one(tracker.get_task(UPID_MIG))
    assert tracker.get_task(UPID_MIG)["log_progress"] == 40.0
    pve.logs[UPID_MIG] = [{"n": 1, "t": "total 10%"}]                  # a new pass restarts lower
    tracker._poll_one(tracker.get_task(UPID_MIG))
    assert tracker.get_task(UPID_MIG)["log_progress"] == 40.0
    assert tracker.estimate_progress(tracker.get_task(UPID_MIG)) == 40.0


def test_poll_one_survives_errors_and_inactive_host(tracker, pve, db):
    tracker.register(UPID, 1, "pve-a", "start")
    tracker._poll_one(tracker.get_task(UPID))       # status lookup raises: swallowed
    assert tracker.get_task(UPID)["status"] == "running"
    db.query(ProxmoxHost).update({"is_active": False})
    db.commit()
    pve.status[UPID] = {"status": "stopped", "exitstatus": "OK"}
    tracker._poll_one(tracker.get_task(UPID))       # host inactive: no poll
    assert tracker.get_task(UPID)["status"] == "running"


def test_poll_loop_exits_when_idle(tracker, monkeypatch):
    monkeypatch.setattr(tracker._stop_event, "wait", lambda timeout: False)
    tracker._poll_loop()                            # returns immediately: nothing running


def test_external_progress_cache_and_prune(tracker, pve):
    pve.logs[UPID_MIG] = [{"t": "total 30%"}]
    assert tracker.progress_for_external(UPID_MIG, 1, "pve-a", None, "qmmigrate") == 30.0
    pve.logs[UPID_MIG] = [{"t": "total 70%"}]
    assert tracker.progress_for_external(UPID_MIG, 1, "pve-a", None, "qmmigrate") == 30.0  # TTL cache
    tracker._ext_progress_ttl = 0
    assert tracker.progress_for_external(UPID_MIG, 1, "pve-a", None, "qmmigrate") == 70.0
    pve.logs[UPID_MIG] = []
    assert tracker.progress_for_external(UPID_MIG, 1, "pve-a", None, "qmmigrate") == 70.0  # keeps last good
    assert tracker.progress_for_external("UPID:x", 1, "pve-a", None, "vncshell") is None
    tracker.prune_ext_progress(set())
    assert tracker._ext_progress == {}


def test_external_progress_time_fallback(tracker, pve):
    import time
    started = time.time() - 30
    pct = tracker.progress_for_external("UPID:pve-a:1:1:1:vzdump:1:root@pam:", 1, "pve-a", started, "vzdump")
    assert 4.0 <= pct <= 6.0                         # 30 s of a 600 s reference
    assert tracker.progress_for_external("UPID:n", 1, "pve-a", None, "vzdump") == 0.0


def test_module_singleton():
    assert isinstance(tt_mod.task_tracker, TaskTracker)


# ── API ───────────────────────────────────────────────────────────────────

@pytest.fixture
def client(monkeypatch, tracker, db):
    from app.api import tasks
    from app.main import app
    monkeypatch.setattr(tasks, "task_tracker", tracker)
    return TestClient(app)


def _h(username):
    return {"Authorization": "Bearer " + create_access_token({"sub": username, "tv": 0})}


def test_running_merges_tracked_and_proxmox_tasks(client, tracker, pve):
    tracker.register(UPID, 1, "pve-a", "Start VM 113", user_id=1)
    pve.active["pve-a"] = [
        {"upid": UPID, "type": "qmstart", "id": "113", "starttime": 1},        # duplicate of tracked
        {"upid": UPID_MIG, "type": "qmmigrate", "id": "114", "starttime": 1},
        {"upid": "UPID:pve-a:9:9:9:vncshell::root@pam:", "type": "vncshell"},   # interactive: hidden
    ]
    pve.logs[UPID_MIG] = [{"t": "total 42%"}]
    r = client.get(API + "/running", headers=_h("admin"))
    assert r.status_code == 200, r.text
    by = {t["upid"]: t for t in r.json()}
    assert set(by) == {UPID, UPID_MIG}
    assert by[UPID]["description"] == "Start VM 113" and "source" not in by[UPID]
    mig = by[UPID_MIG]
    assert mig["source"] == "proxmox" and mig["node"] == "pve-a" and mig["vmid"] == "114"
    assert mig["description"] == "qmmigrate on pve-a (VM 114)" and mig["progress"] == 42.0
    # The offline node was never queried.
    assert not any("pve-off" in p for _, p, _ in pve.calls)


def test_history_non_admin_sees_only_own(client, tracker):
    for i, uid in enumerate((1, 2, 3)):
        upid = f"UPID:pve-a:{i}:0:0:qmstop:{i}:root@pam:"
        tracker.register(upid, 1, "pve-a", f"by{uid}", user_id=uid)
        tracker.update_status(upid, "stopped", "OK")
    assert {t["description"] for t in client.get(API + "/history", headers=_h("admin")).json()} == {"by1", "by2", "by3"}
    assert [t["description"] for t in client.get(API + "/history", headers=_h("admin"),
                                                 params={"user_id": 3}).json()] == ["by3"]
    # A viewer asking for someone else's tasks still only gets their own.
    assert [t["description"] for t in client.get(API + "/history", headers=_h("viewer"),
                                                 params={"user_id": 1}).json()] == ["by3"]


def test_status_endpoint_adds_tracker_metadata(client, tracker, pve):
    tracker.register(UPID, 1, "pve-a", "Start VM 113")
    pve.status[UPID] = {"status": "running", "upid": UPID}
    r = client.get(f"{API}/1/pve-a/{UPID}/status", headers=_h("viewer"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "running" and body["description"] == "Start VM 113"
    assert 0 <= body["progress"] <= 60


def test_status_errors(client, pve):
    assert client.get(f"{API}/1/pve-a/{UPID}/status", headers=_h("admin")).status_code == 500
    assert client.get(f"{API}/99/pve-a/{UPID}/status", headers=_h("admin")).status_code == 404


def test_log_endpoint(client, pve):
    pve.logs[UPID] = [{"n": 1, "t": "starting"}, {"n": 2, "t": "TASK OK"}]
    r = client.get(f"{API}/1/pve-a/{UPID}/log", headers=_h("viewer"), params={"start": 0, "limit": 10})
    assert r.json() == {"lines": ["starting", "TASK OK"]}
    [(m, path, kw)] = [c for c in pve.calls if c[1][-1] == "log"]
    assert path == ("nodes", "pve-a", "tasks", UPID, "log") and kw == {"start": 0, "limit": 10}


def test_stop_task_requires_operator_and_updates_tracker(client, tracker, pve):
    tracker.register(UPID, 1, "pve-a", "Start VM 113")
    assert client.delete(f"{API}/1/pve-a/{UPID}", headers=_h("viewer")).status_code == 403
    assert not any(m == "DELETE" for m, _, _ in pve.calls)
    r = client.delete(f"{API}/1/pve-a/{UPID}", headers=_h("oper"))
    assert r.status_code == 200 and r.json() == {"success": True}
    assert ("DELETE", ("nodes", "pve-a", "tasks", UPID), {}) in pve.calls
    assert tracker.get_running() == []
    assert tracker.get_task(UPID)["status"] == "stopped"


def test_unauthenticated_is_rejected(client):
    assert client.get(API + "/running").status_code == 401

"""Shared harness for the storage / network / SDN / firewall / backup route tests.

Requests go through the real FastAPI app (auth, roles, host scoping, request
validation) against a throwaway SQLite database. ProxmoxService is replaced in
every route module by a simulated Proxmox API that records each proxmoxer call
as (METHOD, "api/path", params) and answers from a reply table, so no network
or Proxmox host is involved.

Users: admin (1), oper (2), viewer (3). Host 1 is granted to oper and viewer,
host 2 to nobody.
"""
import types

import pytest
from proxmoxer.core import ResourceException
from fastapi.testclient import TestClient

from app.core.cache import pve_cache
from app.core.database import SessionLocal, engine
from app.core.security import create_access_token
from tests.auth_headers import BearerHeaders
from app.models.database import Base, ProxmoxHost, User, UserHostPermission, UserRole

MINE, OTHER = 1, 2
DENIED = "No access to this Proxmox host"


class PVEError(ResourceException):
    """A proxmoxer.ResourceException: Proxmox's reason is in status_message."""

    def __init__(self, msg, status_code=500):
        super().__init__(status_code, msg, "")


class FakePVE:
    def __init__(self, calls=None, path=(), replies=None):
        self._calls = [] if calls is None else calls
        self._path = path
        self._replies = {} if replies is None else replies

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return FakePVE(self._calls, self._path + (name,), self._replies)

    def __call__(self, resource_id=None):
        # proxmoxer splits string ids on "/" into separate path parts
        if resource_id in (None, ""):
            return self
        parts = resource_id.split("/") if isinstance(resource_id, str) else [str(resource_id)]
        return FakePVE(self._calls, self._path + tuple(parts), self._replies)

    def _do(self, method, **kw):
        path = "/".join(self._path)
        self._calls.append((method, path, kw))
        reply = self._replies.get((method, path))
        if isinstance(reply, Exception):
            raise reply
        return reply(kw) if callable(reply) else reply

    def get(self, **kw):
        return self._do("GET", **kw)

    def post(self, **kw):
        return self._do("POST", **kw)

    def put(self, **kw):
        return self._do("PUT", **kw)

    def delete(self, **kw):
        return self._do("DELETE", **kw)

    # helpers for assertions
    def reply(self, method, path, value):
        self._replies[(method, path)] = value

    @property
    def calls(self):
        return list(self._calls)

    @property
    def writes(self):
        return [c for c in self._calls if c[0] != "GET"]

    def reset(self):
        del self._calls[:]


ROUTE_MODULES = ("app.api.node", "app.api.sdn", "app.api.pve_firewall", "app.api.vm_config")


@pytest.fixture
def env(monkeypatch):
    import importlib

    from app.core.config import settings
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)

    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    for uid, name, role in ((1, "admin", UserRole.ADMIN), (2, "oper", UserRole.OPERATOR),
                            (3, "viewer", UserRole.VIEWER)):
        s.add(User(id=uid, username=name, email=f"{name}@example.com", hashed_password="x", role=role))
    for hid in (MINE, OTHER):
        s.add(ProxmoxHost(id=hid, name=f"h{hid}", hostname=f"h{hid}.invalid", username="root@pam",
                          is_active=True))
    s.flush()
    s.add_all([UserHostPermission(user_id=2, host_id=MINE, can_view=True),
               UserHostPermission(user_id=3, host_id=MINE, can_view=True)])
    s.commit()
    s.close()

    pve = FakePVE()
    hosts_used = []

    class FakeService:
        def __init__(self, host, *a, **kw):
            hosts_used.append(host.id)
            self.proxmox = pve

    for mod in ROUTE_MODULES:
        monkeypatch.setattr(importlib.import_module(mod), "ProxmoxService", FakeService)

    tracked = []
    from app.services.task_tracker import task_tracker
    monkeypatch.setattr(task_tracker, "register", lambda *a, **kw: tracked.append((a, kw)))

    pve_cache.clear()
    from app.main import app
    yield types.SimpleNamespace(pve=pve, client=TestClient(app), tracked=tracked, hosts_used=hosts_used)
    pve_cache.clear()


def auth(username):
    return {"Authorization": "Bearer " + create_access_token({"sub": username, "tv": 0})}


# Minted when used, not at import: a token from collection time expires in long runs.
ADMIN, OPER, VIEWER = BearerHeaders("admin"), BearerHeaders("oper"), BearerHeaders("viewer")

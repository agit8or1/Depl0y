"""An unreachable PBS host fails fast and is logged once, not on every call."""
import logging
from types import SimpleNamespace

import pytest
import requests

from app.services import pbs as pbs_mod
from app.services.pbs import PBSService, PBSUnreachable


def _server(**kw):
    base = dict(name="pbs2", hostname="10.0.0.4", port=8007, verify_ssl=False,
                api_token_id="root@pam!t", api_token_secret="s", username=None, password=None)
    base.update(kw)
    return SimpleNamespace(**base)


class _Resp:
    def __init__(self, data):
        self._data = data

    def raise_for_status(self):
        pass

    def json(self):
        return {"data": self._data}


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    pbs_mod._unreachable.clear()
    PBSService._ticket_cache.clear()
    now = [1_000_000.0]
    monkeypatch.setattr(pbs_mod.time, "time", lambda: now[0])
    yield now
    pbs_mod._unreachable.clear()


@pytest.fixture
def calls(monkeypatch):
    """Record Session.get calls; each test sets the behaviour in calls.behaviour."""
    rec = SimpleNamespace(n=0, behaviour=None)

    def fake_get(self, url, params=None, timeout=None):
        rec.n += 1
        return rec.behaviour()

    monkeypatch.setattr(requests.Session, "get", fake_get)
    return rec


def _timeout():
    raise requests.exceptions.ConnectTimeout("TLS probe of 10.0.0.4:8007 timed out")


def test_failed_host_is_not_contacted_again_until_the_backoff_ends(calls, clock):
    calls.behaviour = _timeout
    svc = PBSService(_server())
    with pytest.raises(requests.exceptions.ConnectTimeout):
        svc._get("/version")
    assert calls.n == 1

    # inside the window: fails at once, still a ConnectionError for existing callers
    for _ in range(5):
        with pytest.raises(PBSUnreachable) as ei:
            svc._get("/admin/datastore")
        assert isinstance(ei.value, requests.exceptions.ConnectionError)
    assert calls.n == 1

    # after the window the host is tried again
    clock[0] += pbs_mod.UNREACHABLE_BACKOFF_MIN + 1
    with pytest.raises(requests.exceptions.ConnectTimeout):
        svc._get("/version")
    assert calls.n == 2


def test_backoff_doubles_up_to_the_maximum(calls, clock):
    calls.behaviour = _timeout
    svc = PBSService(_server())
    windows = []
    for _ in range(8):
        with pytest.raises(requests.exceptions.ConnectTimeout):
            svc._get("/version")
        retry_after, backoff = pbs_mod._unreachable["10.0.0.4:8007"]
        windows.append(backoff)
        clock[0] = retry_after + 0.1
    assert windows[:3] == [30, 60, 120]
    assert windows[-1] == pbs_mod.UNREACHABLE_BACKOFF_MAX


def test_outage_is_logged_once_and_recovery_is_logged(calls, clock, caplog):
    caplog.set_level(logging.DEBUG, logger="app.services.pbs")
    calls.behaviour = _timeout
    svc = PBSService(_server())
    for _ in range(3):
        assert svc.test_connection() is False
        assert svc.get_remotes() == []
        clock[0] += pbs_mod.UNREACHABLE_BACKOFF_MAX + 1
    problems = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(problems) == 1 and "unreachable" in problems[0].getMessage()

    calls.behaviour = lambda: _Resp({"version": "4.0"})
    assert svc.test_connection() is True
    assert "10.0.0.4:8007" not in pbs_mod._unreachable
    assert any("reachable again" in r.getMessage() for r in caplog.records)


def test_other_hosts_are_unaffected(calls):
    calls.behaviour = _timeout
    with pytest.raises(requests.exceptions.ConnectTimeout):
        PBSService(_server())._get("/version")
    calls.behaviour = lambda: _Resp({"version": "4.0"})
    assert PBSService(_server(name="pbs1", hostname="192.168.22.8"))._get("/version") == {"version": "4.0"}


def test_certificate_errors_do_not_count_as_an_outage(calls):
    def ssl_error():
        raise requests.exceptions.SSLError("certificate does not match the pinned one")
    calls.behaviour = ssl_error
    svc = PBSService(_server())
    for _ in range(2):
        with pytest.raises(requests.exceptions.SSLError):
            svc._get("/version")
    assert calls.n == 2
    assert pbs_mod._unreachable == {}


def test_ticket_login_shares_the_backoff(monkeypatch, calls):
    posts = []

    def fake_post(url, **kw):
        posts.append(url)
        raise requests.exceptions.ConnectTimeout("timed out")

    monkeypatch.setattr(pbs_mod.requests, "post", fake_post)
    calls.behaviour = lambda: _Resp({})
    server = _server(api_token_id=None, api_token_secret=None, username="root@pam", password="pw")
    svc = PBSService(server)
    assert len(posts) == 1
    # the API call after the failed login does not wait for another timeout
    with pytest.raises(PBSUnreachable):
        svc._get("/version")
    PBSService(server)
    assert len(posts) == 1 and calls.n == 0


def test_manual_connection_test_skips_the_backoff(calls):
    calls.behaviour = _timeout
    server = _server()
    with pytest.raises(requests.exceptions.ConnectTimeout):
        PBSService(server)._get("/version")
    calls.behaviour = lambda: _Resp({"version": "4.0"})
    pbs_mod.retry_now(server)
    assert PBSService(server).test_connection() is True
    assert calls.n == 2

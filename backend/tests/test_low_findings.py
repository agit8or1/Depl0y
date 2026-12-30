"""Small hardening rules that have no better home."""
import pytest

from app.core.identifiers import check_address


def test_version_check_is_cached(monkeypatch):
    """The route is public: each request used to become a request to GitHub."""
    from app.api import system_updates
    asked = []

    class Service:
        def get_latest_release(self):
            asked.append(1)
            return {"version": "9.9.9"}
    monkeypatch.setattr(system_updates, "GitHubUpdateService", Service)
    monkeypatch.setattr(system_updates, "_release", {"at": float("-inf"), "value": None})
    assert [system_updates.get_version_info()["version"] for _ in range(5)] == ["9.9.9"] * 5
    assert len(asked) == 1


def test_bug_report_mail_is_escaped(monkeypatch):
    from types import SimpleNamespace

    from app.api import bug_report
    sent = []

    class SMTP:
        def __init__(self, *a, **k): assert k["timeout"]
        def __enter__(self): return self
        def __exit__(self, *a): return None
        def send_message(self, m): sent.append(m)
    monkeypatch.setattr(bug_report.smtplib, "SMTP", SMTP)
    report = bug_report.BugReport(subject="x\r\nBcc: a@example.com", description="<img src=x onerror=alert(1)>")
    bug_report.submit_bug_report(report, SimpleNamespace(username="u<b>", email="u@example.com"))
    assert sent[0]["Bcc"] is None
    page = sent[0].get_payload()[1].get_payload(decode=True).decode()
    assert "<img" not in page and "&lt;img" in page and "u<b>" not in page


def test_a_wrong_bmc_login_is_not_repeated():
    import requests
    from app.services.scheduler import _retry_bmc
    tries = []

    def login(status):
        tries.append(status)
        raise requests.HTTPError(response=type("R", (), {"status_code": status})())
    for status, expected in ((401, 1), (503, 3)):
        tries.clear()
        with pytest.raises(requests.HTTPError):
            _retry_bmc(lambda: login(status), delay=0)
        assert len(tries) == expected


@pytest.mark.parametrize("reported,expected", [("192.0.2.7", "192.0.2.7"), ("127.0.0.1", None), ("169.254.1.1", None),
                                               ("192.0.2.7;id", None), ("", None), ("0.0.0.0", None)])
def test_guest_reported_addresses_are_validated(reported, expected):
    from unittest.mock import MagicMock

    from app.services.proxmox import ProxmoxService
    service = ProxmoxService.__new__(ProxmoxService)
    service.proxmox = MagicMock()
    service.proxmox.nodes.return_value.qemu.return_value.agent.get.return_value = {
        "result": [{"ip-addresses": [{"ip-address-type": "ipv4", "ip-address": reported}]}]}
    assert service.get_vm_agent_ip("pve1", 100) == expected


@pytest.mark.parametrize("value", ["pve1\n", "pve\n1"])
def test_names_with_a_line_break_are_refused(value):
    from app.services import ceph, hazfs, ssh_trust, time_sync
    assert not ceph.NAME_RE.match(value) and not ssh_trust._NODE_NAME_RE.match(value) and not hazfs._NAME.match(value)
    assert not time_sync._looks_like_hostname(value)
    with pytest.raises(ValueError):
        check_address(value)

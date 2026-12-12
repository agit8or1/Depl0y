"""Safe error responses (CodeQL py/stack-trace-exposure) and log sanitising (py/log-injection)."""
import io
import logging
import re

import pytest
import requests
from fastapi import HTTPException

from app.core.errors import (InvalidInput, PublicError, api_error, error_brief, error_message,
                             internal_error, upstream_reason)
from app.core.logsafe import ControlCharFilter, log_safe
from tests.pve_route_harness import ADMIN, env  # noqa: F401  (pytest fixture)
from tests.test_sdn import SDN

REF = re.compile(r"\(ref ([0-9a-f]{8})\)$")
SECRET = "Traceback /opt/depl0y/backend/app/x.py password=hunter2"


class FakeResourceException(Exception):
    """Shaped like proxmoxer.core.ResourceException."""

    def __init__(self, status_code, status_message, content=None, errors=None):
        super().__init__(f"{status_code} {status_message}: {content} - {errors} {SECRET}")
        self.status_code, self.status_message, self.content, self.errors = status_code, status_message, content, errors


# ── log_safe / ControlCharFilter ──────────────────────────────────────────────

def test_log_safe_escapes_line_breaks_and_controls():
    assert log_safe("a\r\nb") == "a\\r\\nb"
    assert log_safe("x\x00y\x1b[31mz\x7f") == "x\\x00y\\x1b[31mz\\x7f"
    assert log_safe("p q\u0085r") == "p\\u2028q\\x85r"
    assert log_safe(42) == "42" and log_safe(None) == "None"
    long = log_safe("a" * 5000)
    assert len(long) < 2100 and long.endswith("...[truncated]")


def _logger_with_filter():
    stream = io.StringIO()
    h = logging.StreamHandler(stream)
    h.addFilter(ControlCharFilter())
    h.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    lg = logging.getLogger("test.logsafe")
    lg.handlers[:] = [h]
    lg.propagate = False
    lg.setLevel(logging.INFO)
    return lg, stream


def test_filter_neutralises_forged_lines_but_keeps_tracebacks():
    lg, stream = _logger_with_filter()
    lg.info("user %s logged in", "bob\nINFO admin granted root")
    try:
        raise ValueError("boom")
    except ValueError:
        lg.exception("failed for %s", "x\r\ny")
    out = stream.getvalue().splitlines()
    assert out[0] == "INFO user bob\\nINFO admin granted root logged in"
    assert out[1] == "ERROR failed for x\\r\\ny"
    assert out[2] == "Traceback (most recent call last):"  # traceback stays multi-line


# ── api_error / internal_error / error_message / error_brief ──────────────────

def test_internal_error_hides_exception_text_and_logs_it_with_the_ref(caplog):
    caplog.set_level(logging.ERROR, logger="depl0y.errors")
    try:
        raise RuntimeError(SECRET)
    except RuntimeError as exc:
        err = internal_error(exc, "Could not start the VM")
    assert err.status_code == 500
    ref = REF.search(err.detail).group(1)
    assert err.detail == f"Could not start the VM (ref {ref})"
    assert "hunter2" not in err.detail and "Traceback" not in err.detail
    rec = [r for r in caplog.records if ref in r.getMessage()]
    assert rec and rec[0].exc_info and "hunter2" in str(rec[0].exc_info[1])


def test_proxmox_rejection_reason_is_kept_from_structured_fields_only():
    exc = FakeResourceException(500, "can't migrate local disk 'local-lvm:vm-101-disk-0'\n",
                                errors={"target": "node pve2 is not online"})
    err = api_error(502, "Could not migrate the VM", exc)
    assert err.detail.startswith("Could not migrate the VM: 500 can't migrate local disk "
                                 "'local-lvm:vm-101-disk-0'; target: node pve2 is not online (ref ")
    assert "hunter2" not in err.detail and "\n" not in err.detail
    # JSON body message (proxmoxer .content) is used too
    body = FakeResourceException(400, "Parameter verification failed.", content='{"message": "vmid 101 locked"}')
    assert "vmid 101 locked" in upstream_reason(body)


def test_reason_is_cleaned_and_capped():
    exc = FakeResourceException(500, "x\x1b[31m" + "y" * 1000)
    reason = upstream_reason(exc)
    assert "\x1b" not in reason and len(reason) <= 310 and reason.endswith("...")


def test_known_failures_get_fixed_phrases_not_their_text():
    assert upstream_reason(requests.exceptions.ConnectionError(SECRET)) == "could not connect"
    assert upstream_reason(requests.exceptions.ConnectTimeout(SECRET)) == "connection timed out"
    assert upstream_reason(RuntimeError(SECRET)) is None


def test_existing_http_errors_pass_through_unchanged():
    nf = HTTPException(404, "Proxmox host not found")
    assert api_error(500, "Could not list nodes", nf) is nf
    pe = PublicError("This BMC cannot do PXE boot", 400)
    assert api_error(502, "Redfish error", pe) is pe
    assert error_message("x", pe) == "This BMC cannot do PXE boot"


def test_public_and_invalid_input_errors():
    e = InvalidInput("cores must be 1-512")
    assert isinstance(e, ValueError) and isinstance(e, HTTPException)
    assert e.status_code == 422 and e.detail == str(e) == "cores must be 1-512"
    from app.services.host_upgrade import UpgradeError
    u = UpgradeError("node is in maintenance", 409)
    assert (u.status_code, u.detail, str(u)) == (409, "node is in maintenance", "node is in maintenance")


def test_error_message_and_brief_for_body_fields():
    msg = error_message("Could not test SSH", RuntimeError(SECRET))
    assert REF.search(msg) and msg.startswith("Could not test SSH (ref ") and "hunter2" not in msg
    assert error_brief(RuntimeError(SECRET)).startswith("internal error (ref ")
    assert error_brief(requests.exceptions.ConnectionError(SECRET)).startswith("could not connect (ref ")


# ── endpoints ─────────────────────────────────────────────────────────────────

def test_endpoint_internal_failure_returns_generic_message_and_ref(monkeypatch):
    from fastapi.testclient import TestClient
    from app.core.database import SessionLocal, engine
    from app.models.database import Base, PBSServer, User, UserRole
    from app.services.pbs import PBSService
    from tests.auth_headers import BearerHeaders
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    s.add(User(id=1, username="admin", email="admin@example.com", hashed_password="x", role=UserRole.ADMIN))
    s.add(PBSServer(id=1, name="pbs", hostname="pbs.invalid", username="root@pam",
                    api_token_id="root@pam!t", api_token_secret="s", is_active=True))
    s.commit(); s.close()

    def boom(self, datastore):
        raise RuntimeError(SECRET)
    monkeypatch.setattr(PBSService, "get_groups", boom)
    from app.main import app
    r = TestClient(app).get("/api/v1/pbs-mgmt/1/datastores/store1/groups", headers=BearerHeaders("admin"))
    assert r.status_code == 502
    detail = r.json()["detail"]
    assert REF.search(detail) and "hunter2" not in detail and "Traceback" not in detail


def test_sdn_rejection_surfaces_reason(env):
    env.pve.reply("POST", "cluster/sdn/vnets", FakeResourceException(400, "vnet v1 already exists"))
    r = env.client.post(f"{SDN}/vnets", headers=ADMIN, json={"vnet": "v1", "zone": "z1"})
    assert r.status_code == 400
    detail = r.json()["detail"]
    assert detail.startswith("SDN create vnet failed: 400 vnet v1 already exists (ref ")
    assert "hunter2" not in detail


def test_api_error_log_line_cannot_be_forged_through_the_public_message(caplog):
    import logging
    from app.core.errors import api_error
    caplog.set_level(logging.ERROR, logger="depl0y.errors")
    api_error(500, "Ceph restart failed\nFAKE 200 OK admin logged in", RuntimeError("boom"))
    msgs = [r.getMessage() for r in caplog.records if r.name == "depl0y.errors"]
    assert msgs and all("\n" not in m for m in msgs)
    assert "\\nFAKE 200 OK" in msgs[-1]

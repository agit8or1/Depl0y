"""Request-supplied identifiers cannot rewrite Depl0y's outbound requests (CodeQL py/partial-ssrf).

PBS datastore, remote and job names, Redfish interface ids and RAG document ids
come from the request path and were put into the URL of a request Depl0y sends
with stored credentials. A value such as ".." or "x?y" changed which endpoint
was called (for run_job, an operator could POST to any PBS API path).
"""
import ssl
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.core.database import SessionLocal, engine
from app.core.path_segments import MD5_HEX, REDFISH_ID, InvalidPathSegment, path_segment
from app.models.database import Base, PBSServer, User, UserRole
from tests.auth_headers import BearerHeaders

API = "/api/v1"
BAD = ["..", ".", "../x", "a/b", "x?y=z", "x#f", "x&y", "%2e%2e", "a b", "", "-x", ".hidden", "a" * 200, "a\nb"]


# ── the validator ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("value", ["store1", "backup_2026", "s3-cold.tier", "job-0001"])
def test_safe_ids_pass_unchanged(value):
    assert path_segment(value, "x") == value


@pytest.mark.parametrize("value", BAD + [None, 7])
def test_unsafe_ids_rejected_with_400(value):
    with pytest.raises(InvalidPathSegment) as exc:
        path_segment(value, "datastore")
    assert exc.value.status_code == 400 and exc.value.detail == "Invalid datastore"
    assert isinstance(exc.value, ValueError)


def test_redfish_and_md5_patterns():
    assert path_segment("NIC.Integrated.1-1:1", "iface", REDFISH_ID) == "NIC.Integrated.1-1:1"
    assert path_segment("0123456789abcdef0123456789abcdef", "doc", MD5_HEX)
    for v in ("../Systems/1", "1?x", "0123456789ABCDEF0123456789ABCDEF"):
        with pytest.raises(InvalidPathSegment):
            path_segment(v, "id", MD5_HEX if len(v) == 32 else REDFISH_ID)


# ── services never send a request for a bad id ────────────────────────────────

def _pbs():
    from app.services.pbs import PBSService
    svc = PBSService.__new__(PBSService)
    svc.base_url = "https://pbs.invalid:8007/api2/json"
    svc.server = SimpleNamespace(name="pbs", hostname="pbs.invalid")
    svc.session = MagicMock()
    return svc


@pytest.mark.parametrize("call", [
    lambda s, v: s.get_datastore_usage(v),
    lambda s, v: s.get_groups(v),
    lambda s, v: s.get_snapshots(v),
    lambda s, v: s.delete_sync_job(v),
    lambda s, v: s.run_sync_job(v),
    lambda s, v: s.verify_snapshot(v, "vm", "100", 1700000000),
    lambda s, v: s.forget_snapshot(v, "vm", "100", 1700000000),
    lambda s, v: s.get_task_log(v),
    lambda s, v: s.get_task_status(v),
])
def test_pbs_service_refuses_unsafe_ids(call, monkeypatch):
    from app.services import pbs as pbs_mod
    monkeypatch.setattr(pbs_mod, "_check_reachable", lambda server: None)
    svc = _pbs()
    for bad in ("../../nodes/localhost/status", "x?y=1", ".."):
        with pytest.raises(InvalidPathSegment):
            call(svc, bad)
    svc.session.get.assert_not_called()
    svc.session.post.assert_not_called()
    svc.session.delete.assert_not_called()


def test_redfish_patch_refuses_unsafe_interface_id():
    from app.services.idrac import RedfishClient
    c = RedfishClient("bmc.invalid", "u", "p")
    c.session = MagicMock()
    with pytest.raises(InvalidPathSegment):
        c.patch_network_interface("../../Systems/System.Embedded.1", {"x": 1})
    c.session.patch.assert_not_called()
    c.session.patch.return_value.json.return_value = {}
    c.patch_network_interface("NIC.1", {"x": 1})
    assert c.session.patch.call_args.args[0].endswith("/EthernetInterfaces/NIC.1")


# ── API: 400, and no request made ─────────────────────────────────────────────

@pytest.fixture
def db(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    for uid, name, role in ((1, "admin", UserRole.ADMIN), (2, "oper", UserRole.OPERATOR)):
        s.add(User(id=uid, username=name, email=f"{name}@example.com", hashed_password="x", role=role))
    s.add(PBSServer(id=1, name="pbs", hostname="pbs.invalid", username="root@pam",
                    api_token_id="root@pam!t", api_token_secret="s", is_active=True))
    s.commit()
    yield s
    s.close()


@pytest.fixture
def client(db):
    from app.main import app
    return TestClient(app)


def test_run_job_refuses_unsafe_job_id(client, monkeypatch):
    from app.services.pbs import PBSService
    sent = []
    monkeypatch.setattr(PBSService, "_post", lambda self, path, data=None: sent.append(path))
    monkeypatch.setattr(PBSService, "get_sync_jobs", lambda self: [])
    # Encoded so the client does not normalise them away; the app decodes them to "..", "x?y=1".
    for bad, jt in (("%2E%2E", "prune"), ("x%3Fy%3D1", "verify"), ("%2E%2E", "sync")):
        r = client.post(f"{API}/pbs-mgmt/1/jobs/{bad}/run?job_type={jt}", headers=BearerHeaders("oper"))
        assert r.status_code == 400, (bad, jt, r.status_code, r.text)
    assert sent == []
    r = client.post(f"{API}/pbs-mgmt/1/jobs/nightly-1/run?job_type=prune", headers=BearerHeaders("oper"))
    assert r.status_code == 200 and sent == ["/admin/prune/nightly-1/run"]


def test_rag_delete_requires_md5_doc_id(client, monkeypatch):
    from app.api import llm
    monkeypatch.setattr(llm, "_get_vm_creds", lambda vm_id, db: pytest.fail("must validate before any lookup"))
    for bad in ("%2E%2E", "abc", "x%3Fy", "0123456789ABCDEF0123456789ABCDEF"):
        r = client.delete(f"{API}/llm/ai-tune/1/rag/docs/{bad}", headers=BearerHeaders("oper"))
        assert r.status_code == 400, (bad, r.status_code)


@pytest.mark.parametrize("ip", ["fe80::1%25x%3Ffields%3Dall", "fe80::1%25eth0", "not-an-ip"])
def test_geoip_lookup_rejects_scoped_or_invalid_addresses(client, ip, monkeypatch):
    import httpx
    from app.core import async_http
    monkeypatch.setattr(async_http, "_TRANSPORT",
                        httpx.MockTransport(lambda req: pytest.fail("no request expected")))
    r = client.get(f"{API}/security/lookup-ip/{ip}", headers=BearerHeaders("admin"))
    assert r.status_code == 400


def test_geoip_lookup_uses_canonical_address(client, monkeypatch):
    import httpx
    from app.core import async_http
    seen = []

    def handler(req):
        seen.append(str(req.url))
        return httpx.Response(200, json={"status": "success", "country": "X", "countryCode": "XX"})

    monkeypatch.setattr(async_http, "_TRANSPORT", httpx.MockTransport(handler))
    r = client.get(f"{API}/security/lookup-ip/2001:0db8:0000:0000:0000:0000:0000:0001", headers=BearerHeaders("admin"))
    assert r.status_code == 200
    assert seen == ["http://ip-api.com/json/2001:db8::1?fields=status,country,countryCode,city,isp,org"]


# ── TLS floors (CodeQL py/insecure-protocol) ──────────────────────────────────

def test_non_legacy_contexts_require_tls12(monkeypatch):
    from app.services import tls_trust
    assert tls_trust._no_verify_context().minimum_version == ssl.TLSVersion.TLSv1_2
    import datetime
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "h")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1))
            .sign(key, hashes.SHA256()))
    trust = tls_trust.Trust(mode="pin", fingerprint="x", pem=cert.public_bytes(serialization.Encoding.PEM).decode())
    monkeypatch.setattr(tls_trust, "resolve", lambda host, port, **kw: trust)
    assert tls_trust.websocket_ssl_context("h", 443).minimum_version == ssl.TLSVersion.TLSv1_2
    # The legacy context for old BMCs (pinned) keeps the library minimum (TLS 1.0 at
    # SECLEVEL=0); see test_legacy_context_still_negotiates_tls10 for a real handshake.
    assert tls_trust._legacy_context().minimum_version == ssl.TLSVersion.MINIMUM_SUPPORTED


def test_legacy_context_still_negotiates_tls10(tmp_path):
    """iDRAC 7/8 only speak TLS 1.0: the legacy context must complete that handshake."""
    import socket
    import subprocess
    import threading
    from app.services import tls_trust
    key, crt = tmp_path / "k.pem", tmp_path / "c.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-keyout", str(key), "-out", str(crt), "-subj", "/CN=bmc"], check=True, capture_output=True)
    srv = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    srv.load_cert_chain(crt, key)
    srv.set_ciphers("DEFAULT:@SECLEVEL=0")
    # Building a TLS-1.0-only *test server* needs the deprecated constant: expected here.
    with pytest.warns(DeprecationWarning):
        srv.minimum_version = ssl.TLSVersion.TLSv1
        srv.maximum_version = ssl.TLSVersion.TLSv1
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    port = sock.getsockname()[1]

    def serve():
        conn, _ = sock.accept()
        try:
            with srv.wrap_socket(conn, server_side=True):
                pass
        except (ssl.SSLError, OSError):
            pass

    threading.Thread(target=serve, daemon=True).start()
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
            with tls_trust._legacy_context().wrap_socket(raw) as tls:
                version = tls.version()
    except ssl.SSLError as exc:
        pytest.skip(f"this OpenSSL build cannot do TLS 1.0 at all: {exc}")
    finally:
        sock.close()
    assert version == "TLSv1"


# ── ISO download target stays inside the storage directory (py/path-injection) ─

def test_iso_download_refuses_symlink_escaping_storage(client, tmp_path, monkeypatch):
    from app.api import isos
    from app.core.config import settings
    store = tmp_path / "isos"
    store.mkdir()
    outside = tmp_path / "outside.iso"   # does not exist: os.path.exists() on the link is False
    monkeypatch.setattr(settings, "ISO_STORAGE_PATH", str(store))
    started = []
    monkeypatch.setattr(isos, "check_url", lambda url: url)
    monkeypatch.setattr(isos, "download_iso_background", lambda *a: started.append(a))
    body = {"name": "t", "os_type": "ubuntu"}

    # A (dangling) symlink in the directory that points elsewhere is refused; before,
    # exists() was False for it and the download would have written through it.
    (store / "evil.iso").symlink_to(outside)
    r = client.post(f"{API}/isos/download", headers=BearerHeaders("oper"),
                    json={**body, "url": "https://example.invalid/evil.iso"})
    assert r.status_code == 400 and started == []

    # Traversal in the URL or the name is reduced to a file inside the directory.
    r = client.post(f"{API}/isos/download", headers=BearerHeaders("oper"),
                    json={**body, "url": "https://example.invalid/a/../../ok.iso"})
    assert r.status_code == 201, r.text
    assert started[0][1] == str(store / "ok.iso")
    assert "storage_path" not in r.json()


def test_pbs_upid_pattern_accepts_real_task_ids_only():
    from app.core.path_segments import PBS_UPID
    good = [
        "UPID:pbs:000004D2:0000162E:00000001:6577A1B2:garbage_collection:store1:root@pam:",
        r"UPID:pbs1:00001A2B:00ABCDEF:00000003:6577A1B2:verificationjob:store1\x3av\x2d100:root@pam!depl0y:",
    ]
    for u in good:
        assert path_segment(u, "task id", PBS_UPID) == u
    for bad in ("..", ".", "../log", "UPID:x/../../nodes", "UPID:a?b=c", "x", "UPID:", "UPID:a b"):
        with pytest.raises(InvalidPathSegment):
            path_segment(bad, "task id", PBS_UPID)


def test_pbs_task_log_still_encodes_a_valid_upid(monkeypatch):
    from app.services import pbs as pbs_mod
    monkeypatch.setattr(pbs_mod, "_check_reachable", lambda server: None)
    monkeypatch.setattr(pbs_mod, "_mark_reachable", lambda server: None)
    svc = _pbs()
    svc.session.get.return_value.json.return_value = {"data": [{"n": 1, "t": "ok"}]}
    upid = r"UPID:pbs:000004D2:0000162E:00000001:6577A1B2:verificationjob:store1\x3av:root@pam:"
    assert svc.get_task_log(upid) == ["ok"]
    url = svc.session.get.call_args.args[0]
    assert url.endswith("/nodes/localhost/tasks/" + __import__("urllib.parse").parse.quote(upid, safe="") + "/log")

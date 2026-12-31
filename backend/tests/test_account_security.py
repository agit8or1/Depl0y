"""Sessions, passwords, two-factor setup, API keys and stored secrets.

Regressions of 2.2.145 and earlier: an access token kept working after sign-out, a stolen session
could switch 2FA off through /totp/setup, API keys could create more keys and survived a password
reset, and TOTP and webhook secrets were stored as plain text.
"""
import hashlib
import hmac
import json

import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core import secret_store
from app.core.config import settings
from app.core.database import SessionLocal, _encrypt_stored_secrets, engine
from app.core.security import get_password_hash
from app.models.database import (
    ApiKey, AuditLog, Base, Notification, ProxmoxHost, RefreshToken, SystemSettings, User, UserHostPermission, UserRole,
    VirtualMachine,
)

API = "/api/v1"
PASSWORD = "correct-Horse-9"
KEY = "dk_" + "k" * 32
SECRET = "JBSWY3DPEHPK3PXP" * 2


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    s = SessionLocal()
    hashed = get_password_hash(PASSWORD)
    for uid, name, role in ((1, "admin", UserRole.ADMIN), (2, "oper", UserRole.OPERATOR)):
        s.add(User(id=uid, username=name, email=f"{name}@example.com", hashed_password=hashed, role=role))
    s.flush()
    s.add(ApiKey(id=7, user_id=2, name="ci", key_prefix=KEY[:8], key_hash=get_password_hash(KEY), is_active=True))
    s.commit()
    yield s
    s.close()


@pytest.fixture
def new():
    from app.main import app
    return lambda: TestClient(app)


def sign_in(client, username="oper", password=PASSWORD):
    r = client.post(f"{API}/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    client.headers["Authorization"] = "Bearer " + r.json()["access_token"]
    return client


def me(client):
    return client.get(f"{API}/auth/me").status_code


# ── sessions ────────────────────────────────────────────────────────────────

def test_signing_out_ends_the_access_token_too(db, new):
    here, there = sign_in(new()), sign_in(new())
    assert here.post(f"{API}/auth/logout").status_code == 200
    assert me(here) == 401 and me(there) == 200


def test_revoking_a_session_ends_it_at_once(db, new):
    here, there = sign_in(new()), sign_in(new())
    newest = here.get(f"{API}/auth/sessions").json()[0]["id"]
    assert here.delete(f"{API}/auth/sessions/{newest}").status_code == 200
    assert me(there) == 401 and me(here) == 200


def test_a_session_survives_renewal(db, new):
    client = sign_in(new())
    old = client.headers["Authorization"]
    r = client.post(f"{API}/auth/refresh")
    client.headers["Authorization"] = "Bearer " + r.json()["access_token"]
    assert me(client) == 200
    client.headers["Authorization"] = old           # a request that was already on its way
    assert me(client) == 200
    client.post(f"{API}/auth/logout")
    assert me(client) == 401


@pytest.mark.parametrize("method,path", [("PATCH", "/auth/me/password"), ("POST", "/users/change-password")])
def test_changing_the_password_signs_out_other_sessions(db, new, method, path):
    here, there = sign_in(new()), sign_in(new())
    weak = here.request(method, API + path, json={"current_password": PASSWORD, "new_password": "short"})
    assert weak.status_code in (400, 422) and me(there) == 200
    r = here.request(method, API + path, json={"current_password": PASSWORD, "new_password": "another-Horse-8"})
    assert r.status_code == 200, r.text
    assert me(here) == 200 and me(there) == 401
    assert there.post(f"{API}/auth/refresh").status_code == 401
    assert here.post(f"{API}/auth/refresh").status_code == 200


def test_both_password_routes_follow_the_policy(db, new):
    db.add(SystemSettings(key="password_policy", value="min_length:20"))
    db.commit()
    client = sign_in(new())
    results = [client.request(m, API + p, json={"current_password": PASSWORD, "new_password": "another-Horse-8"}).status_code
               for m, p in (("PATCH", "/auth/me/password"), ("POST", "/users/change-password"))]
    assert results == [400, 400]


# ── two-factor ──────────────────────────────────────────────────────────────

def test_setup_cannot_switch_two_factor_off(db, new):
    client = sign_in(new())
    db.query(User).filter(User.id == 2).update({"totp_enabled": True, "totp_secret": SECRET})
    db.commit()
    assert client.post(f"{API}/auth/totp/setup").status_code == 400
    assert client.post(f"{API}/auth/totp/setup", json={"code": "000000"}).status_code == 400
    r = client.post(f"{API}/auth/totp/setup", json={"code": pyotp.TOTP(SECRET).now()})
    assert r.status_code == 200
    db.expire_all()
    user = db.get(User, 2)
    assert user.totp_enabled and user.totp_secret == SECRET, "an abandoned setup changes nothing"
    fresh = r.json()["secret"]
    assert client.post(f"{API}/auth/totp/verify", json={"code": pyotp.TOTP(fresh).now()}).status_code == 200
    db.expire_all()
    user = db.get(User, 2)
    assert user.totp_enabled and user.totp_secret == fresh and user.totp_pending_secret is None


def test_first_setup(db, new):
    client = sign_in(new())
    secret = client.post(f"{API}/auth/totp/setup").json()["secret"]
    assert client.get(f"{API}/auth/me").json()["totp_enabled"] is False
    r = client.post(f"{API}/auth/totp/verify", json={"code": pyotp.TOTP(secret).now()})
    assert r.status_code == 200 and len(r.json()["backup_codes"]) > 0


# ── API keys ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("method,path,body", [
    ("POST", "/auth/api-keys", {"name": "more"}), ("DELETE", "/auth/api-keys/7", None),
    ("PATCH", "/auth/me/password", {"current_password": PASSWORD, "new_password": "another-Horse-8"}),
    ("POST", "/users/change-password", {"current_password": PASSWORD, "new_password": "another-Horse-8"}),
    ("POST", "/auth/totp/setup", None), ("POST", "/auth/totp/verify", {"code": "1"}), ("POST", "/auth/totp/disable", {"code": "1"}),
    ("POST", "/auth/totp/backup-codes", {"code": "1"}), ("DELETE", "/auth/sessions/1", None),
])
def test_an_api_key_cannot_change_credentials(db, new, method, path, body):
    r = new().request(method, API + path, json=body, headers={"X-API-Key": KEY})
    assert r.status_code == 403 and "API key" in r.json()["detail"]


@pytest.mark.parametrize("path,body", [("reset-password", None), ("set-password", {"password": "another-Horse-8"})])
def test_a_password_reset_revokes_keys_and_sessions(db, new, path, body):
    victim, admin = sign_in(new()), sign_in(new(), "admin")
    r = admin.post(f"{API}/users/2/{path}", json=body)
    assert r.status_code == 200 and "1 API key" in r.json()["message"]
    assert me(victim) == 401 and victim.post(f"{API}/auth/refresh").status_code == 401
    assert new().get(f"{API}/auth/sessions", headers={"X-API-Key": KEY}).status_code == 401
    assert me(admin) == 200


def test_admins_can_list_and_revoke_other_users_keys(db, new):
    admin, oper = sign_in(new(), "admin"), sign_in(new())
    listed = admin.get(f"{API}/users/2/api-keys").json()["api_keys"]
    assert [k["id"] for k in listed] == [7] and "key_hash" not in listed[0]
    assert oper.get(f"{API}/users/1/api-keys").status_code == 403
    assert oper.delete(f"{API}/users/2/api-keys/7").status_code == 403
    assert admin.delete(f"{API}/users/1/api-keys/7").status_code == 404
    assert admin.delete(f"{API}/users/2/api-keys/7").status_code == 200
    assert new().get(f"{API}/auth/sessions", headers={"X-API-Key": KEY}).status_code == 401


def test_deleting_a_user_removes_credentials_and_keeps_records(db, new):
    oper, admin = sign_in(new()), sign_in(new(), "admin")
    db.add(ProxmoxHost(id=1, name="h", hostname="h.invalid", username="root@pam", is_active=True))
    db.flush()
    db.add_all([Notification(user_id=2, title="t", message="m"), UserHostPermission(user_id=2, host_id=1),
                AuditLog(user_id=2, action="x", resource_type="y"),
                VirtualMachine(id=5, vmid=105, name="vm", hostname="vm", proxmox_host_id=1, os_type="UBUNTU", cpu_cores=1,
                               memory=512, disk_size=8, username="u", password="", created_by=2)])
    db.commit()
    assert admin.delete(f"{API}/users/2").status_code == 204
    db.expire_all()
    assert db.get(User, 2) is None and me(oper) == 401
    for model in (ApiKey, Notification, UserHostPermission):
        assert db.query(model).filter(model.user_id == 2).count() == 0
    assert db.query(RefreshToken).filter(RefreshToken.user_id == 2).count() == 0
    assert db.get(VirtualMachine, 5).created_by == 1
    assert db.query(AuditLog).filter(AuditLog.action == "x").one().user_id is None


# ── secrets at rest and in responses ────────────────────────────────────────

def raw(db, sql):
    return db.execute(text(sql)).scalar()


def test_secrets_are_encrypted_in_the_database(db):
    db.query(User).filter(User.id == 1).one().totp_secret = SECRET
    db.add(SystemSettings(key="smtp_password", value="hunter2"))
    db.add(SystemSettings(value="visible", key="app_name"))
    db.commit()
    assert raw(db, "SELECT totp_secret FROM users WHERE id=1").startswith(secret_store.PREFIX)
    assert raw(db, "SELECT value FROM system_settings WHERE key='smtp_password'").startswith(secret_store.PREFIX)
    assert raw(db, "SELECT value FROM system_settings WHERE key='app_name'") == "visible"
    row = db.query(SystemSettings).filter(SystemSettings.key == "smtp_password").one()
    assert row.value == "hunter2" and db.get(User, 1).totp_secret == SECRET
    row.value = "hunter3"
    db.commit()
    assert "hunter3" not in raw(db, "SELECT value FROM system_settings WHERE key='smtp_password'") and row.value == "hunter3"


def test_plain_secrets_of_older_versions_are_read_and_encrypted_at_start(db):
    db.execute(text("UPDATE users SET totp_secret=:s WHERE id=1"), {"s": SECRET})
    db.execute(text("INSERT INTO system_settings (key, value, updated_at) VALUES ('smtp_password', 'old', '2026-01-01')"))
    db.commit()
    assert db.get(User, 1).totp_secret == SECRET
    db.rollback()
    _encrypt_stored_secrets()
    first = raw(db, "SELECT totp_secret FROM users WHERE id=1")
    db.rollback()
    _encrypt_stored_secrets()
    db.expire_all()
    assert first.startswith(secret_store.PREFIX) and raw(db, "SELECT totp_secret FROM users WHERE id=1") == first
    assert db.get(User, 1).totp_secret == SECRET
    assert db.query(SystemSettings).filter(SystemSettings.key == "smtp_password").one().value == "old"


def test_a_secret_of_another_key_reads_as_empty():
    from cryptography.fernet import Fernet
    assert secret_store.unseal(secret_store.PREFIX + Fernet(Fernet.generate_key()).encrypt(b"x").decode()) == ""


def test_settings_are_masked_and_the_mask_is_not_saved(db, new):
    admin = sign_in(new(), "admin")
    admin.patch(f"{API}/system/settings", json={"smtp_password": "hunter2", "smtp_host": "mail.example.com"})
    shown = admin.get(f"{API}/system/settings").json()
    assert shown["smtp_password"] == secret_store.MASK and shown["smtp_host"] == "mail.example.com"
    admin.patch(f"{API}/system/settings", json=shown)
    db.expire_all()
    assert db.query(SystemSettings).filter(SystemSettings.key == "smtp_password").one().value == "hunter2"


def test_the_masked_slack_address_does_not_replace_the_real_one(db, new):
    admin = sign_in(new(), "admin")
    url = "https://hooks.slack.invalid/services/T0/B0/abcdefghijklmnop"
    admin.put(f"{API}/integrations/slack", json={"webhook_url": url})
    shown = admin.get(f"{API}/integrations/slack").json()["webhook_url"]
    assert "abcdefgh" not in shown
    admin.put(f"{API}/integrations/slack", json={"webhook_url": shown, "channel": "#ops"})
    db.expire_all()
    assert db.query(SystemSettings).filter(SystemSettings.key == "slack_webhook_url").one().value == url


def test_webhook_secrets_are_not_shown_and_survive_edits(db, new):
    admin = sign_in(new(), "admin")
    hook = {"name": "h", "url": "https://hook.invalid/x", "events": ["vm.start"], "secret": "s3cret"}
    created = admin.post(f"{API}/notifications/webhooks", json=hook).json()
    listed = admin.get(f"{API}/notifications/webhooks").json()["webhooks"][0]
    edited = admin.put(f"{API}/notifications/webhooks/{created['id']}", json={**hook, "secret": "", "enabled": False}).json()
    for shown in (created, listed, edited):
        assert shown["secret"] is None and shown["has_secret"] is True
    db.expire_all()
    stored = json.loads(db.query(SystemSettings).filter(SystemSettings.key == "webhooks").one().value)
    assert stored[0]["secret"] == "s3cret" and stored[0]["enabled"] is False


@pytest.mark.parametrize("test_route", [False, True])
def test_webhook_signature_covers_the_bytes_that_are_sent(db, new, monkeypatch, test_route):
    import asyncio

    import httpx
    from app.services.webhook_dispatcher import dispatcher
    sent = []

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

        async def post(self, url, content, headers, timeout):
            sent.append((url, content, headers))
            return httpx.Response(200, text="ok")
    hooks = [{"id": str(i), "name": "n", "url": f"https://hook{i}.invalid", "events": [], "secret": f"key{i}"} for i in (1, 2)]
    db.add(SystemSettings(key="webhooks", value=json.dumps(hooks)))
    db.commit()
    admin = sign_in(new(), "admin")
    monkeypatch.setattr(httpx, "AsyncClient", Client)
    if test_route:
        assert admin.post(f"{API}/notifications/webhooks/1/test").status_code == 200
    else:
        asyncio.run(dispatcher.dispatch(db, "vm.start", {"vmid": 1}))
        assert len(sent) == 2
    for url, content, headers in sent:
        key = f"key{url[len('https://hook')]}".encode()
        assert headers["X-Depl0y-Signature"] == "sha256=" + hmac.new(key, content, hashlib.sha256).hexdigest()
        assert b"signature" not in content, "one receiver must not see another one's signature"


# ── stored guest passwords ──────────────────────────────────────────────────

def test_a_new_vm_address_needs_the_password_again(db, new):
    from app.core.security import encrypt_data
    db.add(ProxmoxHost(id=1, name="h", hostname="h.invalid", username="root@pam", is_active=True))
    db.flush()
    db.add(UserHostPermission(user_id=2, host_id=1))
    db.add(VirtualMachine(id=5, vmid=105, name="vm", hostname="vm", proxmox_host_id=1, os_type="UBUNTU", cpu_cores=1, memory=512,
                          disk_size=8, username="u", password=encrypt_data("guest-pw"), ip_address="192.0.2.10", created_by=2))
    db.commit()
    oper = sign_in(new())
    stored = db.get(VirtualMachine, 5).password

    def password_after(**change):
        assert oper.put(f"{API}/vms/5", json=change).status_code == 200
        db.expire_all()
        return db.get(VirtualMachine, 5).password
    assert password_after(name="renamed", ip_address="192.0.2.10") == stored
    assert password_after(ip_address="203.0.113.9") == ""
    assert password_after(ip_address="203.0.113.10", password="new") not in ("", stored)
    assert oper.put(f"{API}/vms/5", json={"ip_address": "-oProxyCommand=x"}).status_code == 422
    for route in ("check", "install", "scan-security"):
        r = oper.post(f"{API}/updates/vm/5/{route}", json={"ip_address": "203.0.113.66"})
        assert r.status_code == 422, (route, r.text)

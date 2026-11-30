"""The backend and nginx (nginx-depl0y.conf) send the same security headers."""
import re
from pathlib import Path

from fastapi.testclient import TestClient

from app.middleware.security import CONTENT_SECURITY_POLICY

NGINX_CONF = Path(__file__).resolve().parents[2] / "nginx-depl0y.conf"


def _nginx_header_values(name):
    text = NGINX_CONF.read_text()
    return re.findall(rf'add_header {re.escape(name)} "([^"]*)" always;', text)


def test_nginx_csp_matches_backend():
    values = _nginx_header_values("Content-Security-Policy")
    # / , /assets, /downloads/ and /install.sh each repeat it (add_header is not inherited).
    assert len(values) == 4
    assert set(values) == {CONTENT_SECURITY_POLICY}


def test_csp_has_no_unsafe_script_sources():
    script_src = next(d for d in CONTENT_SECURITY_POLICY.split(";") if d.strip().startswith("script-src"))
    assert "unsafe-inline" not in script_src and "unsafe-eval" not in script_src
    assert "frame-ancestors 'none'" in CONTENT_SECURITY_POLICY
    assert "object-src 'none'" in CONTENT_SECURITY_POLICY


def test_every_static_location_sends_the_full_header_set():
    for name in ("X-Frame-Options", "X-Content-Type-Options", "Referrer-Policy", "Permissions-Policy"):
        assert len(_nginx_header_values(name)) == 4, name


def test_backend_sends_the_policy():
    from app.core.database import engine
    from app.main import app
    from app.models.database import Base
    Base.metadata.create_all(bind=engine)
    r = TestClient(app).get("/api/v1/auth/oidc/config")
    assert r.status_code == 200
    assert r.headers["content-security-policy"] == CONTENT_SECURITY_POLICY
    assert r.headers["x-frame-options"] == "DENY"

"""create_admin.py, which install.sh runs on every install and upgrade.

2.2.145 and earlier reset 'admin' to the password "admin", removed its 2FA and re-enabled it
on every run, so re-running install.sh to upgrade opened the panel to anyone.
"""
import io
import re
from pathlib import Path

import create_admin
import pytest
from sqlalchemy import text

from app.core.database import SessionLocal, engine
from app.core.security import get_password_hash, verify_password
from app.models import User, UserRole
from app.models.database import Base, SystemSettings

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    session = SessionLocal()
    yield session
    session.close()


def _state(db):
    db.expire_all()
    return [(u.username, u.hashed_password, u.totp_enabled, u.totp_secret, u.is_active, u.role, u.token_version)
            for u in db.query(User).order_by(User.id)]


PASSWORD = "Random-Passw0rd-123"


@pytest.fixture(autouse=True)
def typed(monkeypatch):
    def give(line):
        monkeypatch.setattr("sys.stdin", io.StringIO(line))
    give(PASSWORD + "\n")
    return give


def _never_printed(capsys):
    captured = capsys.readouterr()
    return PASSWORD not in captured.out + captured.err


@pytest.mark.parametrize("username,active", [("admin", True), ("admin", False), ("owner", True)])
def test_an_upgrade_changes_no_account(db, capsys, username, active):
    db.add(User(username=username, email="a@example.com", hashed_password=get_password_hash("Changed-1!"),
                role=UserRole.ADMIN, is_active=active, totp_enabled=True, totp_secret="SECRET", token_version=3))
    db.commit()
    before = _state(db)
    assert create_admin.main([]) == 0
    assert _state(db) == before
    assert _never_printed(capsys)


def test_first_install_creates_the_account_once(db, capsys):
    assert create_admin.main([]) == 0
    assert _never_printed(capsys)
    user = db.query(User).one()
    assert user.role == UserRole.ADMIN and user.is_active
    assert verify_password(PASSWORD, user.hashed_password) and not verify_password("admin", user.hashed_password)
    before = _state(db)
    assert create_admin.main([]) == 0
    assert _state(db) == before


def test_explicit_reset(db, capsys):
    db.add_all([User(username="admin", email="a@example.com", hashed_password="x", role=UserRole.ADMIN, is_active=False,
                     totp_enabled=True, totp_secret="S", token_version=3),
                User(username="oper", email="o@example.com", hashed_password="y", role=UserRole.OPERATOR)])
    db.commit()
    other = _state(db)[1]
    assert create_admin.main(["--reset"]) == 0
    assert _never_printed(capsys)
    db.expire_all()
    user = db.query(User).filter_by(username="admin").one()
    assert verify_password(PASSWORD, user.hashed_password)
    assert user.is_active and not user.totp_enabled and user.totp_secret is None
    assert user.token_version == 4, "existing sessions must end"
    assert _state(db)[1] == other


@pytest.mark.parametrize("line", ["", "\n", "admin\n", "x" * 73 + "\n"])
def test_a_missing_or_weak_password_changes_nothing(db, typed, line):
    typed(line)
    assert create_admin.main([]) == 1
    assert _state(db) == []
    db.add(User(username="admin", email="a@example.com", hashed_password="x", role=UserRole.ADMIN, totp_enabled=True))
    db.commit()
    before = _state(db)
    typed(line)
    assert create_admin.main(["--reset"]) == 1
    assert _state(db) == before


def test_reset_without_an_admin_and_bad_arguments_change_nothing(db):
    assert create_admin.main(["--reset"]) == 1
    assert create_admin.main(["--force"]) == 2
    assert _state(db) == []


def test_installer_resets_only_on_request():
    code = "\n".join(line for line in (ROOT / "install.sh").read_text().splitlines() if not line.lstrip().startswith("#"))
    assert len(re.findall(r"create_admin\.py <<<", code)) == 1
    assert len(re.findall(r"create_admin\.py --reset", code)) == 1
    guard = code.index('if [ "$RESET_PASSWORD" = true ]; then')
    assert code.index("create_admin.py --reset") > guard
    assert "/dev/urandom" in code and 'create_admin.py "' not in code
    assert "hashed_password" not in code and "admin / admin" not in code


def test_installer_can_store_the_version_in_the_real_table(db):
    """updated_at has no database default: leaving it out made the statement fail unnoticed."""
    script = (ROOT / "install.sh").read_text()
    statement = re.search(r"INSERT OR REPLACE INTO system_settings.*?;", script, re.S).group(0)
    for version in ("1.0.0", "2.0.0"):
        db.execute(text(statement.replace("${DEPL0Y_VERSION}", version)))
        db.commit()
        db.expire_all()
        assert db.query(SystemSettings).filter_by(key="app_version").one().value == version

#!/usr/bin/env python3
"""Create the first administrator, or (--reset) recover the 'admin' account.

Without arguments this does nothing once any user exists: install.sh runs it on every
install and upgrade, and an upgrade must never touch passwords, 2FA or disabled accounts.
Passwords are random and shown once, on the terminal only.
"""
import os
import secrets
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault('DATABASE_URL', 'sqlite:////var/lib/depl0y/db/depl0y.db')

from app.core.database import SessionLocal, init_db  # noqa: E402 - needs the path and DATABASE_URL above
from app.core.security import get_password_hash  # noqa: E402
from app.models import User, UserRole  # noqa: E402

UNCHANGED = "Existing users kept; no password was changed."


def _show(password: str) -> None:
    print("  Username: admin")
    print(f"  Password: {password}")
    print("  This password is shown only once. Change it after signing in.")


def create_first_admin(db) -> bool:
    """Create 'admin' in an empty database. Returns False, changing nothing, if there are users."""
    if db.query(User.id).first() is not None:
        print(UNCHANGED)
        return False
    password = secrets.token_urlsafe(15)
    db.add(User(username="admin", email="admin@localhost", hashed_password=get_password_hash(password),
                role=UserRole.ADMIN, is_active=True, totp_enabled=False, totp_secret=None))
    db.commit()
    print("Created the administrator account:")
    _show(password)
    return True


def reset_admin(db) -> bool:
    """New random password for 'admin', 2FA off, existing sessions ended. Only on request."""
    user = db.query(User).filter(User.username == "admin").first()
    if user is None:
        print("There is no user named 'admin'; nothing was changed.")
        return False
    password = secrets.token_urlsafe(15)
    user.hashed_password = get_password_hash(password)
    user.totp_enabled = False
    user.totp_secret = None
    user.is_active = True
    user.token_version = (user.token_version or 0) + 1
    db.commit()
    print("The administrator password was reset and 2FA is off for this account:")
    _show(password)
    return True


def main(argv) -> int:
    if argv not in ([], ["--reset"]):
        print("usage: create_admin.py [--reset]", file=sys.stderr)
        return 2
    # install.sh runs this before the backend has ever started: the tables may not exist yet
    init_db()
    db = SessionLocal()
    try:
        if argv:
            return 0 if reset_admin(db) else 1
        create_first_admin(db)
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

#!/usr/bin/env python3
"""Create the first administrator, or (--reset) recover the 'admin' account.

Without arguments this does nothing once any user exists: install.sh runs it on every
install and upgrade, and an upgrade must never touch passwords, 2FA or disabled accounts.
The password comes from standard input (install.sh generates it and shows it once) or, on a
terminal, from a prompt. This script never prints it.
"""
import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault('DATABASE_URL', 'sqlite:////var/lib/depl0y/db/depl0y.db')

from app.core.database import SessionLocal, init_db  # noqa: E402 - needs the path and DATABASE_URL above
from app.core.security import get_password_hash  # noqa: E402
from app.models import User, UserRole  # noqa: E402

UNCHANGED = "Existing users kept; no password was changed."


MIN_LENGTH = 12


def _read_password() -> str:
    """The new password, from a prompt or the first line of standard input. Empty if unusable."""
    if sys.stdin.isatty():
        password = getpass.getpass(f"New password for admin (at least {MIN_LENGTH} characters): ")
        if password != getpass.getpass("Repeat it: "):
            print("The passwords differ.", file=sys.stderr)
            return ""
    else:
        password = sys.stdin.readline().rstrip("\r\n")
    if len(password) < MIN_LENGTH or len(password.encode()) > 72:
        print(f"Give a password of {MIN_LENGTH} to 72 characters.", file=sys.stderr)
        return ""
    return password


def create_first_admin(db) -> bool:
    """Create 'admin' in an empty database; an existing user means nothing to do. False if it failed."""
    if db.query(User.id).first() is not None:
        print(UNCHANGED)
        return True
    password = _read_password()
    if not password:
        return False
    db.add(User(username="admin", email="admin@localhost", hashed_password=get_password_hash(password),
                role=UserRole.ADMIN, is_active=True, totp_enabled=False, totp_secret=None))
    db.commit()
    print("Created the administrator account.")
    return True


def reset_admin(db) -> bool:
    """New password for 'admin', 2FA off, existing sessions ended. Only on request."""
    user = db.query(User).filter(User.username == "admin").first()
    if user is None:
        print("There is no user named 'admin'; nothing was changed.")
        return False
    password = _read_password()
    if not password:
        return False
    user.hashed_password = get_password_hash(password)
    user.totp_enabled = False
    user.totp_secret = None
    user.is_active = True
    user.token_version = (user.token_version or 0) + 1
    db.commit()
    print("The administrator password was reset and 2FA is off for this account.")
    return True


def main(argv) -> int:
    if argv not in ([], ["--reset"]):
        print("usage: create_admin.py [--reset]", file=sys.stderr)
        return 2
    # install.sh runs this before the backend has ever started: the tables may not exist yet
    init_db()
    db = SessionLocal()
    try:
        done = reset_admin(db) if argv else create_first_admin(db)
        return 0 if done else 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

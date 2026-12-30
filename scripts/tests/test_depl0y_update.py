"""Tests for the database backup/restore and nginx steps of scripts/depl0y-update.

The updater must run as root against /opt/depl0y, so it is never run here. Instead the
"testable functions" block is cut out of the script and sourced into a bash shell with
as_user/log/install/nginx/systemctl stubbed, and pointed at throwaway files in a temp dir.

    python3 -m unittest discover -s scripts/tests -p 'test_depl0y_update*.py'
"""
import os
import re
import sqlite3
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "depl0y-update"

STUBS = r'''
set -euo pipefail
log() { echo "LOG: $*"; }
as_user() { shift; "$@"; }
install() {  # drop -o/-g so it works without root
    local args=()
    while [ $# -gt 0 ]; do
        case "$1" in -o|-g) shift 2 ;; *) args+=("$1"); shift ;; esac
    done
    command install "${args[@]}"
}
nginx() { [ "${NGINX_T_OK:-1}" = 1 ]; }
systemctl() { echo "systemctl $*" >> "$CALLS"; }
'''


def functions_block():
    text = SCRIPT.read_text()
    m = re.search(r"^# BEGIN testable functions.*?^# END testable functions", text, re.S | re.M)
    assert m, "markers missing from depl0y-update"
    return m.group(0)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.calls = self.dir / "calls"
        self.calls.touch()
        (self.dir / "state").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def bash(self, body, env=None, check=True):
        script = STUBS + functions_block() + "\n" + body + "\n"
        e = dict(os.environ, CALLS=str(self.calls), STATE_DIR=str(self.dir / "state"))
        e.update(env or {})
        r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=e)
        if check and r.returncode != 0:
            self.fail(f"bash failed ({r.returncode}):\n{r.stdout}\n{r.stderr}")
        return r


class DatabaseTests(Base):
    def crash_after(self, path, sql):
        """Run statements in a process that exits without closing, leaving its -wal file behind."""
        code = (
            "import os, sqlite3, sys\n"
            "db = sqlite3.connect(sys.argv[1])\n"
            "db.execute('PRAGMA wal_autocheckpoint=0')\n"
            "db.executescript(sys.argv[2])\n"
            "os._exit(0)\n"
        )
        subprocess.run(["python3", "-c", code, path, sql], check=True)
        self.assertTrue(os.path.getsize(path + "-wal") > 0)

    def test_backup_includes_wal_and_restore_reverts_migration(self):
        live = str(self.dir / "depl0y.db")
        bak = str(self.dir / "backup" / "depl0y.db")
        os.mkdir(self.dir / "backup")
        db = sqlite3.connect(live)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE system_settings (key TEXT PRIMARY KEY, value TEXT)")
        db.execute("INSERT INTO system_settings VALUES ('app_version', '1.0.0')")
        db.commit()
        db.close()
        os.chmod(live, 0o640)
        # The newest row exists only in the -wal file when the backup is taken.
        self.crash_after(live, "INSERT INTO system_settings VALUES ('wal_only', 'yes');")

        self.bash(f'db_backup "{live}" "{bak}" depl0y')
        copy = sqlite3.connect(bak)
        self.assertEqual(copy.execute("SELECT value FROM system_settings WHERE key='wal_only'").fetchone(), ("yes",))
        self.assertEqual(copy.execute("PRAGMA journal_mode").fetchone()[0], "delete")
        copy.close()
        self.assertFalse(os.path.exists(bak + "-wal"))

        # The "new version" migrates the schema and dies, leaving the migration in a stale -wal.
        self.crash_after(live, """
            ALTER TABLE system_settings ADD COLUMN description TEXT;
            CREATE TABLE new_feature (id INTEGER);
            INSERT INTO system_settings VALUES ('migrated', 'yes', 'x');
            INSERT INTO new_feature VALUES (1);
        """)
        ino = os.stat(live).st_ino

        self.bash(f'db_restore "{bak}" "{live}" depl0y 640 {os.getgid()}')
        out = sqlite3.connect(live)
        cols = [r[1] for r in out.execute("PRAGMA table_info(system_settings)")]
        self.assertEqual(cols, ["key", "value"])
        tables = {r[0] for r in out.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertEqual(tables, {"system_settings"})
        rows = dict(out.execute("SELECT key, value FROM system_settings"))
        self.assertEqual(rows, {"app_version": "1.0.0", "wal_only": "yes"})
        self.assertEqual(out.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        out.close()
        self.assertEqual(stat.S_IMODE(os.stat(live).st_mode), 0o640)
        self.assertEqual(os.stat(live).st_ino, ino)  # restored in place

    def test_restore_replaces_unreadable_live_file(self):
        live = str(self.dir / "depl0y.db")
        bak = str(self.dir / "bak.db")
        db = sqlite3.connect(live)
        db.execute("CREATE TABLE t (x)")
        db.execute("INSERT INTO t VALUES (42)")
        db.commit()
        db.close()
        self.bash(f'db_backup "{live}" "{bak}" depl0y')
        Path(live).write_bytes(b"not a database" * 100)
        Path(live + "-wal").write_bytes(b"stale")
        os.chmod(live, 0o600)
        self.bash(f'db_restore "{bak}" "{live}" depl0y 640 {os.getgid()}')
        self.assertFalse(os.path.exists(live + "-wal"))
        self.assertEqual(sqlite3.connect(live).execute("SELECT x FROM t").fetchall(), [(42,)])
        self.assertEqual(stat.S_IMODE(os.stat(live).st_mode), 0o640)

    def test_backup_fails_on_missing_database_directory(self):
        r = self.bash(f'db_backup "{self.dir}/nope/x.db" "{self.dir}/out.db" depl0y', check=False)
        self.assertNotEqual(r.returncode, 0)


class NginxTests(Base):
    def setUp(self):
        super().setUp()
        self.ngx = self.dir / "nginx"
        (self.ngx / "sites-available").mkdir(parents=True)
        (self.ngx / "sites-enabled").mkdir()
        self.release = self.dir / "nginx-depl0y.conf"
        self.release.write_text("server { new }\n")

    def run_update(self, ok=True):
        return self.bash(f'update_nginx "{self.release}" "{self.ngx}"', env={"NGINX_T_OK": "1" if ok else "0"})

    def legacy_layout(self):
        (self.ngx / "sites-available/depl0y").write_text("server { legacy }\n")
        os.symlink(self.ngx / "sites-available/depl0y", self.ngx / "sites-enabled/depl0y")

    def test_switches_legacy_install(self):
        self.legacy_layout()
        self.run_update()
        en = self.ngx / "sites-enabled/depl0y.conf"
        self.assertEqual(en.read_text(), "server { new }\n")
        self.assertFalse(os.path.lexists(self.ngx / "sites-enabled/depl0y"))
        self.assertTrue((self.ngx / "sites-available/depl0y").exists())
        self.assertIn("reload nginx", self.calls.read_text())

    def test_reverts_everything_when_nginx_t_fails(self):
        self.legacy_layout()
        (self.ngx / "sites-available/depl0y.conf").write_text("server { old conf }\n")
        self.run_update(ok=False)
        self.assertEqual((self.ngx / "sites-available/depl0y.conf").read_text(), "server { old conf }\n")
        self.assertFalse(os.path.lexists(self.ngx / "sites-enabled/depl0y.conf"))
        self.assertEqual(os.readlink(self.ngx / "sites-enabled/depl0y"), str(self.ngx / "sites-available/depl0y"))
        self.assertNotIn("reload", self.calls.read_text())

    def test_new_file_removed_on_failure_when_absent_before(self):
        self.legacy_layout()
        self.run_update(ok=False)
        self.assertFalse(os.path.exists(self.ngx / "sites-available/depl0y.conf"))

    def test_updates_current_layout_without_touching_links(self):
        avail = self.ngx / "sites-available/depl0y.conf"
        avail.write_text("server { old }\n")
        os.symlink(avail, self.ngx / "sites-enabled/depl0y.conf")
        self.run_update()
        self.assertEqual(avail.read_text(), "server { new }\n")
        self.assertIn("reload nginx", self.calls.read_text())

    def test_no_change_no_reload(self):
        avail = self.ngx / "sites-available/depl0y.conf"
        avail.write_text("server { new }\n")
        os.symlink(avail, self.ngx / "sites-enabled/depl0y.conf")
        self.run_update()
        self.assertEqual(self.calls.read_text(), "")

    TLS = "server {\n    listen 443 ssl;\n    ssl_certificate /etc/x.pem;\n}\n"

    def test_tls_site_is_kept(self):
        """2.2.145 and earlier replaced it, which switched the panel back to plain http."""
        avail = self.ngx / "sites-available/depl0y.conf"
        avail.write_text(self.TLS)
        os.symlink(avail, self.ngx / "sites-enabled/depl0y.conf")
        for _ in range(2):
            r = self.run_update()
            self.assertEqual(avail.read_text(), self.TLS)
            self.assertIn("is kept", r.stdout)
        self.assertEqual((self.ngx / "sites-available/depl0y.conf.new").read_text(), "server { new }\n")
        self.assertEqual(self.calls.read_text(), "")

    def test_any_change_since_the_last_shipped_version_is_kept(self):
        avail = self.ngx / "sites-available/depl0y.conf"
        avail.write_text("server { old }\n")
        os.symlink(avail, self.ngx / "sites-enabled/depl0y.conf")
        self.run_update()                                      # records what was shipped
        self.release.write_text("server { newer }\n")
        self.run_update()
        self.assertEqual(avail.read_text(), "server { newer }\n", "an untouched file is still updated")
        avail.write_text("server { newer; allow 192.0.2.0/24; deny all; }\n")
        self.release.write_text("server { newest }\n")
        self.run_update()
        self.assertIn("deny all", avail.read_text())

    def test_custom_site_left_alone(self):
        (self.ngx / "sites-available/custom").write_text("x")
        os.symlink(self.ngx / "sites-available/custom", self.ngx / "sites-enabled/depl0y")
        r = self.run_update()
        self.assertTrue(os.path.islink(self.ngx / "sites-enabled/depl0y"))
        self.assertFalse(os.path.lexists(self.ngx / "sites-enabled/depl0y.conf"))
        self.assertIn("not enabled", r.stdout)



UNIT = """[Unit]
Description=Depl0y Backend API

[Service]
Type=simple
User=depl0y
ExecStart=/opt/depl0y/backend/venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000

[Install]
WantedBy=multi-user.target
"""


class UnitHardeningTests(Base):
    """migrate_unit adds PrivateTmp=true to existing installs' service units (new
    installs get it from install.sh); a failed update restores the previous unit."""

    def unit(self, text):
        path = self.dir / "depl0y-backend.service"
        path.write_text(text)
        return path

    def test_adds_private_tmp_to_the_service_section(self):
        path = self.unit(UNIT)
        r = self.bash(f'unit_hardening_missing "{path}" && echo MISSING; unit_add_hardening "{path}"; '
                      f'unit_hardening_missing "{path}" || echo DONE')
        self.assertEqual(r.stdout.split(), ["MISSING", "DONE"])
        lines = path.read_text().splitlines()
        self.assertEqual(lines[lines.index("[Service]") + 1], "PrivateTmp=true")
        self.assertEqual(path.read_text().count("PrivateTmp"), 1)
        self.assertLess(lines.index("PrivateTmp=true"), lines.index("[Install]"))

    def test_idempotent_and_respects_an_explicit_setting(self):
        for setting in ("PrivateTmp=true", "PrivateTmp=false"):
            text = UNIT.replace("Type=simple", f"Type=simple\n{setting}")
            path = self.unit(text)
            r = self.bash(f'unit_hardening_missing "{path}" && echo MISSING; unit_add_hardening "{path}"')
            self.assertEqual(r.stdout.strip(), "")
            self.assertEqual(path.read_text(), text)

    def test_install_sh_units_already_have_it(self):
        install = (SCRIPT.parent.parent / "install.sh").read_text()
        unit = re.search(r"cat > /etc/systemd/system/depl0y-backend.service << SVCEOF\n(.*?)\nSVCEOF", install, re.S)
        self.assertIsNotNone(unit)
        path = self.unit(unit.group(1))
        r = self.bash(f'unit_hardening_missing "{path}" && echo MISSING || echo PRESENT')
        self.assertEqual(r.stdout.strip(), "PRESENT")


if __name__ == "__main__":
    unittest.main()

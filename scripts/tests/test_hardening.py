"""Security properties of the installer, nginx site, container files and documentation.

install.sh needs root and a throwaway machine, so it is not run here: single steps are cut out
and run with stubs, and the rest is checked in the text.

    python3 -m unittest scripts/tests/test_hardening.py
"""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def read(name):
    return (ROOT / name).read_text()


def code(name):
    return "\n".join(line for line in read(name).splitlines() if not line.lstrip().startswith("#"))


class Installer(unittest.TestCase):
    def setUp(self):
        self.code = code("install.sh")

    def test_no_password_on_a_command_line_and_no_unverified_ssh(self):
        for name in ("install.sh", "scripts/setup.sh", "scripts/upgrade.sh", "uninstall.sh"):
            self.assertNotRegex(code(name), r"sshpass\s+-p", name)
            self.assertNotRegex(code(name), r"StrictHostKeyChecking=(no|accept-new)", name)

    def test_nothing_changes_before_the_release_is_verified(self):
        verified = self.code.index('tar -xzf "$WORK/depl0y-latest.tar.gz"')
        for step in ("systemctl stop depl0y-backend", "Backing up to", 'cp -R "$SRC/backend"'):
            self.assertGreater(self.code.index(step), verified, step)
        self.assertLess(self.code.index("Backing up to"), self.code.index('cp -R "$SRC/backend"'))

    def test_root_runs_nothing_the_service_user_can_change(self):
        for line in self.code.splitlines():
            if "venv/bin/" in line and not re.match(r"(Environment|ExecStart)=", line):
                self.assertRegex(line, r"sudo -u depl0y|run_as depl0y", line)
        self.assertNotRegex(self.code, r"python3 -c '(import secrets|from cryptography)")
        self.assertNotIn("bash /opt/depl0y", self.code)
        self.assertNotRegex(self.code, r"chmod -R \d+ /(opt|var)")

    def _key_guard(self, database, env_text, extra=""):
        text = read("install.sh")
        start = text.index("DB_FILE=/var/lib/depl0y/db/depl0y.db")
        block = text[start:text.index("# run_as USER CMD", start)]
        with tempfile.TemporaryDirectory() as tmp:
            db, env = Path(tmp, "depl0y.db"), Path(tmp, "config.env")
            if database:
                db.write_text("data")
            if env_text is not None:
                env.write_text(env_text)
            block = block.replace("/var/lib/depl0y/db/depl0y.db", str(db))
            script = f'set -e\nUPGRADE_MODE=false\nENV_FILE="{env}"\n{extra}\n{block}\necho "GO ${{KEYS_VALID:-false}} $EXISTING_ENCRYPTION"'
            return subprocess.run(["bash", "-c", script], capture_output=True, text=True)

    def test_a_database_is_never_separated_from_its_key(self):
        key = "A" * 43 + "="
        have_cryptography = subprocess.run(["python3", "-I", "-c", "import cryptography"], capture_output=True).returncode == 0
        if have_cryptography:
            r = self._key_guard(True, f"SECRET_KEY=s\nENCRYPTION_KEY={key}\n")
            self.assertEqual((r.returncode, r.stdout.strip()), (0, f"GO true {key}"), r.stderr)
        for env_text in (None, "SECRET_KEY=s\n", "ENCRYPTION_KEY=broken\n"):
            r = self._key_guard(True, env_text)
            self.assertEqual(r.returncode, 1, env_text)
            self.assertIn("Nothing was changed", r.stderr)
        self.assertEqual(self._key_guard(True, None, "DEPL0Y_NEW_KEYS=yes").returncode, 0)
        self.assertEqual(self._key_guard(False, None).returncode, 0, "a new install")

    def test_data_directories_are_closed_to_other_accounts(self):
        self.assertRegex(self.code, r"for dir in /var/lib/depl0y /var/log/depl0y; do\s+install -d -m 0750")
        self.assertIn("chmod o-rwx /var/lib/depl0y /var/log/depl0y", code("scripts/depl0y-update"))


class Nginx(unittest.TestCase):
    def test_only_upload_routes_accept_large_requests(self):
        site = read("nginx-depl0y.conf")
        self.assertEqual(re.findall(r"client_max_body_size (\S+);", site), ["20m", "10G"])
        uploads = re.compile(re.search(r"location ~ (\S+\$) \{\s+client_max_body_size 10G", site).group(1))
        for path in ("isos/", "isos", "vm-import/upload", "pve-node/1/nodes/pve/storage/local/upload"):
            self.assertRegex(f"/api/v1/{path}", uploads)
        for path in ("auth/login", "isos/download", "vm-import/x/deploy", "vms/", "pve-node/1/nodes/pve/storage/a/b/upload"):
            self.assertNotRegex(f"/api/v1/{path}", uploads)

    @unittest.skipUnless(shutil.which("nginx") or Path("/usr/sbin/nginx").exists(), "nginx is not installed")
    def test_sites_are_valid(self):
        nginx = shutil.which("nginx") or "/usr/sbin/nginx"
        for name in ("nginx-depl0y.conf", "nginx/depl0y.conf"):
            with tempfile.TemporaryDirectory() as tmp:
                site = re.sub(r"(access|error)_log /\S+;", f"\\1_log {tmp}/log;", read(name))
                site = re.sub(r"listen 80\b", "listen 127.0.0.1:18080", site).replace("backend:8000", "127.0.0.1:8000")
                temp = "".join(f"{m}_temp_path {tmp}/{m};" for m in ("client_body", "proxy", "fastcgi", "uwsgi", "scgi"))
                Path(tmp, "n.conf").write_text(f"pid {tmp}/pid; error_log {tmp}/log; events {{}}\nhttp {{ {temp}\n{site}\n}}\n")
                r = subprocess.run([nginx, "-t", "-c", f"{tmp}/n.conf"], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, f"{name}: {r.stderr}")


class Containers(unittest.TestCase):
    def test_compose_has_no_default_secrets_or_open_database(self):
        text = code("docker-compose.yml")
        self.assertNotIn(":-change_me", text)
        self.assertNotIn(":-generate", text)
        self.assertNotIn("3306:3306", text)
        self.assertNotIn("8000:8000", text)
        self.assertNotIn("--reload", text)
        for secret in ("MYSQL_ROOT_PASSWORD", "MYSQL_PASSWORD", "SECRET_KEY", "ENCRYPTION_KEY"):
            self.assertRegex(text, r"\$\{" + secret + r":\?")

    def test_backend_image_does_not_run_as_root(self):
        users = re.findall(r"(?m)^USER (\S+)", read("backend/Dockerfile"))
        self.assertTrue(users and users[-1] not in ("root", "0"))

    def test_env_file_is_private(self):
        self.assertIn("install -m 0600 .env.example .env", code("scripts/setup.sh"))


class Documentation(unittest.TestCase):
    def test_no_root_command_runs_a_file_others_can_replace(self):
        """/tmp is writable by everyone and /opt/depl0y by the service user."""
        files = subprocess.run(["git", "ls-files", "*.md", "backend/app/*.py", "frontend/src/*", "scripts/*.sh"], cwd=ROOT,
                               capture_output=True, text=True, check=True).stdout.split()
        for name in files:
            if name in ("CHANGELOG.md",) or not (ROOT / name).is_file():
                continue
            self.assertNotRegex(read(name), r"sudo (-\S+ )*(bash |sh )?(/tmp/|/opt/depl0y/scripts/)", name)
            self.assertNotRegex(read(name), r"(?i)StrictHostKeyChecking[= ](no|accept-new)\b", name)


if __name__ == "__main__":
    unittest.main()

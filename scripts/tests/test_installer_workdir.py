"""install.sh downloads, verifies and unpacks the release in a private directory.

It runs as root and later executes scripts from the unpacked release. With fixed
names in the shared /tmp (2.2.131 and earlier used /tmp/depl0y-install, removed
and then re-created with `mkdir -p`), another local user could create that
directory first and change the verified files before root ran them. These static
checks keep every download and extraction path inside a `mktemp -d` directory.

    python3 -m pytest -q scripts/tests/test_installer_workdir.py
"""
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "install.sh"


class InstallerWorkdir(unittest.TestCase):
    def setUp(self):
        self.text = SCRIPT.read_text()
        self.code = "\n".join(l for l in self.text.splitlines() if not l.lstrip().startswith("#"))

    def test_no_fixed_tmp_paths(self):
        fixed = [m.group(0) for m in re.finditer(r"/tmp/[A-Za-z0-9_.-]+", self.code)
                 if not m.group(0).startswith("/tmp/depl0y-install.XXXX")]
        self.assertEqual(fixed, [], "install.sh must not use fixed paths in /tmp")
        self.assertNotRegex(self.code, r"(?m)^\s*cd /tmp\s*$")

    def test_workdir_is_mktemp_and_cleaned_up(self):
        self.assertRegex(self.code, r'WORK=\$\(mktemp -d /tmp/depl0y-install\.X{6,}\)')
        self.assertRegex(self.code, r"""trap 'rm -rf "\$WORK"' EXIT""")
        work = self.code.index('WORK=$(mktemp -d')
        for step in ('curl -fsSL "$RELEASE_BASE/depl0y.tar.gz"', 'tar -xzf "$WORK/depl0y-latest.tar.gz"'):
            self.assertGreater(self.code.index(step), work, step)

    def test_extraction_dir_is_created_fresh(self):
        # `mkdir` (not `mkdir -p`) fails if the path somehow exists already.
        self.assertIn('SRC="$WORK/src"\nmkdir "$SRC"\n', self.code)

    def test_scripts_run_as_root_come_from_the_private_dir(self):
        self.assertIn('bash "$SRC/scripts/install-updater.sh"', self.code)

    def test_mktemp_template_creates_a_private_directory(self):
        # The template the installer uses yields a fresh 0700 directory.
        with tempfile.TemporaryDirectory() as base:
            out = subprocess.run(["mktemp", "-d", f"{base}/depl0y-install.XXXXXXXX"],
                                 capture_output=True, text=True, check=True).stdout.strip()
            self.assertEqual(Path(out).stat().st_mode & 0o777, 0o700)

    def test_shell_syntax(self):
        subprocess.run(["bash", "-n", str(SCRIPT)], check=True)

    def test_source_builds_require_the_lockfile(self):
        builds = re.findall(r'cd "\$SRC/frontend"\n\s*([^\n]+)\n\s*npm run build', self.code)
        self.assertEqual(builds, ["npm ci --include=dev --ignore-scripts"] * 2)
        self.assertNotRegex(self.code, r"(?m)^\s*npm (?:install|i)\b")

    def test_container_setup_requires_local_tools(self):
        path = SCRIPT.parent / "scripts" / "setup.sh"
        subprocess.run(["bash", "-n", str(path)], check=True)
        setup = path.read_text()
        self.assertNotRegex(setup, r"\b(?:curl|wget)\b|releases/latest")
        probe = setup.split("# Check local container tools\n", 1)[1].split("# Generate secrets", 1)[0]
        with tempfile.TemporaryDirectory() as empty:
            for commands, expected in [
                ("", None),
                ("docker() { return 1; }", None),
                ("docker() { return 0; }", "docker compose"),
                ("docker() { return 1; }; docker-compose() { return 0; }", "docker-compose"),
            ]:
                shell = f'PATH={empty}\n{commands}\n{probe}\necho "${{compose[*]}}"'
                result = subprocess.run(["bash", "-ec", shell], capture_output=True, text=True)
                if expected is None:
                    self.assertNotEqual(result.returncode, 0)
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.strip().splitlines()[-1], expected)

    def test_admin_data_is_not_interpolated_into_python(self):
        setup = (SCRIPT.parent / "scripts" / "setup.sh").read_text()
        program = setup.split("admin_script=$(cat <<'PYTHON'\n", 1)[1].split("\nPYTHON", 1)[0]
        compile(program, "<admin setup>", "exec")
        self.assertNotIn("$ADMIN_", program)
        self.assertIn(r"sys.stdin.buffer.read().decode('utf-8').split('\0')", program)
        send = setup.split("\nPYTHON\n)\n", 1)[1].split("unset ADMIN_PASSWORD", 1)[0]
        self.assertIn('exec -T backend python3 -c "$admin_script"', send)
        values = ["admin' name", "user@example.test", 'spaces " \\ $ and é']
        harness = """
compose=(capture)
capture() { [[ "$#" == 6 && "$6" == "constant" ]] || exit 1; cat; }
admin_script=constant
ADMIN_USER=$1 ADMIN_EMAIL=$2 ADMIN_PASSWORD=$3
"""
        result = subprocess.run(["bash", "-ec", harness + send, "test", *values], capture_output=True, check=True)
        self.assertEqual(result.stdout, "\0".join(values).encode())


class ScannerBuild(unittest.TestCase):
    def setUp(self):
        self.recipe = (SCRIPT.parent / ".oss-scanner" / "Dockerfile").read_text()

    def test_only_hash_locked_python_install(self):
        commands = re.findall(r"\bpip(?:3)? install\b[^&\n]*", self.recipe)
        self.assertEqual([c.removesuffix("\\").strip() for c in commands],
                         ["pip install --require-hashes -r backend/requirements.txt"])
        self.assertIn("/opt/venv/bin/pip check", self.recipe)

    def test_frontend_skips_dependency_lifecycle_scripts(self):
        self.assertIn("npm ci --ignore-scripts --no-audit --no-fund && npm run build", self.recipe)


if __name__ == "__main__":
    unittest.main()

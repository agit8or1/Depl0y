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


if __name__ == "__main__":
    unittest.main()

"""uninstall.sh: /tmp cleanup removes only Depl0y's own old files.

2.2.132 and earlier ran `rm -rf /tmp/depl0y*` as root, deleting anything any user had
named that way. The loop now removes a fixed list of names older versions used, only
when root or the depl0y user owns them, and never through a symlink.

The loop is cut out of uninstall.sh and run against a temporary directory in place of
/tmp, with `stat` stubbed to report each file's owner.

    python3 -m pytest -q scripts/tests/test_uninstall_tmp_cleanup.py
"""
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

UNINSTALL = Path(__file__).resolve().parents[2] / "uninstall.sh"


def cleanup_loop():
    text = UNINSTALL.read_text()
    m = re.search(r"^for tmp_path in .*?^done$", text, re.S | re.M)
    assert m, "cleanup loop missing from uninstall.sh"
    return m.group(0)


class UninstallTmpCleanup(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def run_loop(self, owners):
        stub = 'stat() { local f="${!#}"; cat "$f.owner" 2>/dev/null || echo nobody; }\n'
        for path, owner in owners.items():
            (self.tmp / f"{path}.owner").write_text(owner)
        script = stub + cleanup_loop().replace("/tmp/", f"{self.tmp}/")
        r = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_removes_only_listed_names_owned_by_root_or_depl0y(self):
        (self.tmp / "depl0y-install").mkdir()
        (self.tmp / "depl0y-install" / "x").write_text("x")
        (self.tmp / "depl0y-latest.tar.gz").write_text("x")
        (self.tmp / "depl0y-update").mkdir()          # same name, but another user's
        (self.tmp / "depl0y-notes").write_text("x")   # matches the old wildcard, not the list
        out = self.run_loop({"depl0y-install": "root", "depl0y-latest.tar.gz": "depl0y",
                             "depl0y-update": "mallory", "depl0y-notes": "root"})
        self.assertFalse((self.tmp / "depl0y-install").exists())
        self.assertFalse((self.tmp / "depl0y-latest.tar.gz").exists())
        self.assertTrue((self.tmp / "depl0y-update").exists())
        self.assertTrue((self.tmp / "depl0y-notes").exists())
        self.assertIn("Skipping", out)

    def test_never_follows_a_symlink(self):
        victim = self.tmp / "victim"
        victim.mkdir()
        (victim / "keep").write_text("x")
        (self.tmp / "depl0y-imports").symlink_to(victim)
        self.run_loop({"depl0y-imports": "root"})
        self.assertTrue((victim / "keep").exists())
        self.assertTrue((self.tmp / "depl0y-imports").is_symlink())


if __name__ == "__main__":
    unittest.main()

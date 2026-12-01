"""OS detection in install.sh: Ubuntu and Debian (12, 13) are accepted, everything else refused.

install.sh must run as root and changes the system, so it is never run here. The
"# Detect OS" block is cut out of the script, pointed at a fake os-release file in a temp
dir, and run with bash. Static checks make sure the refusal happens before any package
step and that the package steps are plain apt-get ones that work on both distributions.

    python3 -m pytest -q scripts/tests/test_installer_os.py
    python3 -m unittest discover -s scripts/tests -p 'test_installer_os.py'
"""
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "install.sh"

OS_RELEASES = {
    "debian12": 'PRETTY_NAME="Debian GNU/Linux 12 (bookworm)"\nNAME="Debian GNU/Linux"\n'
                'VERSION_ID="12"\nVERSION="12 (bookworm)"\nVERSION_CODENAME=bookworm\nID=debian\n',
    "debian13": 'PRETTY_NAME="Debian GNU/Linux 13 (trixie)"\nNAME="Debian GNU/Linux"\n'
                'VERSION_ID="13"\nVERSION="13 (trixie)"\nVERSION_CODENAME=trixie\nID=debian\n',
    "ubuntu2404": 'PRETTY_NAME="Ubuntu 24.04.1 LTS"\nNAME="Ubuntu"\nVERSION_ID="24.04"\n'
                  'VERSION_CODENAME=noble\nID=ubuntu\nID_LIKE=debian\n',
    "ubuntu2204": 'NAME="Ubuntu"\nVERSION_ID="22.04"\nID=ubuntu\nID_LIKE=debian\n',
    # Refused: derivatives and other families (ID_LIKE is not enough).
    "mint": 'NAME="Linux Mint"\nVERSION_ID="22"\nID=linuxmint\nID_LIKE="ubuntu debian"\n',
    "raspbian": 'NAME="Raspbian GNU/Linux"\nVERSION_ID="12"\nID=raspbian\nID_LIKE=debian\n',
    "rocky": 'NAME="Rocky Linux"\nVERSION_ID="9.4"\nID="rocky"\nID_LIKE="rhel centos fedora"\n',
    "fedora": 'NAME="Fedora Linux"\nVERSION_ID=40\nID=fedora\n',
    "alpine": 'NAME="Alpine Linux"\nID=alpine\nVERSION_ID=3.20.0\n',
    "arch": 'NAME="Arch Linux"\nID=arch\n',
    "no_id": 'NAME="Mystery"\n',
}
ACCEPTED = {"debian12": ("debian", "12"), "debian13": ("debian", "13"),
            "ubuntu2404": ("ubuntu", "24.04"), "ubuntu2204": ("ubuntu", "22.04")}


def detect_block():
    text = SCRIPT.read_text()
    # From "# Detect OS" through the end of the Ubuntu/Debian check (the second `fi`).
    m = re.search(r"^# Detect OS\n.*?^fi\n.*?^fi\n", text, re.S | re.M)
    assert m, "OS detection block not found in install.sh"
    block = m.group(0)
    assert "only supports Ubuntu and Debian" in block, "block boundaries moved"
    assert block.count("/etc/os-release") == 2, "unexpected os-release handling"
    return text, m.start(), m.end(), block


def run_detection(os_release_text):
    """Run the detection block against a fake os-release (None = file missing)."""
    _, _, _, block = detect_block()
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "os-release"
        if os_release_text is not None:
            path.write_text(os_release_text)
        script = "set -e\n" + block.replace("/etc/os-release", str(path)) + 'echo "RESULT=$OS|$VER"\n'
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30,
                              env={"PATH": "/usr/bin:/bin"})


class DetectionTests(unittest.TestCase):
    def test_accepted_releases(self):
        for key, (os_id, ver) in ACCEPTED.items():
            with self.subTest(key):
                r = run_detection(OS_RELEASES[key])
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn(f"Detected OS: {os_id} {ver}", r.stdout)
                self.assertIn(f"RESULT={os_id}|{ver}", r.stdout)

    def test_refused_releases(self):
        for key in sorted(set(OS_RELEASES) - set(ACCEPTED)):
            with self.subTest(key):
                r = run_detection(OS_RELEASES[key])
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("only supports Ubuntu and Debian", r.stdout)
                self.assertNotIn("RESULT=", r.stdout)

    def test_missing_os_release(self):
        r = run_detection(None)
        self.assertEqual(r.returncode, 1)
        self.assertIn("Cannot detect OS", r.stdout)


class StructureTests(unittest.TestCase):
    def test_detection_runs_before_any_package_step(self):
        text, _, end, _ = detect_block()
        first_apt = text.index("apt-get")
        self.assertLess(end, first_apt, "packages could be installed before the OS is checked")

    def test_root_check_precedes_detection(self):
        text, start, _, _ = detect_block()
        self.assertLess(text.index('if [ "$EUID" -ne 0 ]'), start)

    def test_only_generic_apt_steps(self):
        text = SCRIPT.read_text()
        code = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
        for pattern in (r"add-apt-repository", r"\bppa:", r"\bsnap\s+install", r"\byum\b", r"\bdnf\b",
                        r"\bzypper\b", r"\bpacman\b", r"\bapk\s+add", r"archive\.ubuntu\.com",
                        r"/etc/apt/sources\.list", r"\blsb_release\b", r"VERSION_CODENAME",
                        r"\bdo-release-upgrade\b", r"\bubuntu-[a-z]"):
            with self.subTest(pattern):
                self.assertIsNone(re.search(pattern, code), f"distro-specific step: {pattern}")
        # Every package-manager invocation is apt-get update / install.
        calls = list(re.finditer(r"^\s*(?:sudo\s+)?apt(?:-get)?\s+(\S+)", code, re.M))
        self.assertTrue(calls, "no apt-get steps found")
        for m in calls:
            with self.subTest(m.group(0)):
                self.assertIn(m.group(1), {"update", "install"}, m.group(0))
        # ...and the script never branches on which of the two it is.
        self.assertEqual(len(re.findall(r'"\$OS"', code)), 2, "OS-specific branches appeared")

    def test_script_parses(self):
        r = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()

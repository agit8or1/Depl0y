"""Weekly audit reporting: check records, the combined report and OSV summaries.

The point of these scripts is that nothing reads as PASS unless a check actually
ran and said so. These tests pin that down.

    python3 -m pytest -q scripts/tests/test_quality_reporting.py
"""
import importlib.util
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

QUALITY = Path(__file__).resolve().parents[1] / "quality"


def load(name):
    spec = importlib.util.spec_from_file_location(f"quality_{name}", QUALITY / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


record = load("record")
weekly = load("weekly_report")
osv = load("osv_summary")


class WeeklyReport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def rec(self, check, status, summary="s"):
        with redirect_stdout(StringIO()):
            record.main([check, status, summary, "--dir", str(self.dir), "--tool", f"{check}-tool=1.0"])

    def statuses(self, results, expected):
        rep = weekly.build(self.dir, results, expected, {})
        return {c["check"]: c["status"] for c in rep["checks"]}

    def test_recorded_status_is_used(self):
        self.rec("lint", "PASS")
        self.rec("deps", "WARNING")
        self.assertEqual(self.statuses({"lint": "success", "deps": "success"}, ["lint", "deps"]),
                         {"lint": "PASS", "deps": "WARNING"})

    def test_missing_records_are_never_pass(self):
        got = self.statuses({"a": "failure", "b": "cancelled", "c": "skipped", "d": "success"},
                            ["a", "b", "c", "d", "e"])
        self.assertEqual(got, {"a": "FAIL", "b": "NOT RUN", "c": "NOT RUN", "d": "UNAVAILABLE",
                               "e": "UNAVAILABLE"})

    def test_job_failure_overrides_a_recorded_pass(self):
        self.rec("tests", "PASS")
        self.assertEqual(self.statuses({"tests": "failure"}, ["tests"]), {"tests": "FAIL"})

    def test_job_prefix_maps_several_checks_to_one_job(self):
        self.rec("osv-lockfiles", "PASS")
        got = self.statuses({"sources": "failure"}, ["sources:osv-lockfiles", "sources:gitleaks"])
        self.assertEqual(got, {"osv-lockfiles": "FAIL", "gitleaks": "FAIL"})

    def test_exit_status_and_report_file(self):
        self.rec("lint", "PASS")
        out = self.dir / "report.json"
        with redirect_stdout(StringIO()) as buf:
            code = weekly.main(["--status-dir", str(self.dir), "--expected", "lint",
                                "--results", json.dumps({"lint": {"result": "success"}}),
                                "--version", "9.9.9", "--out", str(out)])
        self.assertEqual(code, 0)
        rep = json.loads(out.read_text())
        self.assertEqual(rep["version"], "9.9.9")
        self.assertEqual(rep["tools"], {"lint-tool": "1.0"})
        self.assertIn("| lint | **PASS** |", buf.getvalue())
        with redirect_stdout(StringIO()):
            self.assertEqual(weekly.main(["--status-dir", str(self.dir), "--expected", "lint,missing"]), 1)

    def test_record_rejects_unknown_status(self):
        with self.assertRaises(SystemExit):
            record.main(["lint", "OK", "s", "--dir", str(self.dir)])


def _report(severity, fixed, ecosystem="PyPI", affected=None):
    events = [{"introduced": "0"}] + ([{"fixed": "2.0"}] if fixed else [])
    if affected is None:
        affected = [{"package": {"name": "pkg", "ecosystem": ecosystem},
                     "ranges": [{"type": "ECOSYSTEM", "events": events}]}]
    return {"results": [{"source": {}, "packages": [{
        "package": {"name": "pkg", "version": "1.0", "ecosystem": ecosystem},
        "groups": [{"ids": ["GHSA-1"], "max_severity": severity}],
        "vulnerabilities": [{"id": "GHSA-1", "affected": affected}],
    }]}]}


def _entry(name, ecosystem, fixed):
    events = [{"introduced": "0"}] + ([{"fixed": "9.9"}] if fixed else [])
    return {"package": {"name": name, "ecosystem": ecosystem}, "ranges": [{"type": "ECOSYSTEM", "events": events}]}


class OsvSummary(unittest.TestCase):
    def run_summary(self, report, code):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump(report, fh)
        with redirect_stdout(StringIO()) as buf:
            rc = osv.main([fh.name, str(code)])
        Path(fh.name).unlink()
        return buf.getvalue().splitlines()[0], rc

    def test_states(self):
        self.assertEqual(self.run_summary({"results": []}, 0), ("PASS", 0))
        self.assertEqual(self.run_summary(_report("9.8", True), 1), ("FAIL", 1))
        self.assertEqual(self.run_summary(_report("9.8", False), 1), ("WARNING", 0))
        self.assertEqual(self.run_summary(_report("5.0", True), 1), ("WARNING", 0))
        self.assertEqual(self.run_summary(_report("", True), 1), ("WARNING", 0))

    def test_fix_counts_only_for_the_scanned_release_and_package(self):
        # A Debian CVE fixed in Debian 12 and 14, or in another package, but not
        # in the image's own Debian 13 package, has no fix this image can install.
        unfixed_here = [_entry("pkg", "Debian:12", True), _entry("pkg", "Debian:13", False),
                        _entry("pkg", "Debian:14", True), _entry("other", "Debian:13", True)]
        self.assertEqual(self.run_summary(_report("9.8", False, "Debian:13", unfixed_here), 1), ("WARNING", 0))
        fixed_here = unfixed_here + [_entry("pkg", "Debian:13", True)]
        self.assertEqual(self.run_summary(_report("9.8", False, "Debian:13", fixed_here), 1), ("FAIL", 1))

    def test_incomplete_scans_are_unavailable(self):
        self.assertEqual(self.run_summary({"results": []}, 127), ("UNAVAILABLE", 2))
        self.assertEqual(self.run_summary({"results": []}, 1), ("UNAVAILABLE", 2))  # "found" but nothing parsed


if __name__ == "__main__":
    unittest.main()

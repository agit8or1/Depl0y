"""scripts/security/audit_report.py keeps "vulnerable" and "scanner failed" apart."""
import importlib.util
import json
import pathlib

SCRIPT = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "security" / "audit_report.py"
spec = importlib.util.spec_from_file_location("audit_report", SCRIPT)
audit_report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit_report)


def _run(tmp_path, tool, report, code="1"):
    path = tmp_path / "r.json"
    if report is not None:
        path.write_text(report if isinstance(report, str) else json.dumps(report))
    return audit_report.main(["x", tool, str(path), code])


def _pip(*vulns):
    return {"dependencies": [{"name": "pkg", "version": "1.0", "vulns": list(vulns)}]}


def test_clean_scan_passes(tmp_path):
    assert _run(tmp_path, "pip", {"dependencies": [{"name": "pkg", "version": "1.0", "vulns": []}]}, "0") == 0
    assert _run(tmp_path, "npm", {"vulnerabilities": {}, "metadata": {}}, "0") == 0


def test_vulnerability_fails_with_1(tmp_path, capsys):
    assert _run(tmp_path, "pip", _pip({"id": "PYSEC-1", "aliases": [], "fix_versions": ["1.1"]})) == 1
    assert "VULNERABLE  PYSEC-1" in capsys.readouterr().out
    npm = {"vulnerabilities": {"x": {"via": [{"url": "https://github.com/advisories/GHSA-a", "range": "<2",
                                              "severity": "high", "title": "t"}], "fixAvailable": True}},
           "metadata": {}}
    assert _run(tmp_path, "npm", npm) == 1


def test_scanner_failure_is_2_not_a_finding(tmp_path, capsys):
    assert _run(tmp_path, "pip", None) == 2
    assert _run(tmp_path, "pip", "not json") == 2
    assert _run(tmp_path, "npm", {"error": {"code": "ENOTFOUND", "summary": "registry unreachable"}}) == 2
    assert "SCANNER FAILURE" in capsys.readouterr().out


def test_allowlisted_advisory_is_accepted_until_review_date(tmp_path, monkeypatch):
    allow = tmp_path / "allow.json"
    monkeypatch.setattr(audit_report, "ALLOWLIST", allow)
    vuln = {"id": "PYSEC-9", "aliases": ["CVE-9"], "fix_versions": []}
    allow.write_text(json.dumps([{"id": "CVE-9", "reason": "mitigated", "review_by": "2999-01-01"}]))
    assert _run(tmp_path, "pip", _pip(vuln, vuln)) == 0
    allow.write_text(json.dumps([{"id": "CVE-9", "reason": "mitigated", "review_by": "2000-01-01"}]))
    assert _run(tmp_path, "pip", _pip(vuln)) == 1


def test_repo_allowlist_entries_have_reason_and_review_date():
    for e in json.loads((SCRIPT.parent / "audit-allowlist.json").read_text()):
        assert e["id"] and e["reason"] and len(e["review_by"]) == 10


def test_incomplete_scans_are_failures_never_clean(tmp_path, capsys):
    clean_pkg = {"name": "pkg", "version": "1.0", "vulns": []}
    # Nothing scanned at all.
    assert _run(tmp_path, "pip", {"dependencies": []}, "0") == 2
    # A package pip-audit could not check.
    skipped = {"name": "local", "skip_reason": "not on PyPI"}
    assert _run(tmp_path, "pip", {"dependencies": [clean_pkg, skipped]}, "0") == 2
    # Fewer packages scanned than the lockfile pins.
    path = tmp_path / "r.json"
    path.write_text(json.dumps({"dependencies": [clean_pkg]}))
    assert audit_report.main(["x", "pip", str(path), "0", "--expect", "97"]) == 2
    assert audit_report.main(["x", "pip", str(path), "0", "--expect", "1"]) == 0
    # Scanner crashed after writing a partial, finding-free report.
    assert _run(tmp_path, "pip", {"dependencies": [clean_pkg]}, "1") == 2
    # npm: an empty object is not a clean report.
    assert _run(tmp_path, "npm", {}, "0") == 2
    out = capsys.readouterr().out
    assert "SCANNER FAILURE" in out and "RESULT: scan completed" in out


def test_lock_pins_covers_every_entry_without_duplicate_names(tmp_path):
    spec2 = importlib.util.spec_from_file_location("lock_pins", SCRIPT.parent / "lock_pins.py")
    lock_pins = importlib.util.module_from_spec(spec2)
    spec2.loader.exec_module(lock_pins)
    lock = tmp_path / "requirements.txt"
    lock.write_text(
        "# header\n"
        "a==1.0 \\\n    --hash=sha256:00\n    # via -r requirements.in\n"
        "dep==1.3.1 ; python_full_version < '3.12' \\\n    --hash=sha256:11\n"
        "dep==3.0.1 ; python_full_version >= '3.12' \\\n    --hash=sha256:22\n"
        "uvicorn[standard]==0.34.3 \\\n    --hash=sha256:33\n")
    assert lock_pins.main(["x", str(lock), str(tmp_path / "out")]) == 0
    files = sorted((tmp_path / "out").glob("pins-*.txt"))
    pins = [line for f in files for line in f.read_text().split()]
    assert sorted(pins) == ["a==1.0", "dep==1.3.1", "dep==3.0.1", "uvicorn==0.34.3"]
    for f in files:
        names = [p.split("==")[0] for p in f.read_text().split()]
        assert len(names) == len(set(names))
    # A range or bare name is not a lock: refuse rather than audit a guess.
    lock.write_text("a>=1.0\n")
    assert lock_pins.main(["x", str(lock), str(tmp_path / "bad")]) == 2


def test_repo_lockfile_is_fully_hash_pinned():
    lock = SCRIPT.parents[2] / "backend" / "requirements.txt"
    entries = [l for l in lock.read_text().splitlines() if l and l[0] not in "# \t-"]
    assert len(entries) > 50
    for line in entries:
        assert "==" in line and line.rstrip().endswith("\\"), f"unhashed or unpinned: {line}"

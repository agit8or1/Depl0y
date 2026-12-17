#!/usr/bin/env python3
"""Turn JUnit results and a coverage report into one weekly-audit check record.

    python3 scripts/quality/test_status.py backend --junit junit.xml \
        --coverage coverage.json --kind pytest
    python3 scripts/quality/test_status.py frontend --junit junit.xml \
        --coverage coverage/coverage-summary.json --kind vitest

Prints the record (status, then a markdown summary) and writes it with
scripts/quality/record.py conventions to status/<check>.json.

Status:
  FAIL         any test failed or errored, or line coverage fell more than
               TOLERANCE points below its baseline (scripts/quality/coverage-baseline.json)
  WARNING      tests pass but coverage is below the current target
  PASS         tests pass and coverage meets the target
  UNAVAILABLE  results or coverage missing or unreadable (never a pass)

The targets are progressive (docs/TESTING.md): the baseline ratchets coverage so it
cannot drop, and the target is the next step up.
"""
from __future__ import annotations

import argparse
import json
import sys
# Reviewed (B405, B314): parses only the JUnit files this workflow's own test runs just wrote.
import xml.etree.ElementTree as ET  # nosec B405
from pathlib import Path

BASELINES = Path(__file__).with_name("coverage-baseline.json")
TOLERANCE = 1.0  # percentage points: run-to-run noise from timing-dependent branches


def junit_counts(paths: list[str]) -> dict | None:
    totals = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    found = False
    for p in paths:
        try:
            root = ET.parse(p).getroot()  # noqa: S314  # nosec B314
        except (OSError, ET.ParseError):
            return None
        suites = [root] if root.tag == "testsuite" else root.iter("testsuite")
        for s in suites:
            found = True
            for k in totals:
                totals[k] += int(s.get(k, 0) or 0)
    if not found:
        return None
    totals["passed"] = totals["tests"] - totals["failures"] - totals["errors"] - totals["skipped"]
    return totals


def line_coverage(path: str, kind: str) -> float | None:
    try:
        data = json.loads(Path(path).read_text())
        if kind == "pytest":
            return round(float(data["totals"]["percent_covered"]), 2)
        return round(float(data["total"]["lines"]["pct"]), 2)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def decide(counts: dict | None, cov: float | None, baseline: dict) -> tuple[str, str]:
    if counts is None or cov is None:
        return "UNAVAILABLE", "test results or coverage report missing or unreadable"
    summary = (f"{counts['passed']} passed, {counts['failures'] + counts['errors']} failed, "
               f"{counts['skipped']} skipped; line coverage {cov:.2f}%")
    base, target = baseline.get("line_coverage"), baseline.get("target")
    if counts["failures"] or counts["errors"]:
        return "FAIL", summary
    if counts["tests"] == 0:
        return "UNAVAILABLE", "no tests ran"
    if base is not None and cov < base - TOLERANCE:
        return "FAIL", f"{summary} (below the {base:.2f}% baseline)"
    if target is not None and cov < target:
        return "WARNING", f"{summary} (target {target:.0f}%, baseline {base:.2f}%)"
    return "PASS", summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("check", choices=["backend", "frontend"])
    ap.add_argument("--junit", action="append", required=True)
    ap.add_argument("--coverage", required=True)
    ap.add_argument("--kind", choices=["pytest", "vitest"], required=True)
    ap.add_argument("--dir", default="status")
    ap.add_argument("--tool", action="append", default=[])
    args = ap.parse_args(argv)

    baseline = json.loads(BASELINES.read_text()).get(args.check, {})
    counts = junit_counts(args.junit)
    cov = line_coverage(args.coverage, args.kind)
    status, summary = decide(counts, cov, baseline)
    record = {
        "check": f"{args.check}-tests",
        "status": status,
        "summary": summary,
        "tools": dict(t.split("=", 1) for t in args.tool),
        "details": {**(counts or {}), "line_coverage": cov,
                    "baseline": baseline.get("line_coverage"), "target": baseline.get("target")},
    }
    out = Path(args.dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{record['check']}.json").write_text(json.dumps(record, indent=2) + "\n")
    print(status)
    print(summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())

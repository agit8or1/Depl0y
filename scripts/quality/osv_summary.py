#!/usr/bin/env python3
"""Summarise an OSV-Scanner JSON report and decide the check status.

    osv-scanner scan image depl0y-backend:ci --format json > osv.json; code=$?
    python3 scripts/quality/osv_summary.py osv.json "$code" --label backend-image

Exit codes of osv-scanner: 0 no vulnerabilities, 1 vulnerabilities found,
anything else (or unreadable output) means the scan did not complete.

Status (printed as the first line, then a markdown table):
  FAIL         a high or critical advisory (CVSS >= 7.0) with a fixed version
               available: actionable now (update the package or rebuild the image)
  WARNING      other findings: lower severity, or no fix published yet
  PASS         nothing found
  UNAVAILABLE  the scan did not complete; never treated as clean
"""
from __future__ import annotations

import argparse
import json
import sys

HIGH = 7.0


def _fixed(vuln: dict, package: dict) -> bool:
    """A fixed version exists for this package in this ecosystem.

    An advisory lists every distribution release and package it affects (for a
    Debian CVE: Debian:11, Debian:12, Debian:13, ...). Only the entry for the
    scanned package's own ecosystem says whether a fix exists for it; a fix in
    another release is not one this image can install.
    """
    for aff in vuln.get("affected", []):
        target = aff.get("package") or {}
        if target and (target.get("name") != package.get("name")
                       or target.get("ecosystem") != package.get("ecosystem")):
            continue
        for rng in aff.get("ranges", []):
            if rng.get("type") in ("ECOSYSTEM", "SEMVER") and any("fixed" in e for e in rng.get("events", [])):
                return True
    return False


def _severity(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def summarise(report: dict) -> list[dict]:
    rows = []
    for result in report.get("results", []):
        for pkg in result.get("packages", []):
            vulns = {v["id"]: v for v in pkg.get("vulnerabilities", [])}
            for group in pkg.get("groups", []):
                ids = group.get("ids", [])
                rows.append({
                    "package": pkg["package"].get("name"),
                    "version": pkg["package"].get("version"),
                    "ecosystem": pkg["package"].get("ecosystem"),
                    "ids": ids,
                    "severity": _severity(group.get("max_severity")),
                    "fix_available": any(_fixed(vulns[i], pkg["package"]) for i in ids if i in vulns),
                })
    return rows


def status_for(rows: list[dict]) -> str:
    if not rows:
        return "PASS"
    if any(r["fix_available"] and (r["severity"] or 0) >= HIGH for r in rows):
        return "FAIL"
    return "WARNING"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("report")
    ap.add_argument("exit_code", type=int)
    ap.add_argument("--label", default="scan")
    ap.add_argument("--json", help="write the summary here")
    args = ap.parse_args(argv)

    rows: list[dict] | None = None
    if args.exit_code in (0, 1):
        try:
            with open(args.report) as fh:
                rows = summarise(json.load(fh))
        except (OSError, json.JSONDecodeError, KeyError):
            rows = None
    if rows is None or (args.exit_code == 1 and not rows):
        status, rows = "UNAVAILABLE", []
    else:
        status = status_for(rows)

    actionable = sum(1 for r in rows if r["fix_available"] and (r["severity"] or 0) >= HIGH)
    print(status)
    print(f"{args.label}: {len(rows)} advisories, {actionable} high/critical with a fix available")
    if rows:
        print("\n| Package | Version | Advisory | CVSS | Fix available |\n|---|---|---|---|---|")
        for r in sorted(rows, key=lambda r: (-(r["severity"] or 0), r["package"] or ""))[:50]:
            sev = "—" if r["severity"] is None else f"{r['severity']:.1f}"
            print(f"| {r['package']} | {r['version']} | {', '.join(r['ids'][:3])} | {sev} | "
                  f"{'yes' if r['fix_available'] else 'no'} |")
    if args.json:
        with open(args.json, "w") as fh:
            json.dump({"label": args.label, "status": status, "advisories": rows,
                       "actionable": actionable}, fh, indent=2)
    if status in ("PASS", "WARNING"):
        return 0
    return 1 if status == "FAIL" else 2


if __name__ == "__main__":
    sys.exit(main())

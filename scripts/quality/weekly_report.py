#!/usr/bin/env python3
"""Combine the weekly audit's check records into one report.

    python3 scripts/quality/weekly_report.py --status-dir status \
        --results '<json of {job: result}>' --expected check1,check2,... \
        --out audit-report.json >> "$GITHUB_STEP_SUMMARY"

Each job records its check with scripts/quality/record.py. --results carries the
GitHub job results (success, failure, cancelled, skipped) so that a job that
failed before writing its record, or never ran, is still reported correctly:

  - a record exists               -> its own status (a job failure overrides PASS to FAIL)
  - no record, job failed         -> FAIL
  - no record, job cancelled/skipped -> NOT RUN
  - no record otherwise           -> UNAVAILABLE

Nothing is ever reported as PASS without a record saying so. Exit status is 1
when any check is FAIL, NOT RUN or UNAVAILABLE, so the report job itself fails.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ORDER = ("FAIL", "UNAVAILABLE", "NOT RUN", "WARNING", "PASS", "NOT APPLICABLE")


def resolve(check: str, record: dict | None, result: str | None) -> dict:
    if record is not None:
        status = record.get("status", "UNAVAILABLE")
        if result == "failure" and status in ("PASS", "WARNING", "NOT APPLICABLE"):
            status = "FAIL"
            record = dict(record, summary=f"{record.get('summary', '')} (job failed after recording)")
        return dict(record, status=status)
    if result == "failure":
        status, why = "FAIL", "the job failed before recording a result"
    elif result in ("cancelled", "skipped"):
        status, why = "NOT RUN", f"the job was {result}"
    else:
        status, why = "UNAVAILABLE", "no result was recorded"
    return {"check": check, "status": status, "summary": why, "tools": {}, "details": {}}


def build(status_dir: Path, results: dict, expected: list[str], meta: dict) -> dict:
    records = {}
    if status_dir.is_dir():
        for f in sorted(status_dir.rglob("*.json")):
            try:
                rec = json.loads(f.read_text())
                records[rec["check"]] = rec
            except (json.JSONDecodeError, KeyError):
                continue
    checks = []
    for entry in expected:  # "job:check", or just "check" when the job has the same name
        job, _, check = entry.rpartition(":")
        job = job or check
        checks.append(resolve(check, records.pop(check, None), results.get(job)))
    # Recorded but not expected: still reported.
    checks.extend(resolve(rec["check"], rec, None) for rec in records.values())
    tools = {}
    for c in checks:
        tools.update(c.get("tools") or {})
    counts = {s: sum(1 for c in checks if c["status"] == s) for s in ORDER}
    return {**meta, "checks": checks, "tools": dict(sorted(tools.items())), "counts": counts}


def markdown(report: dict) -> str:
    lines = [
        f"## Weekly security and quality audit: {report['repository']} {report['version']}",
        "",
        f"Commit `{report['commit'][:12]}` · {report['generated_at']} · "
        + " · ".join(f"{n} {s}" for s, n in report["counts"].items() if n),
        "",
        "| Check | Status | Summary |",
        "|---|---|---|",
    ]
    lines.extend(f"| {c['check']} | **{c['status']}** | {c['summary']} |" for c in report["checks"])
    if report["tools"]:
        lines += ["", "<details><summary>Tool versions</summary>", "",
                  "| Tool | Version |", "|---|---|"]
        lines += [f"| {t} | {v} |" for t, v in report["tools"].items()]
        lines += ["", "</details>"]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--status-dir", default="status")
    ap.add_argument("--results", default="{}", help="JSON object of job name -> result")
    ap.add_argument("--expected", required=True, help="comma-separated [job:]check names")
    ap.add_argument("--version", default="unknown")
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    results = {k: (v or {}).get("result") if isinstance(v, dict) else v
               for k, v in json.loads(args.results).items()}
    meta = {
        "repository": os.environ.get("GITHUB_REPOSITORY", "unknown"),
        "version": args.version,
        "commit": os.environ.get("GITHUB_SHA", "unknown"),
        "run_url": (f"{os.environ.get('GITHUB_SERVER_URL', '')}/{os.environ.get('GITHUB_REPOSITORY', '')}"
                    f"/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    report = build(Path(args.status_dir), results, [c for c in args.expected.split(",") if c], meta)
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2) + "\n")
    print(markdown(report))
    bad = report["counts"]["FAIL"] + report["counts"]["UNAVAILABLE"] + report["counts"]["NOT RUN"]
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Record the outcome of one audit check for scripts/quality/weekly_report.py.

    python3 scripts/quality/record.py <check> <STATUS> "<summary>" \
        [--tool name=version ...] [--detail key=value ...] [--dir status]

Writes <dir>/<check>.json. STATUS is one of PASS, FAIL, WARNING, NOT RUN,
NOT APPLICABLE, UNAVAILABLE. Each workflow job records its own check; the
report job collects them, and a job that left no record is UNAVAILABLE.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

STATES = ("PASS", "FAIL", "WARNING", "NOT RUN", "NOT APPLICABLE", "UNAVAILABLE")


def _pairs(items: list[str], what: str) -> dict:
    out = {}
    for item in items:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise SystemExit(f"--{what} expects key=value, got {item!r}")
        out[key] = value
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("check")
    ap.add_argument("status", choices=STATES)
    ap.add_argument("summary")
    ap.add_argument("--tool", action="append", default=[])
    ap.add_argument("--detail", action="append", default=[])
    ap.add_argument("--dir", default="status")
    args = ap.parse_args(argv)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", args.check):
        raise SystemExit("check names are lowercase words joined by hyphens")
    record = {
        "check": args.check,
        "status": args.status,
        "summary": args.summary,
        "tools": _pairs(args.tool, "tool"),
        "details": _pairs(args.detail, "detail"),
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    out = Path(args.dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{args.check}.json").write_text(json.dumps(record, indent=2) + "\n")
    print(f"{args.check}: {args.status} - {args.summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

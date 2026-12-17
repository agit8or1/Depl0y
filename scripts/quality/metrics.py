#!/usr/bin/env python3
"""Code-quality debt metrics with a ratchet against a committed baseline.

    python3 scripts/quality/metrics.py                       # measure, print markdown
    python3 scripts/quality/metrics.py --check               # fail if any metric grew
    python3 scripts/quality/metrics.py --write-baseline      # accept current values
    python3 scripts/quality/metrics.py --json out.json       # also write the results

Existing debt is recorded in scripts/quality/baseline.json and reported, not
enforced; --check fails only when a metric is above its baseline, so new code
cannot add to it. Lower a baseline whenever the debt shrinks (--write-baseline
after a cleanup). Raising one needs a reason in the pull request.

Tools come from scripts/quality/requirements.txt (ruff, bandit, radon). A tool
that cannot run makes its metrics UNAVAILABLE and the exit status 2: a scan
that did not happen is never reported as passing.

Exit status: 0 all PASS, 1 a metric grew (FAIL), 2 a tool was unavailable.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASELINE = Path(__file__).with_name("baseline.json")

# Production Python: the backend application and the operational scripts.
PY_TARGETS = ["backend/app", "scripts"]
PY_EXCLUDE = ["backend/tests", "scripts/tests", ".claude"]

# Ruff rule families tracked as debt (not enforced as zero; see ruff.toml for the
# enforced set). Each maps a metric name to ruff --select codes, optionally with
# "|"-separated --ignore codes after them.
RUFF_DEBT = {
    # Likely bugs and design problems. B008 (a call in a parameter default) is how
    # FastAPI declares dependencies (Depends, Query, Body), so it is not debt here.
    "ruff_bugbear": "B|B008",
    "ruff_security": "S",                # flake8-bandit patterns
    "ruff_async_blocking": "ASYNC",      # blocking calls inside async code
    "ruff_performance": "PERF",          # performance anti-patterns
    "ruff_complexity_c901": "C901",      # cyclomatic complexity above 10
    "ruff_long_functions": "PLR0915",    # functions with too many statements
}

COMPLEX_CC = 20          # radon cyclomatic complexity above which a function counts
LARGE_PY_LINES = 1500    # Python modules longer than this count as oversized
LARGE_VUE_LINES = 2000   # Vue single-file components longer than this count


def _tool(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    local = Path(sys.executable).with_name(name)
    return str(local) if local.exists() else None


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=900)


def ruff_metrics() -> dict:
    exe = _tool("ruff")
    out = {}
    for name, spec in RUFF_DEBT.items():
        if not exe:
            out[name] = None
            continue
        select, _, ignore = spec.partition("|")
        p = _run([exe, "check", *PY_TARGETS, "--isolated", "--select", select, "--exit-zero",
                  *(["--ignore", ignore] if ignore else []),
                  "--output-format", "json", *sum((["--extend-exclude", e] for e in PY_EXCLUDE), [])])
        try:
            out[name] = len(json.loads(p.stdout or "null"))
        except (json.JSONDecodeError, TypeError):
            out[name] = None
    return out


def bandit_metrics() -> dict:
    exe = _tool("bandit")
    if not exe:
        return {"bandit_low": None, "bandit_medium_high": None}
    p = _run([exe, "-r", *PY_TARGETS, "-x", ",".join(PY_EXCLUDE), "-f", "json", "-q"])
    try:
        data = json.loads(p.stdout)
    except json.JSONDecodeError:
        return {"bandit_low": None, "bandit_medium_high": None}
    if data.get("errors"):
        return {"bandit_low": None, "bandit_medium_high": None}
    low = sum(1 for r in data["results"] if r["issue_severity"] == "LOW")
    rest = sum(1 for r in data["results"] if r["issue_severity"] != "LOW")
    return {"bandit_low": low, "bandit_medium_high": rest}


def radon_metrics() -> dict:
    exe = _tool("radon")
    if not exe:
        return {"complex_functions": None, "max_cyclomatic_complexity": None}
    p = _run([exe, "cc", "-j", *PY_TARGETS, "-e", ",".join(f"{e}/*" for e in PY_EXCLUDE)])
    try:
        data = json.loads(p.stdout)
    except json.JSONDecodeError:
        return {"complex_functions": None, "max_cyclomatic_complexity": None}
    scores = [b["complexity"] for blocks in data.values() if isinstance(blocks, list) for b in blocks]
    if not scores:
        return {"complex_functions": None, "max_cyclomatic_complexity": None}
    return {"complex_functions": sum(1 for c in scores if c > COMPLEX_CC),
            "max_cyclomatic_complexity": max(scores)}


def size_metrics() -> dict:
    def lines(path: Path) -> int:
        with open(path, "rb") as fh:
            return sum(1 for _ in fh)

    tracked = _run(["git", "ls-files", "backend/app", "scripts", "frontend/src"]).stdout.split()
    py = [ROOT / f for f in tracked if f.endswith(".py")]
    vue = [ROOT / f for f in tracked if f.endswith(".vue")]
    if not py or not vue:
        return {"large_python_modules": None, "large_vue_components": None}
    return {"large_python_modules": sum(1 for f in py if lines(f) > LARGE_PY_LINES),
            "large_vue_components": sum(1 for f in vue if lines(f) > LARGE_VUE_LINES)}


def measure() -> dict:
    values: dict = {}
    for part in (ruff_metrics, bandit_metrics, radon_metrics, size_metrics):
        values.update(part())
    return values


def compare(values: dict, baseline: dict) -> list[tuple[str, object, object, str]]:
    rows = []
    for name, value in values.items():
        base = baseline.get(name)
        if value is None:
            state = "UNAVAILABLE"
        elif base is None:
            state = "WARNING"   # new metric without a baseline yet
        elif value > base:
            state = "FAIL"
        else:
            state = "PASS"
        rows.append((name, value, base, state))
    return rows


def markdown(rows) -> str:
    out = ["| Metric | Current | Baseline | Status |", "|---|---:|---:|---|"]
    for name, value, base, state in rows:
        out.append(f"| `{name}` | {'—' if value is None else value} | {'—' if base is None else base} | {state} |")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="exit 1 if any metric is above its baseline")
    ap.add_argument("--write-baseline", action="store_true", help="store the current values as the baseline")
    ap.add_argument("--json", help="write the results to this file")
    args = ap.parse_args()

    baseline = json.loads(BASELINE.read_text())["metrics"] if BASELINE.exists() else {}
    values = measure()
    rows = compare(values, baseline)
    print(markdown(rows))

    if args.json:
        Path(args.json).write_text(json.dumps(
            {"metrics": {n: {"value": v, "baseline": b, "status": s} for n, v, b, s in rows}}, indent=2) + "\n")
    unavailable = [r[0] for r in rows if r[3] == "UNAVAILABLE"]
    if args.write_baseline:
        if unavailable:
            print(f"refusing to write a baseline with unavailable metrics: {unavailable}", file=sys.stderr)
            return 2
        BASELINE.write_text(json.dumps({
            "_comment": "Code-quality debt baseline for scripts/quality/metrics.py --check. "
                        "Lower values after cleanups; raising one needs a reason in the PR.",
            "metrics": values}, indent=2) + "\n")
        return 0
    if unavailable:
        print(f"::error title=quality metrics unavailable::{', '.join(unavailable)}", file=sys.stderr)
        return 2
    if args.check and any(r[3] == "FAIL" for r in rows):
        grown = ", ".join(f"{n} {v} > {b}" for n, v, b, s in rows if s == "FAIL")
        print(f"::error title=quality debt increased::{grown}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    sys.exit(main())

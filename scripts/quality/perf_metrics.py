#!/usr/bin/env python3
"""Measure frontend bundle size and backend import (startup) time.

    python3 scripts/quality/perf_metrics.py --dist frontend/dist \
        --python backend-venv/bin/python [--write-baseline] [--dir status]

Bundle: total and gzip size of the built JS and CSS, and the gzip size of the
entry chunk the browser loads first. Startup: the median of five cold imports
of app.main (the FastAPI app with every router), in a fresh interpreter each time.

Compared with scripts/quality/perf-baseline.json: a value more than 10% above its
baseline is a WARNING (shared CI runners are too noisy for a hard failure on
timing; bundle sizes are exact, so investigate any warning there). Missing
inputs make the check UNAVAILABLE.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import statistics
# Reviewed (B404): runs only the current interpreter with a constant argument list.
import subprocess  # nosec B404
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASELINE = Path(__file__).with_name("perf-baseline.json")
GROWTH = 0.10


def bundle(dist: Path) -> dict | None:
    assets = dist / "assets"
    if not assets.is_dir():
        return None
    files = [f for f in assets.iterdir() if f.suffix in (".js", ".css")]
    if not files:
        return None
    gz = {f: len(gzip.compress(f.read_bytes(), 9)) for f in files}
    index = (dist / "index.html").read_text() if (dist / "index.html").exists() else ""
    entry = [f for f in files if f.suffix == ".js" and f"/assets/{f.name}" in index]
    return {
        "bundle_js_kb": round(sum(f.stat().st_size for f in files if f.suffix == ".js") / 1024),
        "bundle_css_kb": round(sum(f.stat().st_size for f in files if f.suffix == ".css") / 1024),
        "bundle_gzip_kb": round(sum(gz.values()) / 1024),
        "entry_js_gzip_kb": round(sum(gz[f] for f in entry) / 1024) if entry else None,
    }


def startup(python: str) -> dict | None:
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "DATABASE_URL": f"sqlite:///{tmp}/perf.db", "LOG_FILE": f"{tmp}/app.log",
               "DEPL0Y_KEY_DIR": f"{tmp}/keys", "DEPL0Y_SSH_KNOWN_HOSTS": f"{tmp}/known_hosts",
               "UPLOAD_DIR": f"{tmp}/state", "PYTHONDONTWRITEBYTECODE": "1"}
        runs = []
        for _ in range(5):
            start = time.perf_counter()
            # Reviewed (B603, S603): constant argv; `python` is this interpreter or the backend venv's.
            p = subprocess.run([python, "-c", "import app.main"], cwd=ROOT / "backend", env=env,  # noqa: S603  # nosec B603
                               capture_output=True, timeout=300)
            if p.returncode != 0:
                return None
            runs.append(time.perf_counter() - start)
    return {"backend_import_ms": round(statistics.median(runs) * 1000)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dist", required=True)
    ap.add_argument("--python", required=True)
    ap.add_argument("--dir", default="status")
    ap.add_argument("--write-baseline", action="store_true")
    args = ap.parse_args(argv)

    b, s = bundle(Path(args.dist)), startup(args.python)
    values = {**(b or {}), **(s or {})}
    if b is None or s is None or any(v is None for v in values.values()):
        status, summary = "UNAVAILABLE", "bundle or startup measurement did not complete"
    else:
        if args.write_baseline:
            BASELINE.write_text(json.dumps({"_comment": "Baseline for scripts/quality/perf_metrics.py; "
                                            "update deliberately with --write-baseline.",
                                            "metrics": values}, indent=2) + "\n")
        base = json.loads(BASELINE.read_text())["metrics"] if BASELINE.exists() else {}
        grown = [f"{k} {v} (baseline {base[k]})" for k, v in values.items()
                 if base.get(k) and v > base[k] * (1 + GROWTH)]
        status = "WARNING" if grown else "PASS"
        summary = ", ".join(f"{k} {v}" for k, v in values.items())
        if grown:
            summary += "; above baseline by >10%: " + ", ".join(grown)
    out = Path(args.dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "performance.json").write_text(json.dumps({
        "check": "performance", "status": status, "summary": summary, "tools": {},
        "details": values}, indent=2) + "\n")
    print(status)
    print(summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())

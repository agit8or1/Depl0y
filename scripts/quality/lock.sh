#!/usr/bin/env bash
# Lock the CI quality tools with hashes.
#
#   scripts/quality/lock.sh          re-lock requirements.txt and coverage.txt
#   scripts/quality/lock.sh --check  fail if either lockfile is out of date
set -euo pipefail

UV_VERSION="0.13.15"
DIR=$(cd "$(dirname "$0")" && pwd)
[ "$(uv --version 2>/dev/null | awk '{print $2}')" = "$UV_VERSION" ] \
    || { echo "needs uv $UV_VERSION (pip install uv==$UV_VERSION)" >&2; exit 2; }

lock() {  # lock <name>: <name>.in -> <name>.txt
    (cd "$DIR" && uv pip compile "$1.in" --python-version 3.12 --generate-hashes \
        --no-strip-extras --quiet -o "$2")
}

if [ "${1:-}" = "--check" ]; then
    tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
    status=0
    for name in requirements coverage; do
        cp "$DIR/$name.txt" "$tmp/$name.txt"
        lock "$name" "$tmp/$name.txt"
        # Ignore the header line that records the output path.
        if ! diff -q <(grep -v '^#' "$DIR/$name.txt") <(grep -v '^#' "$tmp/$name.txt") >/dev/null; then
            echo "scripts/quality/$name.txt is out of date: run scripts/quality/lock.sh" >&2
            status=1
        fi
    done
    exit "$status"
fi
lock requirements requirements.txt
lock coverage coverage.txt

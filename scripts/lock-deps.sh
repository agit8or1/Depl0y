#!/usr/bin/env bash
# Regenerate backend/requirements.txt (hash-pinned lockfile) from backend/requirements.in.
#
#   scripts/lock-deps.sh            re-lock, keeping already-locked versions where still valid
#   scripts/lock-deps.sh --upgrade  re-lock everything to the newest allowed versions
#   scripts/lock-deps.sh --upgrade-package pillow   bump one package
#   scripts/lock-deps.sh --check    fail if requirements.txt is out of date with requirements.in
#
# The lock is "universal": one file whose environment markers are valid on every
# supported Python (>= 3.11) and platform, so installers on Debian 12 (3.11),
# Ubuntu 24.04 (3.12), Debian 13 (3.13) and the python:3.11 container all
# install the same hash-checked set.
set -euo pipefail

UV_VERSION="0.13.15"
ROOT=$(cd "$(dirname "$0")/.." && pwd)
IN="$ROOT/backend/requirements.in"
OUT="$ROOT/backend/requirements.txt"

uv_cmd() {
    if command -v uv >/dev/null 2>&1 && [ "$(uv --version | awk '{print $2}')" = "$UV_VERSION" ]; then
        uv "$@"
    else
        # Pinned so every contributor and CI produce byte-identical lockfiles.
        python3 -m pip install -q --user "uv==$UV_VERSION" >/dev/null 2>&1 \
            || python3 -m pip install -q --user --break-system-packages "uv==$UV_VERSION" >/dev/null
        python3 -m uv "$@"
    fi
}

# Run in a directory holding requirements.in/.txt. The header of the lockfile records
# this exact command (relative paths), which Dependabot reads to re-lock the same way.
compile() {
    local dir=$1; shift
    (cd "$dir" && uv_cmd pip compile requirements.in \
        --universal --python-version 3.11 \
        --generate-hashes --no-strip-extras \
        --quiet -o requirements.txt "$@")
}

if [ "${1:-}" = "--check" ]; then
    tmp=$(mktemp -d)
    trap 'rm -rf "$tmp"' EXIT
    cp "$IN" "$OUT" "$tmp/"
    compile "$tmp"
    if ! diff -u "$OUT" "$tmp/requirements.txt"; then
        echo "::error title=lockfile out of date::backend/requirements.txt does not match backend/requirements.in — run scripts/lock-deps.sh and commit the result." >&2
        exit 1
    fi
    echo "backend/requirements.txt is up to date with backend/requirements.in"
    exit 0
fi

compile "$ROOT/backend" "$@"
echo "Wrote $OUT"

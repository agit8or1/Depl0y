#!/usr/bin/env bash
# Install pinned, checksum-verified release binaries for the CI quality checks.
#
#   scripts/quality/install-tools.sh <dir> gitleaks hadolint osv-scanner
#
# Each binary's sha256 is pinned here and checked before it is installed into
# <dir>, so a changed or substituted release asset fails the job. Checksums were
# taken from each project's published checksum file and verified against the
# downloaded asset on 2026-12-17. To update a tool, change its version and hash
# together. Linux x86_64 only (GitHub's ubuntu runners).
set -euo pipefail

dest=${1:?usage: install-tools.sh <dir> <tool>...}
shift
mkdir -p "$dest"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

fetch() {  # fetch <url> <sha256> <file>
    curl -fsSL --retry 3 --proto '=https' --tlsv1.2 -o "$work/$3" "$1"
    echo "$2  $work/$3" | sha256sum -c --quiet - || { echo "checksum mismatch for $1" >&2; exit 1; }
}

for tool in "$@"; do
    case "$tool" in
        gitleaks)
            v=8.30.1
            fetch "https://github.com/gitleaks/gitleaks/releases/download/v$v/gitleaks_${v}_linux_x64.tar.gz" \
                551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb gitleaks.tar.gz
            tar -xzf "$work/gitleaks.tar.gz" -C "$work" gitleaks
            install -m 0755 "$work/gitleaks" "$dest/gitleaks"
            ;;
        hadolint)
            v=2.16.1
            fetch "https://github.com/hadolint/hadolint/releases/download/v$v/hadolint-linux-x86_64" \
                a61d39d96e6567f80066a978f37374116392ebae7024f1e09130eb1c96402244 hadolint
            install -m 0755 "$work/hadolint" "$dest/hadolint"
            ;;
        osv-scanner)
            v=2.7.1
            fetch "https://github.com/google/osv-scanner/releases/download/v$v/osv-scanner_linux_amd64" \
                fb7dab19a8bd9bbe5c3189f09d4b7ee1820c9553a23bac202648a56efd2f6ee8 osv-scanner
            install -m 0755 "$work/osv-scanner" "$dest/osv-scanner"
            ;;
        *)
            echo "unknown tool: $tool" >&2
            exit 2
            ;;
    esac
    echo "installed $tool $v"
done

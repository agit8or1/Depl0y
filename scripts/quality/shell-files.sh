#!/usr/bin/env bash
# List the repository's tracked shell scripts (by .sh extension or a sh/bash shebang).
set -euo pipefail
cd "$(dirname "$0")/../.."
git ls-files -z | while IFS= read -r -d '' f; do
    case "$f" in
        frontend/*|*.md|*.json|*.svg|*.png|*.vue|*.js|*.mjs|*.py|*.yml|*.yaml|*.toml) continue ;;
        *.sh) printf '%s\n' "$f" ;;
        *)
            [ -f "$f" ] || continue
            first=$(head -c 128 "$f" | head -n1 || true)
            if [[ $first =~ ^\#!.*[/[:space:]](ba)?sh([[:space:]]|$) ]]; then printf '%s\n' "$f"; fi
            ;;
    esac
done
exit 0

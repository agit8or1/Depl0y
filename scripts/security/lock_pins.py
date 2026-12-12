#!/usr/bin/env python3
"""Write every `name==version` pinned in a hash-locked requirements file to audit inputs.

    lock_pins.py backend/requirements.txt OUTDIR

Writes OUTDIR/pins-1.txt, pins-2.txt, ... and prints "<path> <count>" per file.
A universal lock can pin one package at two versions for different Pythons
(e.g. deprecated==1.3.1 for 3.11, 3.0.1 for >=3.12); pip-audit refuses duplicate
names in one file, so each file holds at most one version of each package.

The lockfile is universal: some entries only apply on another Python version or
platform (environment markers), and pip-audit would silently skip those when it
evaluates markers. Stripping markers and hashes lets the audit cover every pin
in the file. Exits 2 if the file has no pins or a requirement is not an exact pin.
"""
import pathlib
import re
import sys

PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?==([^\s;\\]+)")


def pins(text):
    out, bad = [], []
    for line in text.splitlines():
        if not line or line[0] in "# \t-":
            continue
        m = PIN.match(line)
        if m:
            out.append(f"{m.group(1).lower()}=={m.group(3)}")
        else:
            bad.append(line)
    return sorted(set(out)), bad


def main(argv):
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    found, bad = pins(open(argv[1]).read())
    if bad or not found:
        print(f"not an exact-pinned lockfile: {bad[:3] or 'no pins'}", file=sys.stderr)
        return 2
    groups = []
    for pin in found:
        name = pin.split("==")[0]
        for g in groups:
            if name not in g:
                g[name] = pin
                break
        else:
            groups.append({name: pin})
    outdir = pathlib.Path(argv[2])
    outdir.mkdir(parents=True, exist_ok=True)
    for i, g in enumerate(groups, 1):
        path = outdir / f"pins-{i}.txt"
        path.write_text("\n".join(sorted(g.values())) + "\n")
        print(path, len(g))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

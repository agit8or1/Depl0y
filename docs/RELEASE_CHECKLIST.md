# Release checklist

What must be true before a Depl0y release is published, and the steps to publish
it. Releases change every install that updates, so none of these is optional.
Publishing a release or updating a production install needs the maintainer's
authorization.

## Release quality targets

A release is not published while any of these is unmet:

- no unresolved critical vulnerability, and no high-severity one without a
  recorded, approved exception (see [TESTING.md](TESTING.md#exceptions));
- no confirmed exposed credential (gitleaks, GitHub secret scanning);
- every required test passes: backend on Python 3.11, 3.12, 3.13 and 3.15, frontend,
  updater and installer tests;
- every enforced static check passes, with no new unexplained warnings or lint
  findings, and the code-quality debt metrics are at or below their baselines;
- line coverage is not below its baseline, and has not been raised by excluding
  untested production code;
- installation and upgrade paths that the release touches have been tested (the
  updater and installer test suites in CI; a real install or update for changes
  to `install.sh`, `scripts/depl0y-update`, migrations or the sudoers file);
- database migrations apply to an existing database and the updater's backup and
  rollback still restore it.

Progressive targets (coverage, duplication) are tracked in
[TESTING.md](TESTING.md#baselines-and-targets); they do not block a release, but a
release may not move them backwards.

## Before tagging

1. All work is merged to `main` through pull requests, and every required check on
   the `main` commit is green: *Tests and dependency audit*, *Code quality and
   static analysis*, *CodeQL* and *Development status*.
2. The latest *Weekly security and quality audit* has no FAIL, NOT RUN or
   UNAVAILABLE check, or the cause is understood and fixed in this release. Run it
   on demand (Actions → Weekly security and quality audit → Run workflow) if the
   last run is older than the release's changes.
3. Open Dependabot and code-scanning alerts have been triaged against the
   remediation targets in [ENGINEERING_STANDARDS.md](ENGINEERING_STANDARDS.md#9-vulnerability-severity-and-remediation).
4. The version is bumped in `frontend/package.json`, `frontend/package-lock.json`
   and `backend/app/core/config.py`, with a `CHANGELOG.md` entry that names
   security fixes, dependency updates and any new warnings or limitations.
5. `docs/roadmap.json` reflects the release, and `python3 scripts/dev_status.py`
   has been run.
6. Security fixes have regression tests that fail on the previous code, and a
   GitHub security advisory is drafted for anything users need to act on.

## Publishing

1. `scripts/release.sh` (signed with the release key; it refuses to run unless
   `HEAD` is the pushed `main` and the tree is clean).
2. Verify the public assets by downloading them:
   `sha256sum -c SHA256SUMS` and
   `minisign -Vm SHA256SUMS -P <key from minisign.pub>` (trusted comment
   `depl0y vX.Y.Z`).
3. If `install.sh` or `uninstall.sh` changed, refresh the copies served from the
   download site.
4. Publish any drafted security advisory.

## After publishing

1. Update a production install with Settings → System Updates (or
   `sudo depl0y-update apply`) and confirm: signature and checksum verified,
   backup taken, `/health` healthy, the reported version is the new one, and no
   new warnings in the journal.
2. Record the production evidence in `docs/roadmap.json` (signed release, in-app
   updater, and any feature validated by the release).

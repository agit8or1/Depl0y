# Development instructions for Depl0y

These apply to anyone changing this repository, human or AI assistant.

## Engineering, security and code-quality standards

Every change must follow [`docs/ENGINEERING_STANDARDS.md`](docs/ENGINEERING_STANDARDS.md): secure-development
review, CVE and dependency checks, code construction, performance, automated scanning, regression tests,
remediation targets and end-of-task reporting. The rest of this file holds the project-specific requirements
that its section 12 refers to.

## Roadmap and development status

The feature inventory [`docs/roadmap.json`](docs/roadmap.json) is the single source of truth for the roadmap
and every progress figure. The methodology is in [`docs/STATUS_METHODOLOGY.md`](docs/STATUS_METHODOLOGY.md);
follow it exactly.

- Report three separate figures — **development completion**, **testing & validation**, **production
  readiness**. Never combine them into one completion number.
- Grade `implementation` from the code: read the endpoint, service and view. Fully implemented is
  `complete` even if untested or with minor bugs. Substantial 75%, partial 50%, early 25% (stubs, placeholders,
  settings that nothing reads, mocks), not started 0%.
- Grade `validation` only from evidence that exists: `production` (seen on real infrastructure, with a
  `verified` date and the evidence in the note), `automated` (tests in CI), `demo` (mock demo only). Never
  record a test result that did not happen.
- `readiness` is `ready` only for complete features validated in production with no open major defect;
  `limited` when usable with a named limitation.
- Mark later releases, optional enhancements and aspirational ideas `scope: "future"`; they are excluded
  from every percentage. Count each feature once.
- Update a feature's fields in the same commit as the work, run `python3 scripts/dev_status.py`, and commit the
  regenerated files. Product-code commits that do not touch the inventory need a `Roadmap: <item-id>` or
  `Roadmap: none` trailer; `.github/workflows/dev-status.yml` enforces this.
- Never edit `ROADMAP.md`, the README status block, `docs/dev-status*` or `docs/badges/` by hand.

## Other conventions

- Bump the version (`frontend/package.json`, `frontend/package-lock.json`, `backend/app/core/config.py`) and add
  a `CHANGELOG.md` entry with every change pushed to `main`.
- `main` is protected against force pushes and deletion; push normally, never bypass it.
- Pin GitHub Actions to full commit SHAs with the version in a comment, and give workflows the minimum
  permissions they need.
- Tests: `cd backend && python -m pytest -q tests`, `cd frontend && npm test && npm run build`,
  `python3 -m unittest discover -s scripts/tests -p 'test_dev_status.py'`.

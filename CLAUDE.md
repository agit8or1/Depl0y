# Development instructions for Depl0y

These apply to anyone changing this repository, human or AI assistant.

## Engineering, security and code-quality standards

Every change must follow [`docs/ENGINEERING_STANDARDS.md`](docs/ENGINEERING_STANDARDS.md): secure-development
review, CVE and dependency checks, code construction, performance, automated scanning, regression tests,
remediation targets and end-of-task reporting. The rest of this file holds the project-specific requirements
that its section 12 refers to.

## Depl0y-specific security and reliability requirements

Depl0y holds Proxmox, PBS, BMC and VMware credentials and runs commands on hypervisors, nodes and guests,
some of them as root. Before a change is complete, check it against these:

- **Infrastructure credentials.** Stored Fernet-encrypted, never logged, never returned by the API, never put on
  a command line or in a URL. Use `app.core.logsafe` for anything derived from a request or a host.
- **Deployment authorization.** Role checks (viewer, operator, admin) on every route; infrastructure-wide actions
  are admin-only. API keys and console tickets follow the same rules as sessions, including mandatory 2FA.
- **Host isolation.** Non-admins reach only the Proxmox hosts granted to them. `{host_id}`, `{vm_id}` and
  `{node_id}` path parameters are checked centrally in `get_current_user`; anything else that names a host
  (query, body, other ids) must call `ensure_host_access` or `scope_to_hosts`. `tests/test_host_scoping.py`
  sweeps every route.
- **Commands.** Programs start only through `app.services.execution`; text for a shell comes only from its
  `shell("... {name}", name=value)` with a constant template. Never build a command from an f-string, never use
  `shell=True`, never put a password in an argument.
- **Input.** Use the types in `app.core.identifiers` for anything that names a host, node, storage, volume, file or
  address, and `app.core.guest_options` before a request's options reach the Proxmox API. Check a name against what
  Proxmox reports when it selects something there.
- **Files.** Imported disks and archives go through `app.services.disk_image`, downloads from entered addresses through
  `app.services.downloads`. Both limit size and refuse content that points elsewhere.
- **Trust.** Managed hosts' TLS certificates and SSH host keys stay pinned; a changed one is never accepted
  automatically.
- **Secrets at rest.** `app.core.secret_store`; tokens that only need checking are stored as hashes.
- **Ownership.** Delete or change a VM only after checking that Depl0y made it; a VMID or name is not proof.
- **Errors.** `app.core.errors`: no exception text, path or command output in a response.
- **Upgrade reliability, recovery and rollback.** Releases are signed; `install.sh` and `depl0y-update` verify
  before using anything, work in private directories (never fixed names in `/tmp`), back up code and database,
  and roll back on a failed health check. Migrations must apply to existing databases.
- **Private state.** Work files belong under `settings.UPLOAD_DIR` (`/var/lib/depl0y`) with mode 0700, not in
  the shared `/tmp`.

The shared controls, how to use them and what they do not cover are described in
[`docs/security/`](docs/security/secure-development.md). `backend/tests/test_secure_architecture.py` enforces these
rules in CI. If a rule cannot be followed, add the exception to that test and to the table in `docs/TESTING.md` with its
reason, scope, compensating control and review date.

## Quality checks

Every check, its baseline and the recorded exceptions are in [`docs/TESTING.md`](docs/TESTING.md); release
requirements are in [`docs/RELEASE_CHECKLIST.md`](docs/RELEASE_CHECKLIST.md).

- Run before pushing: `ruff check .`, `bandit -r backend/app scripts --ini .bandit -ll -ii`,
  `python3 scripts/quality/metrics.py --check`, `cd frontend && npm run lint:check`, and ShellCheck on changed
  shell scripts (tools: `pip install --require-hashes -r scripts/quality/requirements.txt`).
- New code must not raise any debt metric (`scripts/quality/baseline.json`) or lower coverage
  (`scripts/quality/coverage-baseline.json`). Lower a baseline after a cleanup; never raise one without a
  reason in the PR.
- Suppress a finding only on the line, with the reason on the line above (`# nosec Bxxx`, a ruff per-file
  ignore, an ESLint rule entry), and add it to the exceptions table in `docs/TESTING.md`.
- Security fixes need a regression test that fails on the previous code.
- Never report a scan or test as passing unless it ran and passed.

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
  `python3 -m pytest -q scripts/tests`.

## Security assurance

Follow [MSZ-SDS v1.0](SECURITY-ASSURANCE.md) alongside existing project engineering requirements. Do not weaken security gates or accept findings without documented scope, compensating controls and expiry. Treat AI-generated changes as untrusted until reviewed and tested. Record commit-specific evidence and disclose limitations; never claim independent certification or binary provenance from a source-only scan.

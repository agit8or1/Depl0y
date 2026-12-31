# Testing and quality checks

How Depl0y is tested and checked, what each automated check enforces, how to run
them locally, and where the baselines and exceptions are recorded. The rules these
checks support are in [ENGINEERING_STANDARDS.md](ENGINEERING_STANDARDS.md); the
project-specific ones are in [CLAUDE.md](../CLAUDE.md).

## Automated checks

| Workflow | Runs on | Checks | Fails when |
|---|---|---|---|
| [Tests and dependency audit](../.github/workflows/security.yml) | every PR and push to `main`; audits also daily | backend pytest on Python 3.11, 3.12, 3.13 and 3.15; updater and installer tests; frontend tests and production build; container builds; lockfile matches `requirements.in`; pip-audit (lockfile, declared minimums, installed environment); npm audit; GitHub dependency review on PRs | any test fails; any known vulnerability; a scan does not complete |
| [Code quality and static analysis](../.github/workflows/quality.yml) | every PR and push to `main` | Ruff (`ruff.toml`); Bandit (medium and high severity must be zero); code-quality debt ratchet; ESLint; ShellCheck; Hadolint; actionlint; zizmor; gitleaks on the working tree and full history | any finding in an enforced check; any debt metric above its baseline |
| [CodeQL](../.github/workflows/codeql.yml) | every PR and push to `main`; weekly | Python, JavaScript/Vue and Actions, `security-extended` queries | results appear under Security → Code scanning |
| [Weekly security and quality audit](../.github/workflows/weekly-audit.yml) | weekly and on demand | everything below, combined into one report | any check FAIL, NOT RUN or UNAVAILABLE |
| [Development status](../.github/workflows/dev-status.yml) | every PR and push to `main` | roadmap inventory and generated status files are consistent; `Roadmap:` trailers | see [STATUS_METHODOLOGY.md](STATUS_METHODOLOGY.md) |

GitHub secret scanning with push protection and Dependabot alerts are enabled on the
repository. Dependabot also proposes weekly updates for pip, npm, GitHub Actions,
Docker base images and the CI tool lockfiles.

### The weekly audit

| Check | What it does |
|---|---|
| `backend-tests` | the full backend suite with line coverage (pytest-cov), JUnit results |
| `frontend-tests` | node:test and Vitest with line coverage (`npm run test:coverage`) |
| `lint` | Ruff, Bandit, ShellCheck, Hadolint, actionlint and zizmor over the whole tree |
| `quality-debt` | `scripts/quality/metrics.py --check` against `scripts/quality/baseline.json` |
| `duplication` | duplicated lines across backend, frontend and scripts (jscpd) |
| `secrets` | gitleaks over the full history |
| `osv-lockfiles` | OSV-Scanner over the runtime, build and CI lockfiles |
| `ci-dependencies` | pip-audit of the CI tool lockfiles |
| `outdated` | outdated npm packages (report only; Dependabot proposes the updates) |
| `sbom` | CycloneDX SBOMs of the Python and npm dependencies (artifact `sbom`) |
| `image-backend`, `image-frontend` | OSV-Scanner over the built container images (OS and language packages) |

The OSV checks FAIL on a high or critical advisory (CVSS 7.0 or more) with a fixed
version published for the scanned package in its own ecosystem (for an image, its own
distribution release; a fix in another Debian or Alpine release does not count). Other
findings are a WARNING.
| `performance` | built bundle size and backend startup (import) time |

Each check reports one of these states:

| State | Meaning |
|---|---|
| PASS | the check ran and found nothing that needs action |
| WARNING | the check ran; something should be looked at but does not block (e.g. coverage below the next target, a finding with no fix published yet) |
| FAIL | the check ran and found a problem, or its job failed |
| NOT RUN | the job was cancelled or skipped |
| NOT APPLICABLE | the check does not apply to this run |
| UNAVAILABLE | the check did not produce a result (tool missing, crashed, unreadable output) |

A check is only PASS when it recorded PASS itself. A scan that failed to execute is
never counted as passing. The combined report is in the run summary and in the
`audit-report` artifact (JSON with repository, version, commit, date, tools and
versions, and every check's status and details). Coverage, SBOMs, the full Bandit
report, OSV results and the debt metrics are separate artifacts of the same run.

## Running the checks locally

```bash
# Backend tests (CI runs them on Python 3.11, 3.12, 3.13 and 3.15)
cd backend && python -m pytest -q tests

# Frontend tests, lint and build
cd frontend && npm test && npm run lint:check && npm run build

# Script, updater and installer tests
python3 -m pytest -q scripts/tests

# Static analysis, with the same pinned tools as CI
python3 -m venv /tmp/quality && /tmp/quality/bin/pip install --require-hashes -r scripts/quality/requirements.txt
export PATH=/tmp/quality/bin:$PATH
ruff check .
bandit -r backend/app scripts --ini .bandit -ll -ii -q
python3 scripts/quality/metrics.py --check
shellcheck -S warning $(scripts/quality/shell-files.sh)
actionlint && zizmor --offline .github/workflows

# Binaries (checksum-verified): gitleaks, hadolint, osv-scanner
scripts/quality/install-tools.sh /tmp/quality/bin gitleaks hadolint osv-scanner
gitleaks git . --config .gitleaks.toml --redact
hadolint backend/Dockerfile frontend/Dockerfile .oss-scanner/Dockerfile
osv-scanner scan source -L backend/requirements.txt -L frontend/package-lock.json

# Coverage
cd backend && python -m pytest -q tests --cov=app --cov-report=term
cd frontend && npm run test:coverage
```

The CI tools are pinned with hashes in `scripts/quality/requirements.txt` (and
`coverage.txt`); re-lock them with `scripts/quality/lock.sh` after changing the
`.in` files. The binaries' versions and checksums are in
`scripts/quality/install-tools.sh`.

## Baselines and targets

Existing debt is measured and recorded, and new work must not add to it. Lower a
baseline when debt shrinks; raising one needs a reason in the pull request.

### Code-quality debt (`scripts/quality/baseline.json`)

Enforced on every PR by `metrics.py --check`. Baseline lowered 2026-12-30:

| Metric | Baseline | What it counts |
|---|---:|---|
| `ruff_bugbear` | 506 | likely bugs and design problems (flake8-bugbear; B008, FastAPI's `Depends()` idiom, excluded) |
| `ruff_security` | 175 | flake8-bandit patterns (mostly `try/except: pass` and subprocess calls) |
| `ruff_async_blocking` | 11 | blocking calls inside `async` functions |
| `ruff_performance` | 45 | performance anti-patterns |
| `ruff_complexity_c901` | 114 | functions with cyclomatic complexity above 10 |
| `ruff_long_functions` | 55 | functions with too many statements |
| `bandit_low` | 184 | low-severity Bandit findings |
| `bandit_medium_high` | 0 | medium and high Bandit findings (also enforced directly) |
| `complex_functions` | 78 | functions with radon cyclomatic complexity above 20 |
| `max_cyclomatic_complexity` | 97 | the most complex single function |
| `large_python_modules` | 5 | Python modules over 1,500 lines |
| `large_vue_components` | 25 | Vue components over 2,000 lines |

### Coverage (`scripts/quality/coverage-baseline.json`)

Line coverage measured 2026-12-17. The weekly audit fails if coverage drops more
than one point below the baseline, and warns while it is below the next target.

| Part | Baseline | Next target | Long-term target |
|---|---:|---:|---:|
| Backend (`app/`) | 59.17% | 70% | 80% |
| Frontend (`src/`, every file counted) | 40.88% | 50% | 80% |

Further targets, tracked progressively and never met by excluding untested code
or weakening tests:

- new code: 90% line coverage;
- security-sensitive code (authentication, authorization and host scoping,
  credential storage, TLS and SSH trust, the updater and installer): 95%;
- duplicated lines below 5% (measured 1.55% on 2026-12-17).

### Performance (`scripts/quality/perf-baseline.json`)

Built frontend measured 2026-12-17: 4,404 KB JavaScript and 1,203 KB CSS (1,432 KB
gzip), of which the entry chunk loaded first is 119 KB gzip. The weekly audit warns
when a value grows by more than 10%. Backend startup time is reported each week;
its baseline will be taken from the CI runner, since timings from a developer
machine are not comparable.

## Exceptions

Every suppression has a reason in place, and the list below is reviewed by the
maintainer at each monthly review. Review date for all current entries: 2027-06-17,
unless the entry gives an earlier one.

| Where | What | Why |
|---|---|---|
| `# nosec B601` (execution.py, llm.py, updates.py) | Bandit: paramiko `exec_command` | constant commands, or commands built by `execution.shell()`, which quotes every value; the files and the number of calls are fixed in `test_secure_architecture.py` |
| `ssh_hw.py`, `time_sync.py`, `host_upgrade.py` | `exec_command` outside `execution.py` | constant commands on an open connection, some streamed line by line; counted by the same test. The package names in `host_upgrade.py` are matched against a strict pattern |
| `hazfs.run_on_node` callers (hazfs.py, ceph.py, time_sync.py, host_upgrade.py) | command text built without `shell()` | values are validated by pattern and quoted where they are used; moving them to `shell()` is the next step. The list of files is fixed in the same test |
| `# nosec B310` (firmware_check.py, ip_filter.py, demo scripts) | Bandit: `urlopen` | fixed `https`/`http` URLs or the local demo backend; no user-controlled scheme |
| `# nosec B404`/`B603` (execution.py, disk_convert.py, disk_convert_remote.py; `B404` alone where only `TimeoutExpired` is used) | Bandit: subprocess | fixed programs run from argument lists, never a local shell; the reason is on the line above each one |
| `# nosec B202` (disk_image.py) | Bandit: `tarfile.extractall` | members are limited in number, size and type and must stay inside the folder, plus the `data` filter |
| `# nosec B108` (llm.py, deployment.py) | Bandit: path in `/tmp` or `/var/tmp` | the path is on the LLM VM, with an unpredictable uuid4 name, or a private directory from `mktemp -d` on the node |
| `ruff.toml`: F811 in `backend/tests` | redefinition | pytest fixtures imported into test modules |
| `.hadolint.yaml`: DL3008 | apt version pins | Debian drops superseded versions, so pins break rebuilds; images follow patched base images via Dependabot |
| `frontend/eslint.config.mjs`: two `vue/` naming rules | single-word view names, `<Header>`/`<Line>` | project convention; PascalCase SFC tags always resolve to components |
| `.gitleaks.toml` allowlist | documentation placeholders, integrity hashes | each entry checked against the file contents |
| `dev-status.yml`: zizmor `artipacked` | persisted checkout credentials | that job pushes the regenerated status files to `main` |
| `scripts/security/audit-allowlist.json`: CVE-2026-137940 (Pillow) | dependency audit | no fixed release yet; the flaw is in `ImageMath`, which Depl0y does not use (enforced by `test_dependency_security.py`). The audit fails again after 2027-01-28 |

## ExploitHound

[ExploitHound](https://exploithound.com) is an independent repository scanning
service. It is **not yet configured** for this repository, so none of the
documentation claims it. When it is configured and its results have been seen,
add this sentence to the README's Security & Code Quality section and a link on
the About page:

> Additional repository security analysis is performed using
> [ExploitHound](https://exploithound.com), providing another layer of automated
> vulnerability detection and code review.

Its findings are then correlated with the checks above and tracked like any
other finding, neither accepted nor dismissed automatically.

## Known gaps

- No coverage badge: a live coverage badge needs an external coverage service,
  which is not set up. Coverage is reported in each weekly audit instead.
- No dynamic application security testing or penetration test is part of these
  checks.
- The backend container image runs as root (as it always has) and still contains the
  compilers used to build Python packages, which carry most of its OS advisories
  (almost all without a published fix, so they are WARNING, not FAIL). A multi-stage
  build would remove them. The Debian/Ubuntu install runs the service as the
  unprivileged `depl0y` user.
- Startup time has no baseline yet (see Performance above).

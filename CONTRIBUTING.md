# Contributing to Depl0y

Thank you for your interest in contributing to Depl0y! We welcome contributions from the community.

## Engineering standards

All changes, from humans and AI agents alike, must follow the
[engineering, security and code-quality standards](docs/ENGINEERING_STANDARDS.md). Project-specific rules
are in [`CLAUDE.md`](CLAUDE.md). For anything that runs a command, handles a file, talks to a host or adds a route, read
[secure development](docs/security/secure-development.md) first. CI rejects code that bypasses the shared controls.

Found a vulnerability? Report it privately as described in [`SECURITY.md`](SECURITY.md), not in an issue or pull request.

## Code of Conduct

By participating in this project, you agree to maintain a respectful and inclusive environment for everyone.

## How to Contribute

### Reporting Bugs

Before creating a bug report, please check the existing issues to avoid duplicates.

When filing a bug report, include:

- **Clear title**: Describe the issue concisely
- **Steps to reproduce**: Detailed steps to recreate the problem
- **Expected behavior**: What you expected to happen
- **Actual behavior**: What actually happened
- **Environment**: 
  - Depl0y version
  - Operating system
  - Proxmox VE version
  - Browser (if UI-related)
- **Screenshots**: If applicable
- **Logs**: Relevant log output from `/var/log/depl0y/` or systemd journal

### Suggesting Enhancements

Enhancement suggestions are tracked as GitHub issues. When creating an enhancement suggestion:

- **Use a clear title** that describes the enhancement
- **Provide detailed description** of the proposed functionality
- **Explain why this enhancement would be useful** to most users
- **List alternatives you've considered**
- **Include mockups or examples** if applicable

### Pull Requests

1. **Fork the repository** and create your branch from `main`
2. **Make your changes** with clear, logical commits
3. **Test your changes** thoroughly
4. **Update documentation** if needed
5. **Follow the code style** guidelines below
6. **Write good commit messages** (see below)
7. **Submit a pull request**

#### Pull Request Process

1. Update the README.md or documentation with details of changes if applicable
2. Update the CHANGELOG.md following the existing format
3. The PR will be merged once you have the sign-off of a maintainer

## Development Setup

### Prerequisites

- Python 3.11 or higher
- Node.js 18 or higher
- SQLite 3
- Git

### Local Development

1. **Clone the repository**:
   ```bash
   git clone https://github.com/agit8or1/Depl0y.git
   cd Depl0y
   ```

2. **Backend setup**:
   ```bash
   cd backend
   python3 -m venv venv          # Python 3.11 or newer
   source venv/bin/activate
   pip install --require-hashes -r requirements.txt
   ```

   **Python dependencies** are declared in `backend/requirements.in`. `backend/requirements.txt`
   is a generated, hash-pinned lockfile used by every installer, the updater, the Dockerfiles
   and CI. To add or change a dependency, edit `requirements.in` and run
   `scripts/lock-deps.sh` (`--upgrade-package NAME` to bump one package, `--upgrade` for all),
   then commit both files. CI fails if the lockfile is out of date.

3. **Frontend setup**:
   ```bash
   cd frontend
   npm install
   npm run dev
   ```

4. **Database setup**: nothing to run. The backend creates its SQLite tables on
   first start (`backend/app/core/database.py`); `backend/create_admin.py` asks
   for a password and creates the first admin account.

5. **Run backend**:
   ```bash
   cd backend
   source venv/bin/activate
   uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
   ```

6. **Run frontend**:
   ```bash
   cd frontend
   npm run dev
   ```

### Testing

Before submitting a PR, ensure:

1. **Backend tests pass**:
   ```bash
   cd backend
   python -m pytest -q tests
   ```

2. **Frontend tests pass and it builds**:
   ```bash
   cd frontend
   npm test          # node --test files, then the vitest suite in tests/unit
   npm run build
   ```
   `npm run test:unit` runs only the vitest suite (API client, stores, router
   guards, utilities and component tests with a mocked API).

3. **The roadmap is reconciled** (see [Roadmap and development status](#roadmap-and-development-status)):
   ```bash
   python3 scripts/dev_status.py --check
   ```

4. **Manual testing**:
   - Test the specific feature you added/modified
   - Test related features that might be affected
   - Test in both fresh install and upgrade scenarios

## Roadmap and development status

[ROADMAP.md](ROADMAP.md) and the status block in the README are generated from
[`docs/roadmap.json`](docs/roadmap.json), the single source of truth. Each feature has
three separate fields — `implementation`, `validation` and `readiness` — which give three
separate figures: development completion, testing & validation, and production readiness.
How each is graded and calculated is in [docs/STATUS_METHODOLOGY.md](docs/STATUS_METHODOLOGY.md).
In short: a feature that is fully built counts as complete for development whether or not it
has been tested; testing credit needs real evidence; future features are not counted.

Every commit that changes product code (`backend/app/`, `frontend/src/`, `install.sh`,
`uninstall.sh`, `scripts/depl0y-update`, `nginx/`) must reconcile the roadmap in one of
three ways:

- update the feature's fields in `docs/roadmap.json`, then run
  `python3 scripts/dev_status.py` and commit the regenerated files with it;
- or add a `Roadmap: <item-id>` trailer when the work belongs to an existing feature
  whose fields do not change;
- or add `Roadmap: none` for work that is not on the roadmap (refactors, small fixes).

The [dev-status workflow](.github/workflows/dev-status.yml) checks every pushed commit
and fails on a branch whose generated files are stale.

## Quality checks

Pull requests run the test suites, CodeQL, Ruff, Bandit, ESLint, ShellCheck, Hadolint, workflow linting,
dependency audits and secret scanning, and check that code-quality debt does not grow. Run the same checks
locally first; [docs/TESTING.md](docs/TESTING.md) lists every command:

```bash
pip install --require-hashes -r scripts/quality/requirements.txt
ruff check .
bandit -r backend/app scripts --ini .bandit -ll -ii -q
python3 scripts/quality/metrics.py --check
(cd frontend && npm run lint:check)
```

A finding may only be suppressed on its own line with the reason next to it, and listed in the exceptions
table in docs/TESTING.md.

## Code Style Guidelines

### Python (Backend)

- Follow PEP 8 style guide
- Use type hints where appropriate
- Write docstrings for functions and classes
- Keep functions focused and single-purpose
- Maximum line length: 100 characters

Example:
```python
def create_vm(vm_config: VMConfig) -> VM:
    """
    Create a new VM in Proxmox.
    
    Args:
        vm_config: Configuration for the new VM
        
    Returns:
        The created VM object
        
    Raises:
        ProxmoxException: If VM creation fails
    """
    # Implementation
```

#### Shared backend helpers (use these, not the patterns they replace)

Each of these replaced a pattern that caused warnings, security findings or blocking
I/O. Tests guard most of them.

| Use | Instead of | Why |
|---|---|---|
| `app.core.timeutil.utcnow()` / `utcfromtimestamp()` | `datetime.utcnow()` (also as a `Column(default=...)`) | Deprecated. The helpers return the same naive UTC value, so stored data is unchanged. `tests/test_timeutil.py` fails on the old call |
| `app.core.errors.api_error(status, "our message", exc)`, `internal_error(exc)`, `PublicError("message")` | `HTTPException(detail=str(e))` | Exception text never reaches the client. The response carries a reference id that matches the server log (CodeQL `py/stack-trace-exposure`) |
| `app.core.logsafe.log_safe(value)` with `logger.info("... %s", log_safe(x))` | logging untrusted values directly | Prevents log injection through CR/LF (CodeQL `py/log-injection`) |
| `app.core.path_segments.path_segment(value, "what")` | putting request values into outbound URLs | Prevents requests reaching other API paths (CodeQL `py/partial-ssrf`) |
| `app.core.async_http.request_json(...)` in `async def` code, or `asyncio.to_thread` / `run_in_threadpool` for blocking work | `requests`/`urllib`/`time.sleep` inside `async def` | Keeps the event loop free (`tests/test_async_nonblocking.py`). Requests that rely on certificate pinning stay on `requests`, run in a thread |

Use `tempfile` objects with a context manager or a `finally` that removes them. A
failed deploy once left a cloud-init snippet with the VM password in `/tmp`.

### JavaScript/Vue (Frontend)

- Use ES6+ syntax
- Follow Vue.js style guide
- Use composition API for new components
- Keep components small and focused
- Use descriptive variable names

Example:
```javascript
const deployVM = async (vmConfig) => {
  try {
    const response = await api.post('/vms', vmConfig)
    return response.data
  } catch (error) {
    console.error('Failed to deploy VM:', error)
    throw error
  }
}
```

- Poll the API with `usePolling(fn, intervalMs)` from `src/composables/usePolling.js`. It
  pauses while the tab is hidden and refreshes once when the tab is shown again.
- Every `.vue` file under `src/` must compile, including components nothing imports yet:
  `tests/unit/sfcCompile.spec.js` checks this in CI.

### Bash (Scripts)

- Use `#!/bin/bash` shebang
- Add error checking with `set -e` where appropriate
- Use meaningful variable names in UPPER_CASE
- Add comments for complex logic
- Quote variables to prevent word splitting

## Commit Message Format

Use clear, descriptive commit messages:

```
<type>: <subject>

<body>

<footer>
```

### Types:
- **feat**: New feature
- **fix**: Bug fix
- **docs**: Documentation changes
- **style**: Code style changes (formatting, no logic change)
- **refactor**: Code refactoring
- **test**: Adding or updating tests
- **chore**: Maintenance tasks

Add a `Roadmap:` trailer when the commit changes product code without updating
`docs/roadmap.json` (see above).

### Examples:

```
feat: add cloud image template creation

Implement automated cloud image template creation with cloud-init
support. Includes inter-node SSH setup for clustered environments.

Closes #123
```

```
fix: correct VM state polling interval

Changed polling from 30s to 60s to reduce API load on Proxmox hosts.

Fixes #456
```

## Project Structure

```
Depl0y/
├── backend/              # FastAPI backend
│   ├── app/
│   │   ├── api/         # API endpoints
│   │   ├── core/        # Core functionality
│   │   ├── middleware/  # Request middleware
│   │   ├── models/      # Database models
│   │   ├── services/    # Business logic
│   │   └── main.py
│   ├── tests/           # pytest suite
│   ├── requirements.in  # declared dependencies (edit this)
│   └── requirements.txt # hash-pinned lockfile (scripts/lock-deps.sh)
├── frontend/            # Vue.js frontend
│   ├── src/
│   │   ├── components/  # Vue components
│   │   ├── views/       # Page views
│   │   ├── store/       # Pinia stores
│   │   └── router/      # Vue Router
│   ├── tests/           # node --test files; tests/unit: vitest suite
│   ├── package.json
│   └── vite.config.js
├── docs/                # Guides, roadmap.json, generated status files
├── scripts/             # Release, updater, screenshots, dev_status.py
├── install.sh           # Installation script
├── ROADMAP.md           # Generated from docs/roadmap.json
└── README.md
```

## Questions?

If you have questions about contributing, feel free to:

- Open an issue with the "question" label
- Email: agit8or@agit8or.net

## License

By contributing to Depl0y, you agree that your contributions will be licensed under the MIT License.

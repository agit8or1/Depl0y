# Changelog

All notable changes to Depl0y will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [2.2.149] - 2026-12-31

Hardening across the whole application, following the review that 2.2.146 started. Details for administrators and
developers are in `docs/security/`.

### Security

- **Guest options.** Operators can no longer set options that reach the Proxmox node itself: QEMU `args`, hook scripts,
  bind mounts, PCI, USB and serial devices, features of privileged containers, and backup scripts, paths and retention.
  Administrators still can. Options that Depl0y does not know are refused.
- **Other people's guests.** Building a cloud image template no longer deletes or changes a VM that happens to have the
  same VMID, and joining a cluster no longer removes hosts by name.
- **Stored guest passwords** are sent only to the VM's own address. Changing the address needs the login again.
- **Sessions.** Signing out or revoking a session ends its access token at once. Changing your password signs out your
  other sessions. A password reset by an administrator also revokes the user's API keys.
- **API keys** can no longer create keys, change the password, change 2FA or end sessions. Administrators can list and
  revoke the keys of other users.
- **2FA.** Starting a new setup needs a current code and keeps the old one working until the new one is confirmed.
- **Secrets at rest.** 2FA secrets and mail, Slack, PagerDuty and webhook secrets are encrypted, VM agent tokens are
  hashed, and settings responses mask secrets. Existing values are converted at the first start.
- **Browser.** Guest names, notes and search results are escaped everywhere, and console passwords stay out of URLs.
- **Images and downloads.** Imported images are inspected and refused if they point at other files. Archives have limits
  on entries and size. ISO and cloud image downloads refuse the Depl0y server and link-local addresses, have a size limit
  and verify checksums. Only administrators edit the cloud image list.
- **BMCs** that moved to another address are followed only if they show the approved certificate.
- **Data and log directories** are closed to other local accounts as soon as the new version starts.
- **Installer, updater and containers** have tighter file permissions, and the backend container no longer runs as root.
- All commands go through one reviewed runner. CI fails if code goes around it or the other shared controls.

### Fixed

- Downloading an ISO by URL did nothing on installs made with recent versions, because a helper script was missing.
- Slow Proxmox, SSH and mail calls no longer block other requests. Uploads to Proxmox storage are streamed instead of
  loaded into memory.
- Saving the integrations page replaced the Slack address with its masked form. Webhook signatures did not always match
  the body that was sent.
- The HA-ZFS wizard no longer offers volumes for deletion that only snapshots use.
- Deleting a user no longer leaves their keys and sessions behind. *Restart backend* works again.
- The system information page always shows the version of the running code, never a stale or built-in number.
- The Cloud Images page shows *Add*, *Edit* and *Delete* only to administrators, who are the only ones allowed to use them.
- `npm ci` failed with npm 10 after the glob update in 2.2.148. The lockfile now installs with npm 10 and npm 11.

### Changed

- Webhook bodies no longer contain `signature`; use the `X-Depl0y-Signature` header.
- The reinstall command of a VM agent is valid once, for one hour.
- `GET /system/health`, `/openapi-summary` and `/llm/catalog` need a login. `GET /health` stays open.
- The backend container runs as UID 10001: run `chown -R 10001` once on volumes of older setups.
- The embedded node terminal was removed; use *Node shell*.
- New dependency: `requests-toolbelt`, for streamed uploads.

## [2.2.148] - 2026-12-30

### Fixed

- Update the frontend tooling glob override and resolved lockfile to 15.0.20. Verify the installed dependency and formatter behavior in a regression test, retaining the existing js-beautify and editorconfig versions to avoid introducing additional Node.js engine requirements. No release has been published.

## [2.2.147] - 2026-12-30

### Fixed

- Upgrading from an older signed updater could install the new code but leave `app_version` at the old release in the database, causing the update check and UI to report the wrong version. Read the running code's version and reconcile the database row on startup without altering accounts or unrelated settings.

## [2.2.146] - 2026-12-30

### Security

- **Command injection in disk conversion and disk import (CWE-78, critical).** An operator, or an API key owned by one,
  could run commands as root on a Proxmox node through `POST /vm-import/convert-disk`: the volume, format and storage
  from the request became part of an SSH command line. The storage name in `POST /vm-import/{job_id}/deploy` had the
  same flaw. Viewers and unauthenticated callers could not reach either route. Reported privately by
  Ugur Celik (ucsurf, [@ucsurf](https://github.com/ucsurf)). Update as soon as you can.
  - Requests now accept only well-formed Proxmox names, and only `qcow2` or `raw` as the target format.
  - Node, storages and source disk are checked against what Proxmox reports before anything runs, and Depl0y's
    Proxmox account must be allowed to write to the destination storage.
  - The node runs one fixed program with separately quoted arguments. It opens the source read-only, refuses links
    out of the storage and images that point at other files, and never replaces an existing file.
  - Responses no longer contain commands, paths or SSH output.
- **Upgrading with `install.sh` reset the `admin` account (critical).** Every run of the installer over an existing
  install set the `admin` password to `admin`, turned off its 2FA and re-enabled the account, or created that account if
  it had been removed, even after choosing not to reset the password. Updates from the web interface and
  `depl0y-update` were not affected. The installer now changes no account unless you type YES. **If you ever re-ran
  `install.sh`, change the `admin` password, turn 2FA back on and review the user list and audit log.**
- New installs get a random `admin` password, shown once by the installer, instead of `admin`.
- Import and conversion jobs are visible only to the user who started them and to admins.
- `/vm-import/from-url` and `/vm-import/from-ovf` refuse malformed node, storage and volume names, which could add
  options to a Proxmox disk definition.
- Conversions, refusals and cancellations are written to the audit log.

### Fixed

- Disk conversion ignored the chosen storage and always wrote to `/var/lib/vz/images` on the node serving the API. It
  now runs on the chosen node and writes to the chosen storage, and finds disks in VM folders and ISO storage.
- `install.sh` did not store the new version number, so an install upgraded with it could keep showing the old one.

### Dependencies

- `glob` 15.0.8 (GHSA-c2rc-mfgr-7g6v, GHSA-hp5p-9wvv-f553, GHSA-ph72-6qx5-m2gq, all medium). Used by the frontend tests only, not shipped.

### Changed

- `POST /vm-import/convert-disk` starts a background job and returns its `job_id`. Follow it with
  `GET /vm-import/convert-disk/{job_id}` and stop it with `DELETE`. The `command`, `output` and `target_path` fields are
  gone; `success` and `note` remain. The destination must be a file storage: to put a disk on LVM, ZFS or Ceph RBD,
  create the VM on that storage and Proxmox converts it. Linked clones and split VMDKs are refused.
- `DISK_CONVERSION_ENABLED=false` in `/etc/depl0y/config.env` switches disk conversion off.

## [2.2.145] - 2026-12-30

### Security

- Build the OSS scanner with the bundled pip and hash-locked Python dependencies. Skip npm dependency lifecycle scripts during installation and keep the frontend build.

## [2.2.144] - 2026-12-30

### Security

- Build the frontend from the signed package's lockfile when prebuilt assets are unavailable, with dependency lifecycle scripts disabled.
- Require locally installed Docker and Compose for the experimental setup path. Pass administrator input through stdin and stop if account creation fails.

## [2.2.143] - 2026-12-30

### CI

- Validate roadmap trailers on tooling commits before they can break a squash merge with product changes. Reject empty item names and keep explanations separate from item IDs.

## [2.2.142] - 2026-12-30

### Security and CI

- Add the secure development baseline, a source inventory and checksums, and OpenSSF Scorecard. On main, attest the source archive and its inventory. These checks do not sign release binaries.
- Update the frontend minimatch override to 11.0.31 for GHSA-p9q2-3w37-w9wr.

## [2.2.141] - 2026-12-30 📦 Dependency updates and Python 3.15 image

### Security

- **Known, accepted: Pillow CVE-2026-137940 (medium).** A crash in Pillow's `ImageMath` module affects every
  release up to 13.0.0, the latest, so there is no fixed version to install. Depl0y does not use `ImageMath`, and a
  test now fails if the backend starts to. The dependency audit accepts the advisory until 2027-01-28, then fails
  again.

### Changed

- **The backend Docker image runs on Python 3.15** instead of 3.13, and CI now runs the backend tests on 3.15 as
  well as 3.11, 3.12 and 3.13. Installs from `install.sh` keep using the distribution's Python.
- **Backend dependencies:** FastAPI 0.168.5, Starlette 1.11.2, uvicorn 0.58.0, python-multipart 0.0.37, qrcode 8.3.1
  (2FA QR codes), Markdown 3.11.5, APScheduler 3.11.4 and the OpenAI client 3.76.1 (used by AI reports).
- **Frontend dependencies:** Vue 3.5.48, Vue Router 5.7.7, Pinia 4.1.1, axios 1.23.0, Chart.js 4.6.4,
  DOMPurify 3.5.2, marked 18.4.5 and vis-network 10.3.19, plus the build and lint tools vite 8.4.6,
  @vitejs/plugin-vue 6.1.2, eslint-plugin-vue 10.14.0 and globals 17.15.1.
- **Install tools:** a new test checks that pip and setuptools stay pinned with hashes in the backend lockfile, so
  updates also replace older copies in existing installs.
- **CI:** Ruff 0.17.8.

## [2.2.140] - 2026-12-18 🔒 Screenshot demo proxy forwards only /api/v1

### Security

- **The screenshot demo proxy could forward requests outside `/api/v1`.** `scripts/screenshots/demo/serve.py`, the
  local proxy used to capture documentation screenshots, checked only that a request started with `/api/` and had
  no literal `/../`. A percent-encoded `..` (`/api/v1/%2e%2e/...`) or another `/api/` prefix still reached the demo
  backend. It now forwards only `/api/v1` targets made of URL path and query characters, and refuses `.` and `..`
  segments, literal or encoded. The proxy only ever talks to its fixed local backend and is not part of the
  installed product. Found by CodeQL (`py/partial-ssrf`); a regression test runs the proxy against a stub backend.

## [2.2.139] - 2026-12-18 📦 Dependency updates and Node 24

### Changed

- **The frontend builds on Node 24 LTS.** The frontend Docker image, the OSS scanner image and CI move from Node 22
  to Node 24, which is supported until April 2028. Node 25 was skipped: it is not a long-term-support release and
  its support ended in June 2026. Installs from `install.sh` keep using the distribution's `nodejs` package.
- **Backend dependencies:** FastAPI 0.168.1, uvicorn 0.57.0, PyYAML 6.0.5 and the OpenAI client 3.74.0 (used by AI
  reports). The hash-pinned lockfile still installs on Python 3.11.
- **Frontend dependencies:** marked 18.4.2 (Markdown rendering), plus the build and test tools vite 8.4.4 and
  jsdom 31.3.0.
- **Docker and CI:** the frontend image's web server moves to nginx 1.31, and CodeQL code scanning to 4.39.7. Both
  CodeQL steps are now updated together, because they fail when their versions differ.

## [2.2.138] - 2026-12-18 🕒 Time sync reaches Proxmox nodes on their own OS

### Fixed

- **Time sync read and fixed Proxmox nodes at their BMC address.** NTP state and the **Fix** button for a Proxmox
  node used the node's BMC address and BMC login, and only when "Also read hardware data over SSH" was ticked. A
  BMC is not the node's OS, so NTP state stayed unknown and Fix could never work. Both now run on the node's own
  OS as root with Depl0y's SSH key, at the address Proxmox reports for the node, through the API node when the
  node cannot be reached directly, with host keys pinned as for host upgrades. Each fix step runs once and its
  exit status is logged; a failed SSH connection stops the fix with a short reason.
- **A failed NTP read no longer blocks drift alerts from resolving.** When the node's clock was read through the
  Proxmox API but SSH failed, the row was marked as an error, and an alert only resolves on a row without one. The
  reason now shows under the "unknown" NTP state instead, and the address column shows the node's address.

## [2.2.137] - 2026-12-17 🧹 BMC page: SSH pill and last-known readings

### Changed

- **The "SSH" pill and tile follow the stored setting.** They showed on every server, because the page puts every
  server in "SSH mode". They now mark only servers with **Also read hardware data over SSH** ticked (Edit BMC), and
  the tile is labelled "SSH Enabled".
- **An unreachable server no longer shows its last "OK" as current.** Its card drops the kept health pill (as the
  table row already did), its power state is dimmed with a "Last known reading" tooltip in the card and the table,
  and the "Critical" badge no longer repeats what "Unreachable" says.

## [2.2.136] - 2026-12-17 🚨 BMC page shows unreachable servers again

### Fixed

- **Hardware page never showed a server as unreachable.** When a BMC poll fails, the poller keeps the last readings
  (health often still "OK") and records the error. Every place that should show it (the card and table badges,
  the Unreachable tile and its filter, the alert bar, and the health-issues panel) also required the server not
  to be in "SSH mode", and the page puts every server in that mode. They all now show a failed poll. The
  health-issues panel also checked for "BMC Unreachable" only after returning early on "OK" health, so it could
  never list it. "Pending first poll…" appears again for a server with no poll result yet.

## [2.2.135] - 2026-12-17 🖥️ BMC polling: SSH only where there is an OS

### Fixed

- **Editing a BMC switched SSH polling back on.** The Edit BMC form (Hardware → Edit BMC) always sent
  `idrac_use_ssh: true`, with no control to see or change it. Each edit therefore re-enabled SSH polling of the BMC's
  address, which serves no OS shell. The poller then tried SSH every two minutes; on older iDRACs every attempt
  waited for a timeout and logged a warning. The form now has an **Also read hardware data over SSH** checkbox that
  shows the stored setting and saves what it shows.
- **A BMC's own SSH no longer counts as hardware data.** If the BMC's SSH accepted the login (newer iDRACs do), its
  empty answers were taken as success, and the poller recorded the server as powered on and healthy whenever
  Redfish failed. SSH hardware data now requires a Linux shell; otherwise the attempt fails and is logged.

### After updating

- Servers whose BMC address is not the server's own OS should have **Also read hardware data over SSH** unticked
  (Hardware → Edit BMC). Redfish keeps working either way.

## [2.2.134] - 2026-12-17 🧭 Roadmap check accepts squash merges

### Fixed

- **Development status check on `main` failed after squash merges.** GitHub's squash message lists every commit's
  `Roadmap:` trailer, so `Roadmap: none` can stand next to real item ids; the check reported "none" as an unknown
  item (PR #77's merge commit). `none` is now ignored when other ids are present; unknown ids still fail.

### Notes

- Production installs updated to 2.2.133 by the 2.2.132 updater get the backend's private `/tmp` (`PrivateTmp=true`)
  with this update: the unit migration ships in the updater, which takes effect from the update after it is
  installed.

## [2.2.133] - 2026-12-17 🔒 Hardening follow-ups

Follow-ups from the 2.2.132 audit. Every fix has a regression test that fails on 2.2.132.

### Security

- **Cloud-image setup no longer points admins at a root script in `/tmp`.** Settings, the documentation page and a
  deployment error told administrators to run `sudo /tmp/enable_cloud_images.sh`. Depl0y has never created that
  file, so anyone with a local account could have placed a script there for an administrator to run as root. Every
  instruction now points to the in-app setup (Settings → Cloud Image Setup → Enable Cloud Images Now).
- **The Proxmox root password stays off the command line.** Cloud-image and cluster SSH setup passed it to
  `sshpass -p`, where any local user could read it in the process list while the command ran. It now goes to
  `sshpass -e` in the environment.
- **The backend has a private `/tmp`** (`PrivateTmp=true`): new installs get it from `install.sh`, and the updater
  adds it to existing installs' service unit. A failed update restores the previous unit with everything else.
- **`uninstall.sh` no longer runs `rm -rf /tmp/depl0y*` as root.** It removes only the file names older versions
  used, only when root or the `depl0y` user owns them, and never through a symlink.

### Fixed

- **Settings → Enable inter-node SSH always failed with HTTP 500.** Its first check passed both `capture_output` and
  `stderr` to `subprocess.run`, which Python rejects before running anything.

### Changed

- Code-quality debt baselines lowered (`ruff_security` 243 → 241, `bandit_low` 272 → 270).

## [2.2.132] - 2026-12-17 🛡️ Security and code-quality program

Automated security and quality checks on every pull request, a weekly audit, baselines that new code must not
regress, and the fixes the first full run of those checks turned up. Every fix below has a regression test that
fails on 2.2.131.

### Security

- **LLM VM: shell injection through Ollama model names.** The model name for pulling, deleting and RAG embedding
  models reached a root shell on the LLM VM with broken quoting, so an operator with access to that host could run
  arbitrary commands on the VM as root. Model names are now checked against Ollama's naming rules (400 otherwise),
  and each shell layer is quoted separately. `/llm/.../conv-logs` `limit` is bounded (1–1000).
- **Installer: fixed working directory in `/tmp`.** `install.sh` unpacked the verified release into
  `/tmp/depl0y-install`, which another local user could pre-create between `rm -rf` and `mkdir` and then change the
  files root runs next. It now uses a private `mktemp -d` directory, removed on exit.
- **Backend: fixed paths in `/tmp`.** VM-import uploads (`/tmp/depl0y-imports`) and the Dell firmware catalog
  (`/tmp/dell_firmware_catalog.xml.gz`) used predictable names in the shared `/tmp`. They now live under
  `/var/lib/depl0y` in 0700 directories; the catalog is written to a private temporary file and renamed into place.
- **Firmware catalog:** the download has a 60-second timeout (it could hang the daily job), and the XML is parsed
  with `defusedxml`.

### Fixed

- **Node detail:** the copy buttons copied `[object Object]` instead of the value.
- **Backups and Create VM:** typing a comma did not add a tag (Vue 3 has no `.comma` key modifier).
- **LLM:** unloading a model reported success when Ollama returned an error; the streaming model pull has a
  connect and read timeout.
- **Snapshot manager:** a duplicate import between its two `<script>` blocks stopped ESLint from parsing the file.

### Added

- **`.github/workflows/quality.yml`** on every pull request: Ruff, Bandit (medium and high findings must be zero),
  ESLint, ShellCheck, Hadolint, actionlint, zizmor, gitleaks over the tree and full history, and a ratchet on 12
  code-quality debt metrics (`scripts/quality/baseline.json`) so new code cannot add to existing debt.
- **`.github/workflows/weekly-audit.yml`**: full test suites with line coverage against a baseline, lint and debt,
  duplication, full-history secret scan, OSV-Scanner over lockfiles and the built container images, pip-audit of
  the CI tools, CycloneDX SBOMs, bundle size and startup time. One report states each check as PASS, FAIL, WARNING,
  NOT RUN, NOT APPLICABLE or UNAVAILABLE; nothing counts as passing unless it ran and passed.
- **About page and README: "Security & Code Quality"** sections describing the development practices, with links
  to the security policy, private vulnerability reporting and the live check results. They show no scores or
  pass/fail states of their own.
- **`docs/TESTING.md`** (every check, how to run it, baselines, coverage targets, recorded exceptions) and
  **`docs/RELEASE_CHECKLIST.md`**.
- Frontend `npm run lint:check` and `npm run test:coverage` (`@vitest/coverage-v8`).
- CI tools are hash-locked (`scripts/quality/requirements.txt`, re-locked with `scripts/quality/lock.sh`), and
  downloaded binaries are checksum-verified (`scripts/quality/install-tools.sh`). Dependabot covers them.

### Changed

- **`CLAUDE.md`** lists Depl0y's own security requirements (credentials, authorization, host isolation,
  provisioning integrity, upgrades and rollback, private state) and the checks to run. `AGENTS.md`,
  `CONTRIBUTING.md`, `SECURITY.md` and the pull-request template point to them.
- Every checkout in `codeql.yml` and `security.yml` sets `persist-credentials: false`.
- **Container images apply OS security updates at build time** (`apt-get upgrade`, `apk upgrade`). The first
  image scan found fixes the base images did not have yet: `shadow` (Debian) in the backend image, `busybox` and
  `zlib` (Alpine) in the frontend image. `backend/Dockerfile` also installs with `--no-install-recommends`.
- Unused variables, imports and dead code removed across the backend and scripts (Pyflakes clean).

### Known limitations

- The backend container image still runs as root, and keeps its compilers (gcc, binutils) after building the
  Python packages; most of its ~970 OS advisories are in those and have no fix published. The Debian/Ubuntu install
  runs the service as `depl0y` and is not affected.
- No coverage badge: there is no coverage service. Coverage is reported in the weekly audit.

## [2.2.131] - 2026-12-16 📐 Engineering, security and code-quality standards

Documentation and a dev-dependency patch; no application code changed.

### Added

- **`docs/ENGINEERING_STANDARDS.md`**: the security, dependency, code-construction, performance, automated-scanning,
  testing, remediation and reporting standards that every change must follow.
- **`AGENTS.md`**: points Codex and other AI coding agents to the standards and to `CLAUDE.md`.

### Security

- **`semver` 7.8.5 → 7.8.6** (frontend lockfile) for GHSA-rfgr-cjwv-66j6, a moderate ReDoS in range parsing. It is
  a dev-only dependency of `eslint-plugin-vue` and `@vue/test-utils`; nothing in the shipped bundle uses it.

### Changed

- **`CLAUDE.md`** and **`CONTRIBUTING.md`** link to the standards. `CLAUDE.md` holds the project-specific
  requirements that section 12 of the standards refers to.

## [2.2.130] - 2026-12-13 🧹 Technical debt, performance and warning cleanup

From the 2026-12-12 independent audit. Every change below is covered by tests.

### Warnings: 23,054 → 1 (backend test suite, Python 3.12)

The full backend suite now has 2,444 tests (40 new), and every one passes. Timed back to back on the three heaviest test
files, the suite runs at the same speed as before: 322–359 s, against 323–367 s for the baseline. The two full-run
totals, 1,542 s and 1,806 s, were measured hours apart under different machine load, so they are not comparable.

- **`datetime.utcnow()` replaced.** The deprecated `datetime.utcnow()` is now `app.core.timeutil.utcnow()`
  everywhere, including the model column defaults that caused 18,734 of the warnings. The helper returns the same
  naive UTC value, so stored rows, comparisons, API timestamps and migrations are unchanged. A test fails if the old
  call comes back.
- **Pydantic v2 APIs:** `ConfigDict`, `SettingsConfigDict`, `field_validator` and `model_dump`.
- **SQLAlchemy 2.0 APIs.**
- **FastAPI:** startup moved to a lifespan handler, in the same order.
- **pytest-asyncio:** the fixture loop scope is now set explicitly.
- **Legacy BMC TLS context:** uses `TLSVersion.MINIMUM_SUPPORTED`. It still talks to TLS 1.0-only iDRAC 7/8 (tested
  against a TLS 1.0 server), and strict contexts still refuse TLS 1.0.
- **OVA extraction** uses tarfile's safe `filter="data"`. Python 3.14 makes this the default.
- **libharfbuzz-subset0**, which WeasyPrint will require, is now installed by `install.sh` and CI. The Docker images
  already had it.
- **No warning is suppressed.** The one remaining warning comes from WeasyPrint on hosts without that library.

### Performance

- **Login no longer blocks the server.** bcrypt and the anti-timing delay used to run on the event loop, so each
  login stalled every other request. With 20 concurrent logins, total time went from 8.12 s to 1.86 s, and
  `/health` p95 from 8,080 ms to 444 ms. Known and unknown usernames now cost exactly one bcrypt check each.
- **Outbound calls:** RAG and GeoIP calls use a shared async HTTP client with the same timeouts. RAG query took
  4.73 s and now takes 1.66 s; GeoIP lookup took 4.43 s and now takes 1.53 s (20 concurrent).
- **VM import jobs** no longer block the event loop. Uploads and SSH run in worker threads, and certificate pinning
  is kept. A cancelled job is marked interrupted and its temporary files are cleaned up.
- **IP filter:** the per-request IP filter is cached for 5 s, and every security change clears the cache, so a ban
  applies on the very next request. Before, it ran 3–4 database queries on every request.
- **GeoIP:** a new visitor's country lookup no longer blocks the event loop, and its cache is bounded.
- **Background tabs:** frontend polling pauses while the tab is hidden and refreshes when it is shown again. A
  dashboard left in a background tab drops from about 54 requests a minute to 0.

### Fixed

- **Temporary files left behind** in `/tmp`:
  - The cloud-init snippet, containing the VM password, after a failed deploy.
  - Every PDF documentation export.
  - Failed ISO uploads and partial ISO decompressions.
- **Scheduler:** rescheduling a job no longer hides every error, only "job not found".
- **Unused notification bell removed.** A duplicate, unused component (`components/NotificationBell.vue`) did not
  compile. Its N/Escape keyboard shortcut moved to the active bell. A new test compiles every Vue component,
  including ones no page imports.

### Security and dependencies

- **Dependencies:** fastapi 0.168.0, pyotp 2.12.5, jsdom 31.2.0 and vue-router 5.7.1. The lockfiles were regenerated
  with hashes, and `npm audit` reports 0.
- **gitleaks:** all three secret-pattern candidates are false positives: two public OpenPGP key fingerprints and a
  synthetic test fixture. Each got a narrow, documented allowlist entry, and full-history scans report 0.

### Code quality

- **Lint:** dead code (unused imports, empty f-strings, redefinitions, stale noqa) went from 148 findings to 1.
  Total lint findings went from 5,224 to 4,965.
- **Database:** no N+1 query patterns in the 13 busiest list endpoints. Query counts stay flat as hosts are added,
  and tests check it.
## [2.2.129] - 2026-12-12 🏷️ No more duplicate cloud image names after an upgrade

### Fixed

- **Two "Flatcar Container Linux" cloud images on upgraded installs.** Installs that downloaded the old Flatcar
  QEMU build kept it under the same name as the current Proxmox VE build. Depl0y refuses to deploy the QEMU build
  (it reads Ignition over fw_cfg, not from the cloud-init drive), so picking it only failed. The catalogue sync
  now labels it "(legacy QEMU build, not deployable — use the Proxmox VE image)".
- **Other images an earlier release shipped** (19 filenames from the catalogue's history, such as Fedora 39–41
  or the old Rocky 9 filename) are labelled "(legacy)".
- **Retired images kept because they are downloaded or in use** (Ubuntu 20.04, Debian 11, openSUSE Leap 15.6,
  Alpine 3.21) are labelled "(end of life)".
- **Only names change, once.** Files, URLs, VMs and images users added themselves are never touched.

## [2.2.128] - 2026-12-12 🗂️ Current OS images and AI models, CodeQL code scanning, security fixes

### Security

- **CodeQL code scanning** now runs on every push, pull request and weekly, with the `security-extended` queries,
  for Python, JavaScript/Vue and the GitHub Actions workflows. The first full scan found 199 alerts. All
  critical and high alerts are resolved: 12 were real and are fixed (below), and 11 are intended behaviour or
  test code and were dismissed in GitHub with a reason for each.
- **Unvalidated identifiers in outbound request URLs (partial SSRF).** Some values from a request went into the
  path of a request Depl0y sends with stored credentials:
  - PBS datastore, remote, job and task (UPID) ids. With the worst of these, an operator could make Depl0y send
    POST or DELETE requests to other Proxmox Backup Server API paths as the stored PBS user.
  - A Redfish interface id.
  - A RAG document id.
  - A GeoIP address with an IPv6 scope id.

  These values are now validated before they are used.
- **ISO downloads** could write outside the ISO directory through a dangling symlink. The target path is now
  resolved and confined.
- **`create_admin.py`** no longer prints the admin's TOTP secret.
- **TLS:** every non-legacy TLS context requires TLS 1.2 or newer. TLS 1.0 remains only for iDRAC 7/8 BMCs whose
  certificate an admin has pinned.
- **Error responses no longer include exception text or tracebacks.** That was 441 responses, and the JSON and
  job-status fields as well.
  - The response shows our own message plus a reference id. The server log has the full exception under the
    same id, so a user report can be matched to the log.
  - Proxmox and BMC refusal reasons are still shown, read from the structured error fields.
  - Validation messages are unchanged.
  - An error raised inside a broad handler, for example a 404, keeps its real status code. Before, it came back
    as a 500.
- **Log injection:** untrusted values written to the log have control characters removed. Every log handler
  also escapes CR/LF as a second safeguard.

### OS images, ISOs and cloud-init

- **Cloud images added:** Ubuntu 26.04, Debian 13, Rocky Linux 10, AlmaLinux 10 (the x86-64-v2 build),
  CentOS Stream 10, openSUSE Leap 16.0, Fedora 44 and Alpine 3.25.
- **Cloud images removed (end of life):** Ubuntu 20.04, Debian 11, openSUSE Leap 15.6 and Alpine 3.21.
- **Existing installs now get catalogue changes.** The catalogue is synced at startup and from Fetch Latest.
  The sync leaves alone any image that is downloaded, in use by a VM, added by a user, or whose URL an admin
  changed (for example, to point at a local mirror).
- **CPU type for Rocky Linux 10 and CentOS Stream 10.** These images need an x86-64-v3 CPU type or newer. Create
  VM shows a warning, and creating or deploying such a VM with a lower CPU type is refused with an explanation.
  A CPU type of `host` is now set explicitly on these VMs; before, it fell back to the template's default.
- **ISO presets refreshed:** Ubuntu 26.04.1, 24.04.5 and 22.04.5; Debian 13.8; Rocky and AlmaLinux 10, 9 and 8;
  Fedora Server 45; CentOS Stream 10 and 9; openSUSE Leap 16.0; Proxmox VE 9.3; FreeBSD 15.1 and 14.5;
  OPNsense 26.7; TrueNAS Community 25.10; Alpine 3.25; Zentyal 8.1.
  - End-of-life entries and entries with dead links were removed.
  - pfSense and Untangle were removed: neither publishes a current public ISO.
- **Cloud-init:** the new releases map to the right cloud-init family.

### AI / LLM deployment

- **Runtimes:**
  - llama.cpp b12977 (each release asset checked against its SHA-256).
  - Ollama pinned to 0.40.22 and installed from ollama.com.
  - ComfyUI pinned to v0.48.2 from Comfy-Org.
  - Open WebUI v0.14.0.
  - PyTorch from the CUDA 12.6 and ROCm 7.2 wheel indexes. The CUDA 12.1 index stops at torch 2.5.1.
- **Stable Diffusion checkpoints** are pinned to a Hugging Face commit and checked against their SHA-256. A
  mismatch stops the setup. SD 1.5 now downloads from its new repository; runwayml removed the old one.
- **Models:**
  - New models: Qwen 3, gpt-oss, Ministral 3, Granite 4.2, Gemma 3/4 and Phi-4 Mini.
  - Every Ollama tag was checked against the registry, and models of 2.5 GB or less are the defaults.
  - The nonexistent `llama3.2:8b` was removed, along with obsolete models.
- **Fixed:** Deploy LLM simple mode sent model names the API rejected.
- **Unchanged:** vLLM 0.33.0 (no advisories; 0.35 needs a CUDA 13.2 driver), LocalAI v4.12.1, and the ROCm and
  NVIDIA driver stacks. The GPU paths are covered by unit tests only.

### Docs and media

- **Updated:** the installation, dependency, cloud image and LLM documentation, and the in-app documentation
  page.
- **Screenshots and preview:** the gallery screenshots and the social preview card were recaptured from the
  isolated demo stack.
- **New walkthrough video** (3:45, 55-second highlight, captions), attached to this release.
- **README badges:** CI, CodeQL and Python 3.11+.

## [2.2.127] - 2026-12-12 🧩 Frontend framework upgrades, Create VM fields fixed, pip and setuptools locked

### Fixed

- **Create VM: "DNS Search Domain" and "Upgrade packages on first boot" did nothing.** Both were shown but never
  sent. The backend always upgraded on first boot and always gave Proxmox `searchdomain=local`. Both now work:
  - The search domain is validated as a DNS name and sent to Proxmox, and it becomes the VM's FQDN suffix.
  - Unticking the upgrade box skips the first-boot full upgrade.
  - The box now defaults to on, which matches what deployments always did.

### Security

- **pip and setuptools are now in the lockfile** (`pip>=26.2`, `setuptools>=84.1.0`, locked at 26.3.1 and 84.2.1).
  After the 2.2.126 update, the production virtualenv still had setuptools 82.0.1 (PYSEC-2026-3447,
  GHSA-xmj3-9gf7-h52w) and pip 25.3 (advisories fixed in 26.0 to 26.2). Neither was in the lockfile, so neither
  the lockfile audits nor the update touched them. Neither is imported by the app. Every install and update now
  upgrades both.

### Changed

- **Frontend frameworks:** pinia 2 to 4, vue-router 4 to 5, marked 17 to 18, jsdom 30 to 31 (tests only). No
  application code changes were needed. Tested in Chromium on all 90 routes, old build against new: identical
  behaviour, 0 uncaught errors, 0 Vue warnings.
- **Frontend minor and patch updates:** vue 3.5.47, axios 1.22.0, chart.js 4.6.3, vite 8.4.2, vitest 5.1.2 and
  others.
- **Container images:**
  - Backend: `python:3.13-slim`.
  - OSS scanner: `python:3.13-bookworm`.
  - Frontend build: `node:22-alpine`. Node 20 and the proposed 25 are both end of life.
  - Frontend serving: `nginx:1.30-alpine`. The proposed 1.29 is end of life.
- **GitHub Actions:** checkout v7.0.1, setup-python v7.1.0, setup-node v7.2.0. The pinned SHAs were checked
  against the official release tags.

### CI

- The backend audit also scans a freshly installed environment (`pip freeze --all`), which covers pip and
  setuptools.
- The CreateVM unit tests now mount into the document. Since jsdom 31, `isVisible()` cannot see `v-show` on a
  detached element.

## [2.2.126] - 2026-12-12 🔒 Security release: patched dependencies, hash-locked installs

This is the first release since 2.2.123. It also contains 2.2.124 and 2.2.125 (below), which were not released
on their own.

### ⚠️ Upgrade note: Python 3.11 or newer

Pillow 13.0.0, the first release without critical advisories, needs Python 3.11 or newer. Debian 12 and 13 and
Ubuntu 24.04 already have it. **On Ubuntu 22.04 (Python 3.10) the in-app update fails at the dependency step and
restores your current version automatically.** To upgrade, re-run `install.sh` from this release first. It
installs Ubuntu's `python3.11`, rebuilds the backend virtualenv and keeps your data and configuration.

### Dependencies

- Backend updates (Dependabot, re-locked with `scripts/lock-deps.sh`): fastapi 0.163.2, starlette 1.10.0,
  uvicorn 0.56.0, SQLAlchemy 2.1.10, alembic 1.20.1, pydantic 2.14.4, pydantic-settings 2.16.4,
  paramiko 5.1.0, passlib 1.9.6, pyotp 2.12.4, httpx 0.29.0, pytest 9.2.0, python-json-logger 4.2.0,
  geoip2 5.4.0, aiofiles 25.1.0 and others.
- From 2.2.124 and 2.2.125: Pillow 13.0.0, pyasn1 0.6.5, cryptography 51.0.1, DOMPurify 3.5.1,
  minimatch 11.0.12. glob 7 was removed and ESLint moved from 8 to 10. The fixed advisories are listed in those
  entries.

### Fixed

- **The backend Docker image could not start the app.** It lacked WeasyPrint's Pango and HarfBuzz runtime
  libraries, and `app.main` imports WeasyPrint at startup. The new container-build CI job found this. The
  image now installs the same libraries as the OSS-scanner image. The `install.sh` installs on hosts were not
  affected.

### CI

- New `container-builds` job: builds the backend, frontend and OSS-scanner images. In the backend image it
  checks the patched dependency versions and imports the app.
- Dependabot pip PRs drop `--universal` when they re-lock. The lockfile check catches this. Fix such a PR
  with `scripts/lock-deps.sh` on its branch.

## [2.2.125] - 2026-12-12 🔒 Frontend advisories fixed; test tokens no longer expire mid-run

### Security

- **DOMPurify 3.4.17 → 3.5.1.** Fixes two SAFE_FOR_TEMPLATES bypasses: GHSA-hrxw-jjj6-2g2j (high) and
  GHSA-qm7q-q8h9-jg8q (moderate). DOMPurify sanitizes AI report HTML (`src/utils/sanitizeReportHtml.js`).
- **minimatch → 11.0.12 everywhere** (GHSA-3924-r96c-gp9w, GHSA-g3hv-75wg-m249, GHSA-c859-jr93-m5j4). One
  `minimatch` override replaces the per-range one, which had left a nested 11.0.8 under glob.
- **glob 7.2.3 removed** (GHSA-c6wh-w8c3-cv3g). It came from ESLint 8 through flat-cache and rimraf 3.
  `npm audit` now reports 0 vulnerabilities, and all four open Dependabot alerts are fixed.

### Changed

- **ESLint 8 → 10 with a flat config** (`frontend/eslint.config.mjs`, eslint-plugin-vue "essential" rules).
  The repository had no ESLint config, so `npm run lint` always failed. It now runs and reports 40
  existing findings, mostly `vue/multi-word-component-names`. Lint is not part of CI.

### Fixed

- **Backend tests failed with 401 in slow full runs.** `tests/pve_route_harness.py` and
  `tests/test_vm_agent_remediation.py` created their admin, operator and viewer tokens at import, and access
  tokens expire after 30 minutes. Tests that ran more than 30 minutes after collection failed (test_sdn,
  test_storage_browser, test_vm_agent_remediation). `tests/auth_headers.BearerHeaders` now creates the token
  when the header is used and replaces it before it can expire. A new test fails if any test module creates
  a token at import.

## [2.2.124] - 2026-12-12 🔒 Patched Pillow, pyasn1 and cryptography; hash-locked dependencies

From the 2026-12-12 dependency audit. Every version was checked against OSV/GitHub advisories.

### Security

- **Pillow 12.3.0 → 13.0.0.** Every release before 13.0.0 has known advisories, including 5 critical
  ones (heap overflows in JPEG/FPX/TIFF decoding, Ghostscript argument injection: GHSA-8g5g-8vmr-9782,
  GHSA-5x8w-8jj5-q52h, GHSA-332p-7hrc-92wf, GHSA-w889-685w-c8fh, GHSA-v9pv-5gc8-w2m6). Minimum raised from 10.3.0.
- **pyasn1 0.6.4 → 0.6.5.** Fixes four high-severity quadratic-time BER/DER decoding DoS advisories
  (CVE-2026-119194 to -119197). Minimum raised from 0.6.4.
- **cryptography 50.0.1 → 51.0.1.** Minimum raised from 43.0.0, which allowed versions with X.509 verifier
  and bundled-OpenSSL advisories, to 50.0.0.
- **requests minimum 2.32.4 → 2.33.0** (PYSEC-2026-2275 / CVE-2026-25645). Found by the new
  minimum-version audit; the installed version was already 2.34.2.
- The meme-app venv on LLM VMs now installs `Pillow>=13.0.0` instead of an unpinned Pillow.
- Removed the only audit allowlist entry (paramiko PYSEC-2026-2858). The advisory now covers only paramiko
  ≤ 4.0.0, and depl0y pins 5.0.0.

### Changed

- **Python 3.11 or newer is required.** Pillow 13 dropped Python 3.10. On Ubuntu 22.04, `install.sh` installs
  the distribution's `python3.11` and builds the backend venv with it. An existing 3.10 venv is rebuilt.
  `depl0y-update` refuses to update a 3.10 venv before changing anything, and says to re-run `install.sh`.
- **Hash-pinned lockfile.** Dependencies are declared in `backend/requirements.in`. `backend/requirements.txt`
  is now generated by `scripts/lock-deps.sh` (uv, one universal lock for Python ≥ 3.11). It pins all 97 direct
  and transitive packages with sha256 hashes. `install.sh`, `deploy.sh`, `depl0y-update` and both Dockerfiles
  install it with `--require-hashes`, then run `pip check`. `install.sh` no longer installs unpinned
  `weasyprint markdown requests` after the requirements.

### CI

- The backend tests run on Python 3.11, 3.12 and 3.13 from the lockfile.
- The lockfile must match `requirements.in`: `scripts/lock-deps.sh --check`.
- On pull requests, GitHub dependency review fails on new high or critical advisories.
- On every push, PR and the daily schedule, pip-audit checks every pin in the lockfile (all Python versions
  and platforms) and the lowest versions `requirements.in` allows. Any finding fails the job.
- A scan that checks fewer packages than expected, skips packages, or exits non-zero without findings is
  reported as a scanner failure, never as clean.
- Added `.github/dependabot.yml`: weekly update PRs for pip, npm, GitHub Actions and Docker base images.

## [2.2.123] - 2026-12-01 🧪 Every feature tested, 30+ bugs fixed

Automated tests now cover every feature in the current release, and every page of the web app. Writing them
found the bugs below; two came from read-only checks against the production cluster.

### Fixed

- **Applying Proxmox and PBS updates never worked.** Depl0y called an `apt/upgrade` API that neither
  Proxmox VE nor PBS has. Updates are now installed with `apt-get dist-upgrade` over SSH (pinned host keys)
  as a background job with its output in the task view. It never reboots, runs once per node at a time and
  is never retried halfway through. PBS needs root SSH credentials; without them the page says so.
- **Node maintenance planned moves Proxmox refuses.** Only "unavailable resources" were read from Proxmox's
  migration check, so a node refused for another reason (on the production cluster: older qemu-server on
  pve3, pve05 and pve06) was planned as a target. Every reason now blocks the target and is shown.
- **Security:** a crafted volume ID could turn a storage volume delete into a request to another Proxmox
  API path; an ISO download name and VMware disk names from a remote descriptor could write outside their
  folders. All are refused now.
- **VM hardware:** removing a disk, NIC, PCI, USB or serial device did nothing; detach-and-delete sent the
  wrong ID.
- **Containers:** snapshot create, clone, migrate, console, resize and restore all answered "Invalid action".
- **Storage:** uploads always failed and always went to ISO content; container templates and import
  images can be uploaded now.
- **Replication:** force sync and the job log called an endpoint Proxmox does not have; new jobs got IDs
  Proxmox rejects.
- **SDN:** zone and subnet options were sent and read with names Proxmox does not use (VRF VXLAN, route
  targets, DHCP ranges, DNS); subnets can be updated.
- **Firewall:** removing an IP set entry with a mask (e.g. `10.0.0.0/24`) returned 404.
- **Proxmox users:** revoking an API token did nothing.
- **Windows deployments** from an ISO that was only in Depl0y's library failed; the ISO is uploaded first now.
- **Imports:** OVF memory given in `byte * 2^30` units was read as megabytes.
- **VM OS updates:** dnf and yum header lines were counted as pending updates.
- **Time sync:** "NTP active, not yet synchronised" raised an NTP-disabled alert the fix could never clear.
- **Topology:** the network view never showed bonds or NICs, a node without VMs disappeared, failed PBS
  syncs were not drawn red.
- **Web app:** the Profile page was blank (it is where mandatory 2FA enrolment sends users); Retry on the
  VM list and expanding a Proxmox task did nothing; Save in Edit User stayed disabled; Run Backup Now
  could never start; node upgrades always reported failure; the terminal hung on "connecting" when its
  library could not be loaded.
- **Debian 13:** the installer asked for `libgdk-pixbuf2.0-0`, which Debian 13 no longer has.

### Tests

- 798 new backend tests (2152 in all) across 26 new files, every view mounted as admin and viewer, focused tests for
  the main pages, and the installer's OS detection, which now runs in CI.

## [2.2.122] - 2026-12-01 📋 Roadmap notes

No changes to the application. This release carries the roadmap and development-status updates made
after 2.2.121.

### Documentation

- **VM record reconcile:** the roadmap records the first production run (99 of 127 records marked, 28
  kept, one per live VM) and the later deletion of the marked records and the 10 rows that referred to them.

## [2.2.121] - 2026-12-01 🧹 Records of deleted VMs are recognised

### Fixed

- **Deleted VMs and reused VMIDs:** Depl0y kept a record for every deployment, including failed attempts,
  and never noticed when a VM was deleted in Proxmox or its VMID reused by another VM. A new job runs
  every 30 minutes and marks records that no longer correspond to a VM. Only one record counts per live VM:
  the newest that did not fail, matched by name, or after a rename in Proxmox by its creation time.
  Marked records are kept but ignored:
  - **Scheduled update checks and security scans** no longer log in over SSH to the IP address of a VM
    that is gone. Another machine may hold that address now, so this sent stored credentials to it.
  - **LLM pages** no longer show deleted deployments as running, or hand out their old address for a VM
    that reuses the VMID; a deployment whose VM is gone shows as `missing`.
  - **Managed-VM list, dashboard, system info and AI reports** count only VMs that exist.
  - **Adopting a VM** is no longer refused because a deleted VM once had its VMID.
- Hosts whose VM list cannot be read are skipped, so an outage never marks records.

### Upgrade notes

- The first check runs a minute after the backend starts. On installs with years of failed attempts most
  records will be marked; nothing is deleted. Each record's `missing_since` is set in the
  `virtual_machines` table.

## [2.2.120] - 2026-12-01 🔌 Unreachable PBS servers fail fast

### Fixed

- **Unreachable PBS servers:** after a PBS server fails to connect, Depl0y stops contacting it for a
  backoff period (30 seconds, doubling to 10 minutes) and fails those calls at once instead of each waiting
  for the 3-second connect timeout, twice when it logs in with a password. The outage is logged once, and
  again when the server answers. Before, a single offline PBS wrote an error every few seconds and slowed
  every page and background check that lists PBS data. **Test connection** on the PBS page always tries
  the server, even during a backoff.

## [2.2.119] - 2026-12-01 🦙 Ollama API reachable from the network

### Fixed

- **Ollama LLM VMs:** Ollama now listens on all interfaces (`OLLAMA_HOST=0.0.0.0:11434`), so the API at
  `http://<vm-ip>:11434` shown after deployment answers from other machines, like the other engines.
  It used to listen on `127.0.0.1` only.
- **Ollama settings on first boot:** the setup script now restarts Ollama after writing its service
  override. The installer had already started it, so the keep-alive, parallelism and model-path settings
  only applied after the VM's first reboot.

### Security

- **Frontend dev dependencies:** cross-spawn 7.1.2 (GHSA-ghv9-86vm-4v8m) and glob 14.0.7 for js-beautify,
  through an npm override (GHSA-qxr8-q827-836c). Both are build and test tooling only; nothing shipped in
  the web app changes.

### Upgrade notes

- Only new deployments change. To open the API on an existing Ollama VM, follow
  [docs/LLM_DEPLOY_GUIDE.md](docs/LLM_DEPLOY_GUIDE.md#access-urls). The API has no authentication: keep LLM
  VMs on a trusted network or restrict port 11434 with a firewall.

## [2.2.118] - 2026-12-01 🧩 Finish every partly built feature

Everything the 2.2.117 code audit found incomplete is now implemented. None of it has been verified on
real infrastructure yet; the [roadmap](ROADMAP.md) records each feature as implemented with automated
tests only, and production readiness is unchanged until it is seen working.

### ⚠️ Upgrade notes

- **nginx:** the updater now installs the repository's `nginx-depl0y.conf` as the active site
  (`sites-available/depl0y.conf`) and repoints the old `sites-enabled/depl0y` link, rolling back if
  `nginx -t` fails. Local edits to the old site file (TLS, for example) stop applying: carry them over first.
- **Content-Security-Policy:** the web app is now served with a strict CSP (no `unsafe-inline` or
  `unsafe-eval` for scripts). The node page's direct `wss://<node>:8006` terminal falls back to its SSH
  message; the proxied node terminal is unaffected.
- **Ceph API:** deleting a pool, OSD or CephFS now requires `confirm=<name>` (`osd.<id>` for an OSD).
  Scripts that delete pools through the API must add it.
- **PagerDuty:** built-in alerts now follow the Integrations → PagerDuty checkboxes, so backup failures page
  by default when a key is configured. Dismissing or acknowledging an alert sends `alert.resolved`.
- **VM agents:** reinstall an agent (Install button) to get the remediation check timer; older agents keep
  reporting as before.
- **InfluxDB:** settings saved by earlier versions start disabled; switch the export on explicitly.

### Added

- **OIDC single sign-on:** authorization code flow with PKCE, ID tokens validated against the provider's
  JWKS (issuer, audience, expiry, nonce, asymmetric algorithms only). Only existing accounts can sign in,
  linked by issuer and subject, or by verified e-mail when the admin allows it; TOTP and the mandatory-2FA
  policy still apply. The client secret is encrypted at rest. Setup: docs/QUICKSTART.md.
- **Power & Energy Cost page:** per-node and total draw, kWh and cost per day, month and year, measured from
  BMC history where available and otherwise estimated, each figure labelled.
- **InfluxDB export:** node, guest, storage and BMC metrics in line protocol to InfluxDB 1.x or 2.x, with a
  connection test and a Grafana dashboard (docs/grafana/).
- **Ceph:** initialise, OSD create and destroy, monitor/manager/MDS create and remove, CephFS create and
  destroy, with typed confirmations and refusals that protect quorum and data.
- **VM agent remediation:** off by default; admins can queue one of four fixed actions (apply security
  updates, apply all updates, reboot if required, restart a named service), single use, expiring after 24 h,
  fetched by the agent every ~5 minutes. The agent now reports dnf, yum and zypper updates too.
- **Scheduled AI reports:** real cron expressions, calendar-correct monthly runs, delivery to in-app,
  e-mail, webhooks and Slack.
- **Frontend tests:** a vitest suite for the API client, auth store, router guards, utilities and key views.

### Fixed

- **Cloud images:** each catalogue image gets provisioning for its OS (dnf, zypper, pacman, apk; OpenRC on
  Alpine; Ignition for Flatcar's Proxmox VE image). FreeBSD is refused; Fedora 41 (end of life, dead URL)
  replaced by 45. Ubuntu output is byte-for-byte unchanged.
- **LLM engines:** llama.cpp now downloads the chosen model and runs as a service; LocalAI loads the chosen
  model; versions and downloads are pinned and checksummed; setup progress is shown in the UI.
- **GPU passthrough:** the GPU is attached before the VM's first boot (it used to be attached after, so the
  guest never saw it). AMD drivers install from AMD's signed repositories instead of failing silently.
- **HPE iLO:** iLO 4/5/6 data parsing, IML read and clear, advertised power actions, Smart Array storage.
- **Dell PXE boot:** sends a one-time PXE boot override and then restarts or powers on; it used to send an
  invalid reset type.
- **Alerts:** PagerDuty never sent anything (it read a setting nothing wrote); resolves were never sent on any
  channel; a rule with only PagerDuty never fired; PBS sync alerts never ran (wrong import). Data that cannot
  be read now leaves an alert open instead of resolving it.
- **Ceph OSD start/stop** used endpoints Proxmox does not have.
- **Updater rollback** now restores the database as well as the code.

## [2.2.117] - 2026-11-30 📊 Separate development, testing and readiness figures

### Changed

- **The development status now reports three separate figures** instead of one: **development
  completion 93%**, **testing & validation 54%** and **production readiness 44%** across 92
  current-release features. The single figure published in 2.2.116 (44%) counted only features verified
  on a production install, so built but untested features were shown as unfinished. Implementation is
  now graded from the code (complete 100%, substantial 75%, partial 50%, early 25%, not started 0%),
  test evidence separately (production 100%, automated tests 50%, mock demo 25%), and readiness
  separately (ready 100%, limited 50%). Future work (15 features) is excluded from all three. Method:
  [docs/STATUS_METHODOLOGY.md](docs/STATUS_METHODOLOGY.md).
- **Every feature regraded from a code audit.** 35 features were built but previously counted as
  unfinished; six implemented features were missing from the inventory (host package updates, Proxmox
  access control, resource pools, scheduled VM scans, scheduled AI reports, global task bar); two
  duplicates were merged. The audit also found real gaps, now recorded: llama.cpp is built but never
  serves a model, the AMD GPU driver install cannot succeed, non-Ubuntu catalogue images get
  Ubuntu-style cloud-init (Flatcar needs Ignition), iLO support lacks HPE-specific handling, OIDC and
  InfluxDB are settings-only, PagerDuty-only alert rules never dispatch, updater rollback does not
  restore the database, and the web app is served without a CSP.
- `docs/roadmap.json` schema 2: `scope`, `implementation`, `validation`, `readiness` per feature. The
  generator rejects production validation without a date, readiness without production evidence, and
  duplicate features. Badges for the three figures are generated into `docs/badges/`.
- `.github/workflows/security.yml`: every action is pinned to a full commit SHA.
- `CLAUDE.md` holds the development instructions, including this methodology.

### Fixed

- Backend tests failed on GitHub runners since 2026-11-10: `app/services/cloud_images.py` created
  `/var/lib/depl0y/cloud-images` when imported, so `/cloud-images/setup-templates` returned 500 instead of
  403 in `test_host_scoping`. The directory is now created when a download needs it.

## [2.2.116] - 2026-11-30 🗺️ Roadmap and development status

No change to the running application; this release is documentation and repository tooling.

### Added

- **[ROADMAP.md](ROADMAP.md)** and **[docs/roadmap.json](docs/roadmap.json)**: 103 items across twelve
  categories, each graded *Complete*, *Awaiting verification*, *Partial*, *In progress*, *Planned*,
  *Blocked* or *Deferred* with the evidence behind it. An item is complete only when it has been seen
  working on a production install; built and tested code counts as awaiting verification. Deferred
  items are left out of the percentage, and the figure is rounded down.
- **Development status** near the top of the README: overall completion, a progress bar per category
  and status counts, as light and dark SVGs (`docs/dev-status.svg`, `docs/dev-status-dark.svg`) and
  as machine-readable `docs/dev-status.json`.
- `scripts/dev_status.py` (standard library only) validates the roadmap and generates all of the
  above; `scripts/tests/test_dev_status.py` tests the calculations, the validation rules, the
  generated files and the README block.
- The roadmap records one pre-existing CI failure: since 2026-11-10 one `test_host_scoping` case fails on
  GitHub runners (the cloud-images service creates `/var/lib/depl0y` on import, before the host check).
- `.github/workflows/dev-status.yml` recalculates the status on every push and pull request and
  checks that each commit changing product code either updates `docs/roadmap.json` or carries a
  `Roadmap: <item-id>` / `Roadmap: none` trailer. Stale generated files fail on a branch; on `main`
  they are regenerated and committed with a plain push through the branch ruleset. Read-only by
  default, `contents: write` only for that commit, `actions/checkout` pinned to a commit SHA.

### Changed

- README: Roadmap link in the navigation; the documentation table now lists the roadmap, node
  maintenance, the security policy and contributing; gallery count corrected to 32 views; the cloud
  image list matches the 15-image catalogue.
- `docs/FEATURES.md`: full cloud-image catalogue, and a pointer to the roadmap for what is verified.
- `CONTRIBUTING.md`: removed the step that loaded a `backend/schema.sql` that does not exist (the
  backend creates its tables itself), current test commands and project layout, and the roadmap rule
  for commits. The pull request template asks for the same.

### Removed

- `scripts/quickstart.sh`, `scripts/quick-sqlite.sh` and `scripts/install-native.sh`: installers from
  the MariaDB era that nothing referenced; `install.sh` replaced them.

## [2.2.115] - 2026-11-10 🛠️ Node maintenance preview and verified evacuation

### Added

- **Node maintenance preview.** **Maintenance** on a node in Cluster Overview now opens a read-only plan
  for every VM and container on it. Each guest gets a destination, a reason and a class: movable
  online, downtime required, blocked or unknown. The plan checks:
  - local disks (with a storage mapping when the target uses another storage ID), bind mounts, attached ISOs
  - raw and mapped PCI/USB passthrough
  - HA rules and groups, including failback towards the node, `pve-ha-lrm` and resource affinity
  - quorum with the node down, and the API token's privileges
  - vCPUs, and RAM and disk space summed over all proposed moves

  Any user with access to the host can open it.
- **Verified evacuation.** Admins carry out the reviewed plan, one guest at a time. Before each move,
  the target is checked again. A guest is skipped, never re-routed, if:
  - the target went offline or filled up,
  - the guest changed since review.

  Each Proxmox task is followed to its end, and a move counts only once the guest is seen on its
  target. A queued HA migration does not count. Failed and skipped guests are listed with their
  current location, and running the plan again is safe. Restart migrations and cold moves run only
  for guests picked explicitly. You can stop a job after the current move. Shutting the node down
  stays a separate step.
- Operator guide: [docs/NODE_MAINTENANCE.md](docs/NODE_MAINTENANCE.md).

### Changed

- `POST /api/v1/cluster/{host_id}/nodes/{node}/evacuate` now needs the `plan_id` of a preview. It used
  to queue a round-robin migration of every VM and report queued tasks as the result.

### Fixed

- The failover wizard treated a cloud-init drive on node-local storage as an attached ISO and
  offered to eject it.

## [2.2.114] - 2026-11-10 🔐 Security hardening

### Security

- Security hardening of authentication and console sessions. Upgrading is recommended.

### Changed

- **Console sessions use a one-time ticket.** The VM console, LXC terminal and node shell pages now
  ask for a short-lived, single-use ticket before opening their WebSocket. The old `?token=` socket
  parameter is no longer accepted. The **Copy WS URL** button on the VM console page was removed, since
  a ticketed URL works only once.
- **Mandatory 2FA covers every sign-in method.** While the 2FA policy applies to an account that has not
  enrolled, its API keys and console sessions are refused as well. Enrol 2FA for accounts that own
  automation API keys before turning the policy on.
- **Per-host access applies across the API.** Operators and viewers now reach only the Proxmox hosts
  granted under **Users → Host Access**: host, node and VM pages and actions, consoles, bulk actions and
  scripts, imports, LLM deployments, VM groups, tasks, the dashboard, topology, time sync, HA status,
  BMC status, recommendations and AI reports. Lists show only those hosts. Admins keep access to every
  host. Check operators' and viewers' Host Access after upgrading.
- **Infrastructure actions are admin-only.** BMC power actions, clearing BMC event logs and the BMC
  page's "Apply Updates" (an OS package upgrade on the server) for Proxmox hosts, nodes, PBS and
  standalone BMCs; evacuating a node; deleting storage volumes; creating PBS sync jobs; the VM update
  check schedule; deleting ISOs; cluster join information, Proxmox ACLs under `/pve-node/…/access/acl`
  and the Depl0y update log now need **admin**. The SSH status check (which logs into a host) needs
  **operator**. Guest-level actions are unchanged. The matching buttons are hidden for other roles.
- **Activity feeds for non-admins show their own actions.** The dashboard activity feed and audit feed
  no longer show other users' actions to operators and viewers.
- **AI reports for non-admins are per host.** Operators can create and view cluster or node reports for
  their hosts; global reports are admin-only.
- **First-use trust is easier to review.** Under Settings → TLS certificates and SSH host keys, entries
  that were trusted automatically are flagged *unconfirmed* with a banner. **Confirm** records that an
  admin checked the fingerprint. Confirming a CA-validated certificate keeps it in CA mode.

## [2.2.113] - 2026-11-09 🧹 Cleanup

### Removed

- **Serial Terminal tab on the VM console page.** It connected to `/api/v1/pve-console/ws/vm-term/…`, a
  WebSocket the backend never provided, so it always failed. The VNC Console and SPICE Download tabs are
  unchanged.

## [2.2.112] - 2026-11-09 📝 API docs

### Fixed

- **API key instructions.** The Documentation page and the API Explorer said to send API keys as
  `Authorization: Bearer dpl0y_…`. Keys actually start with `dk_` and go in the `X-API-Key` header,
  which the Profile page already showed correctly. The docs also gave a fixed 30-minute access-token
  lifetime; the login token actually lasts the configured session timeout (8 hours by default).

## [2.2.111] - 2026-11-09 🔐 Security fixes

Thanks to the mspzero.com security review (2026-11-09) for reporting these.

### Security

- **Viewers are read-only.** Several actions only checked that the caller was signed in. Now the Proxmox
  node shell (WebSocket and termproxy), deleting and pruning PBS snapshots, and deleting cloud images need
  **admin**. VM/LXC consoles (VNC/SPICE tickets, LXC terminals and their WebSockets), the other
  cloud-image actions, PBS verify/run job, ISO verify, Proxmox test/poll/reconnect, iDRAC poll, analysis
  actions and the VM update check need **operator**. `PUT /system/version`, which needed no sign-in at
  all, now needs admin.
- **TLS certificates of managed hosts are checked.** Connections to Proxmox, PBS, BMCs (Redfish) and VMware
  that don't use "verify SSL" used to accept any certificate. Each host's certificate is now recorded on
  first contact (Settings → TLS certificates) and checked on every connection, including the console
  WebSocket proxy. A host with a publicly trusted certificate must keep presenting one, so Let's Encrypt
  renewals keep working. Any other host is pinned to its exact certificate. A changed certificate is
  refused before credentials are sent and waits for an admin to approve it. The exception is a CA-issued
  renewal for the same names, which is accepted automatically and audited. A "strict" policy refuses
  unknown hosts until they are approved.
- **Tokens.** Refresh tokens are no longer accepted as access tokens. The console WebSockets now apply
  the same session-revocation check as the API. The browser keeps the access token in memory only; the
  refresh token is an httpOnly, SameSite=Strict cookie that is only sent to `/api/v1/auth`. Existing
  sessions move over on their next page load, so nobody has to sign in again. Every token now has a
  unique ID, which fixes a 500 error when two refreshes happened in the same second.
- **API-key calls are audited.** Changes made with `X-API-Key` are now written to the audit log, with
  the key's ID.
- **2FA can be required.** Security → 2FA Overview → 2FA Policy: optional, required for admins, or
  required for everyone. Users the policy covers are sent to their profile to set up 2FA before they can
  do anything else, and they can't turn it off. To avoid locking yourself out, you must have 2FA on your
  own account before you can require it.
- **Stored secrets survive a restart without `ENCRYPTION_KEY`.** Deployments that don't set
  `ENCRYPTION_KEY` / `SECRET_KEY` (anything not installed by `install.sh`) used to get new random keys
  on every start. Stored credentials then became unreadable and everyone was signed out. The keys are now
  generated once and kept in `/var/lib/depl0y/encryption.key` and `/var/lib/depl0y/secret_key`
  (mode 0600; change the directory with `DEPL0Y_KEY_DIR`).
- **The installer pins the release it installs.** `install.sh` looks up the latest release tag (or uses
  `DEPL0Y_TAG=vX.Y.Z`), downloads that tag's assets, and requires the signature's trusted comment to
  name exactly that tag. It also refuses to replace a newer installed version (override with
  `DEPL0Y_ALLOW_DOWNGRADE=1`). Before this, any older signed release served as "latest" would install.
- **Private vulnerability reporting** is enabled on GitHub, and SECURITY.md now links to it.

## [2.2.110] - 2026-11-07 🔧 Dependency update

### Changed

- **paramiko 3.5.1 → 5.0.0.** The SSH library behind VM updates, hardware/BMC SSH and the LLM VM tools
  moves to its current major release. 5.0 drops SHA-1 key exchange and GSSAPI and raises the
  group-exchange minimum to 2048 bits; depl0y uses none of these. A handshake against every pinned host,
  including the iDRAC 7 controllers, still succeeds.

## [2.2.109] - 2026-11-06 🔐 Security fixes

### Security

- **VM agent enrollment needs an admin-issued token.** `POST /vm-agent/register` used to hand an agent
  token to anyone who asked, for any existing VM ID. An administrator now creates a single-use install
  command for one VM (Linux VM Security → Enroll a VM, valid 15 minutes to 24 hours). The token is stored
  only as a SHA-256 hash, is consumed atomically (concurrent reuse registers once), expires, can be revoked,
  and fixes the VM the agent belongs to; a request naming another VM is refused. Registration, reports
  and the install script all respect the "Linux VM agent" on/off setting. Request bodies, field sizes,
  scans per report (10) and stored scans per agent (500) are capped; registration has the same per-IP
  rate limit as login, and each agent can report at most every 10 seconds. Existing agent tokens keep
  working.
- **SSH server keys are verified.** VM updates, hardware/BMC SSH and the LLM VM tools used to accept any
  server key. Each host's key is now stored and every later connection must present it; a changed key is
  refused before any password is sent and shown as pending under Settings → SSH host keys, where an admin
  compares the fingerprint, approves (rotates) or rejects it. Unknown hosts are trusted on first use by
  default, or refused until approved with the strict policy. All approvals, rejections and policy changes
  are audited. SHA-1 `ssh-rsa` stays refused on every connection.
- **OpenSSH calls are verified too.** Every `ssh`, `scp` and `ssh-copy-id` depl0y runs (deployments,
  cloud-image templates, VM import, HA-ZFS, SSH setup) checks the server key against the same store and
  policy first, then runs with `StrictHostKeyChecking=yes` against a known_hosts file built from the
  approved keys, so ssh refuses a key swapped in afterwards. A password is never sent to an unverified
  host. Hops between cluster nodes use Proxmox's own per-node keys (`/etc/pve/nodes/<node>/ssh_known_hosts`),
  and jump hosts are verified through `ProxyCommand` instead of `ProxyJump`. The old
  `~/.ssh/known_hosts` of the depl0y user is no longer read.
- Frontend dependencies: DOMPurify 3.4.17, follow-redirects 1.16.2, Vite 8.2.4 (`npm audit`: 0 issues).
  AI report HTML now also drops form controls when sanitized.
- CI: new GitHub Actions workflow runs the backend and frontend tests and a daily `pip-audit` /
  `npm audit`, reporting vulnerabilities and scanner failures separately. Accepted advisories live in
  `scripts/security/audit-allowlist.json` with a reason and review date.

## [2.2.108] - 2026-11-05 🖥️ BMCs that change address

### Added

- **BMC history**: every poll stores power state, health, power draw and maximum temperature for each
  iDRAC/iLO, kept for 120 days. A new **History** tab on each server charts power and temperature
  over 24 hours, 7, 30 or 120 days. Times when the BMC did not answer show as gaps. The tab also
  works while the BMC is down.

### Fixed

- iDRAC/iLO polling no longer stops for good when a BMC is unplugged and reconnected (or the DHCP
  server restarts) and comes back on a new address. depl0y now remembers each BMC's MAC address
  after a good poll. When a BMC stops answering, it checks the BMC's subnet (at most once every
  10 minutes), finds the MAC at its new IP, updates the stored address and polls it again. The
  check only opens a connection to port 443. It sends no credentials to unknown hosts.
- BMC heartbeat: every 30 seconds depl0y checks that each iDRAC/iLO still accepts a connection
  (no login, so it can't trip the iDRAC failed-login lockout). A BMC that stops answering shows as
  Unreachable within 30 seconds, and one that comes back is polled right away. The iDRAC page now
  refreshes every 30 seconds, and the Unreachable badge's tooltip shows when the BMC last answered.
- The iDRAC page no longer goes blank after a backend restart. The last BMC status is saved after every
  poll and loaded again at startup, so the values show while the first poll (slow on iDRAC 7) runs.
- A poll where Redfish failed but OS SSH worked was thrown away because of a missing variable.

## [2.2.107] - 2026-10-16 🗄️ HA-ZFS Wizard layout

### Fixed

- HA-ZFS Wizard: the nodes table no longer cuts off its last column on a normal desktop screen, and a
  node without any data storage is described as such (not as "0 MiB free").

## [2.2.106] - 2026-10-16 🗄️ HA-ZFS Wizard

### Added

- **HA-ZFS Wizard** (HA → HA-ZFS Wizard). It checks the replicated ZFS storage (`ha-zfs`, pool
  `hazfs` on an LVM volume per node) on every node over SSH and suggests changes, which are applied
  only when you pick them:
  - set up the pool on a node with room, and add a node's pool to the storage (or create the storage);
  - grow a pool to fit its node's own guests plus the replicas the Failover Wizard would send it;
  - a ZFS quota where the thin pool underneath cannot back the whole pool, and autotrim;
  - the boot drop-in that activates the LVM volume before ZFS imports pools;
  - a cap on the ZFS cache (ARC);
  - deleting guest volumes no guest uses any more (never preselected, and checked again just before deletion).
  It also notes what it cannot fix, such as guests too large for the pools.

### Changed

- **Failover Wizard** picks, among the nodes with the replicated ZFS storage, one whose pool has room
  for the replica (then the most free memory), instead of only the most free memory.

## [2.2.105] - 2026-10-13 🔢 No more VMID clashes between parallel deploys

### Fixed

- **Two deploys started together got the same VMID**, and the second failed with "config file
  already exists". Proxmox's next-free-ID only counts VMs that already exist, and a deploy creates
  its VM a while after asking (template build, image upload). VMIDs are now reserved inside Depl0y
  until the deploy ends (success or failure), so each one is handed out once. VM imports (from URL
  and OVF) use the same reservations, and no longer fall back to VMID 9000 when the lookup fails.

## [2.2.104] - 2026-10-13 🔐 New VMs: SSH works in about a minute, and keeps working

### Fixed

- **SSH broke for good on new Ubuntu 24.04 VMs if you connected while cloud-init was still
  running.** The setup restarted `ssh.socket`/`ssh` at the end; with socket activation that orphans
  the running sshd listener, the socket can no longer bind port 22, and every login is reset. SSH is
  now only reloaded, and only started when nothing serves it yet. Tested by logging in every 5
  seconds through a whole deploy (23/23 logins, including while openssh-server itself was upgraded)
  and after a reboot.
- **SSH and the VM's IP are ready about a minute after deploy instead of after the full upgrade.**
  The SSH password-login settings are written early in boot, cloud-init's package step only installs
  the guest agent and SSH server, and the full `dist-upgrade` runs last.
- **New VMs get their hostname.** The custom cloud-init file replaced Proxmox's own, so VMs came up
  as `ubuntu`; it now sets hostname and FQDN. SSH keys entered at deploy are now included too.
- **Passwords with YAML-special characters** (`#`, `: `, quotes) no longer break the cloud-init file;
  it is generated as real YAML instead of a text template.
- **Deleting a VM left it running in Proxmox.** depl0y sent a shutdown, destroyed without waiting,
  failed with "VM is running", then removed its own record anyway. It now powers the VM off and waits,
  destroys it (and its disks) and waits, finds the VM even if it was migrated, never destroys a VM
  whose ID now belongs to another guest, and keeps its record if Proxmox refuses.

## [2.2.103] - 2026-10-11 🧭 Failover wizard: storage not set up for a node

### Fixed

- **Failover wizard no longer calls a storage "inactive" on a node it is not set up for.** A ZFS
  storage limited to some nodes now reads "not set up for <node>: <node> needs the same ZFS pool as
  the other nodes, and <node> added to the storage's nodes".

## [2.2.102] - 2026-10-11 🔑 SSH reaches the node, not the API hostname

### Fixed

- **"SSH access not configured" when the Proxmox host is added by a public name.** SSH (cloud-image
  templates, deploy snippets, lock cleanup, VM import, setup, host SSH in the iDRAC panel) used the
  host's API hostname. If that name only forwards port 8006, port 22 can land on a different machine
  (here: the firewall), and key login fails. SSH now goes to the LAN IP of the cluster node that serves
  the API, as reported by Proxmox in /cluster/status (cached 10 minutes; falls back to the hostname).

## [2.2.101] - 2026-10-11 🔒 Dependency security fixes

### Security

- **Replaced python-jose with PyJWT 2.15.1** for login tokens. python-jose has an unpatched
  algorithm-confusion flaw (critical). Depl0y only signs HS256 tokens, but the library is gone now.
  Existing sessions stay valid: tokens are the same HS256 format.
- **SSH no longer accepts SHA-1 RSA signatures** (`ssh-rsa`) for host keys or key login, which mitigates
  CVE-2026-44405 in Paramiko (no fixed release yet). RSA keys still work through rsa-sha2-256/512;
  every Proxmox node and PBS uses ed25519 host keys.
- **Frontend dependencies updated**: dompurify 3.4.16, @vue/server-renderer 3.5.43, source-map-js 1.2.2,
  brace-expansion 1.1.21, and eslint-plugin-vue 10.11.1 (brings postcss-selector-parser 7.1.6).
  `npm audit` reports 0 vulnerabilities.

## [2.2.100] - 2026-10-11 🔁 Failover wizard explains ZFS replication

### Changed

- **Failover wizard: clearer storage guidance.** A guest on node-local storage no longer reads as
  "needs shared storage or ZFS": the wizard now says plainly that it can fail over either with shared
  storage or with ZFS replication (no shared storage needed), and that the disks just have to be moved
  onto one of them first, which the wizard does itself.
- **"No suitable storage" names the actual problem**: a ZFS storage that exists only on this node
  (replication needs the same storage ID on the failover node), one that is inactive, or one too small,
  plus how to add a ZFS storage across two or more nodes. Backup-only stores such as PBS are no longer
  listed as candidates.

## [2.2.99] - 2026-10-11 📐 HA rules on the HA page

### Added

- **HA rules management** (Proxmox VE 9). The HA page shows a **Rules** tab on VE 9
  clusters, where HA groups no longer exist: create, edit, enable/disable and delete
  *node-affinity* rules (nodes with priorities, optionally strict) and
  *resource-affinity* rules (keep HA resources together or apart). Rules made by the
  Failover Wizard are marked, and deleting one warns why it exists. On VE 8 the Groups
  tab is shown as before.
- API: `GET/POST /api/v1/pve-node/{host_id}/cluster/ha/rules` and
  `PUT/DELETE .../rules/{rule}` (writes are admin-only). Input is validated before it
  reaches Proxmox; `GET` reports whether the cluster supports rules.

### Fixed

- The Add HA Resource form's **"Migration Target Node"** was never sent to Proxmox; it
  was kept only in the browser and shown as if it were a setting. It is removed. The
  resource table's failover node now comes from real settings only: node-affinity
  rules on VE 9, the HA group on VE 8.
- HA group pickers are hidden on VE 9, where sending a group fails.

### Docs

- Feature reference and in-app HA documentation cover rules; two new gallery views
  (32 in total). The screenshot demo's west cluster now runs VE 9 with HA rules.

## [2.2.98] - 2026-10-11 🧹 Legacy HA endpoints removed

### Fixed

- **The legacy `/api/v1/ha/groups` and `/ha/resources` endpoints acted on whichever
  Proxmox host was registered first**, over root SSH (`pvesh`), whatever cluster you
  meant. Nothing in the app used them any more, so they are removed. Use the
  per-cluster equivalents, which go through the Proxmox API with the selected host:
  `/api/v1/pve-node/{host_id}/cluster/ha/resources[/{sid}]`,
  `/api/v1/pve-node/{host_id}/cluster/ha/groups[/{group}]`, and the Failover Wizard
  (`/api/v1/ha-wizard`).
- **`GET /api/v1/ha/status` now covers every active endpoint** instead of the first
  one: it returns a `hosts` list (protected guests, HA manager state, nodes online,
  quorum, or an error per endpoint) plus totals. Settings → High Availability shows one
  line per endpoint; standalone hosts show "not a cluster, HA not available".
- Removed a "Manage HA Groups — coming soon" dialog in Settings that nothing opened.

### Screenshot tooling

- `scripts/screenshots/demo/inner.sh` now stops the mock servers, demo backend and
  file server when it exits; each run used to leave all four running in its
  namespace.
- `scripts/screenshots/capture.py` only runs when executed, not when imported.

## [2.2.97] - 2026-10-11 🔧 HA page: no more broken "HA Enabled" toggle

### Fixed

- **The HA page's "HA Enabled" toggle did the opposite of what it showed.** It read its
  position from a status the backend never returns, so it always showed *on*; clicking
  it called the old `/ha/disable`, which SSHed to the **first registered host** and
  stopped and disabled the HA services on that one node. Turning it "on" always failed
  with a 422 (it demanded a `proxmox_password` it never used).
- Proxmox has no cluster-wide HA switch: `pve-ha-crm` and `pve-ha-lrm` should run on
  every node, and a guest is protected by being an HA resource. The toggle is replaced
  by **"HA services: running on N/M nodes"** for the selected cluster, read through the
  Proxmox API, and a **Start HA services** button that appears only when some online
  node is not running them (it needs quorum). There is no "disable": to stop protecting
  a guest, remove it from HA on the Resources tab or in the Failover Wizard.
- **Settings → High Availability** asked for the Proxmox root password, said it was
  "only used once", and sent it to the same broken endpoint, which ignored it. The card
  now links to the HA page and the Failover Wizard instead.

### Removed

- `POST /api/v1/ha/enable` and `POST /api/v1/ha/disable`. New:
  `GET /api/v1/pve-node/{host_id}/cluster/ha/services` and
  `POST /api/v1/pve-node/{host_id}/cluster/ha/services/start` (admin).

## [2.2.96] - 2026-10-11 🤖 Unattended signed releases

### Changed

- `scripts/release.sh` no longer insists on a terminal. It only needs one when the
  signing key is password-protected (minisign then asks for the password); with an
  unencrypted key it signs without a prompt, so releases can be scripted. It now
  refuses a signing key that is not mode 0600.
- The Depl0y release key no longer has a password; it is protected by its file mode
  on the release machine. The key itself (`minisign.pub`) is unchanged, so installs
  keep trusting it.

## [2.2.95] - 2026-10-10 🛟 Failover wizard

### Added

- **Failover wizard** (HA → Failover Wizard, or **Failover** on a VM or container
  page; admins only). Makes one guest restart on another node automatically if its
  node fails, using Proxmox's own HA manager, so failover keeps working when Depl0y
  is down. There is nothing to tune:
  - every guest is listed as Protected, Ready, Needs disk move, or with the reason
    it cannot fail over;
  - readiness checks cover cluster votes (3 nodes, or 2 and a QDevice), quorum, the
    HA service on each node, disk storage, attached ISOs, unused disks and
    passthrough devices;
  - shared storage (Ceph, NFS, iSCSI) gives failover without data loss; ZFS on two
    nodes gets a replication job every 2 minutes, and HA is enabled only after the
    first copy. Node-local LVM and directory storage cannot fail over; if the node
    has shared or ZFS storage, the wizard offers to move the disks there first;
  - the setup is fixed: one restart then one relocation, the current node preferred
    and the node with the most free memory as failover node, failback on, strict
    placement with replication, local ISOs ejected, cluster HA shutdown policy
    `migrate` if none is set;
  - the protection can be removed again from the same wizard.
  Proxmox VE 9 gets an HA node-affinity rule; Proxmox VE 8 an equivalent HA group.
- `backend/tests/test_ha_failover.py`: tests for the wizard's decisions and the
  exact Proxmox calls it makes.

### Removed

- The unused `HAWizard.vue` component. Nothing opened it, and it was built on the
  legacy `/ha/*` endpoints, which always act on the first registered host.

### Docs

- Feature reference, README, in-app documentation and the screenshot gallery (three
  new views) cover the wizard. The in-app HA page no longer lists PBS as storage for
  running guests.

## [2.2.94] - 2026-10-10 🧹 release.sh fixes

### Fixed

- `scripts/release.sh` is executable, so `scripts/release.sh` works without `bash`.
- `scripts/release.sh` removes its temporary build directory however it ends (a failed
  step, a wrong signing password, Ctrl-C), instead of leaving the package in `/tmp`.
  `--dry-run` still keeps the assets for inspection.
- A failed signing step now says that nothing was tagged or published and that it is
  safe to run again.

## [2.2.93] - 2026-10-10 🔏 Signed releases

### Security

- **Releases are signed with minisign.** Each release now has `SHA256SUMS.minisig`, a
  signature of `SHA256SUMS` made with the Depl0y release key (public key in
  `minisign.pub` and [SECURITY.md](SECURITY.md#verifying-releases)). Its trusted
  comment names the release (`depl0y vX.Y.Z`).
- **The in-app updater refuses releases that are not signed by that key**, or whose
  signature was made for a different version. The key is built into the root-owned
  updater, so a compromised GitHub account or release page is not enough to push code
  to Depl0y servers. The updater installs `minisign` if it is missing. This takes effect
  from the update after this one: this release is installed by the previous updater.
- **`install.sh` checks the signature too** before installing, and installs `minisign`.
- `scripts/release.sh` signs `SHA256SUMS` (asking for the key password), checks the
  signature and that `install.sh` and the updater carry the key in `minisign.pub`, and
  uploads the signature with the release.

## [2.2.92] - 2026-10-10 🧰 Installer prompt and docs

### Fixed

- **`install.sh`'s "reset the admin password?" prompt read from stdin.** When the
  script was piped (`curl … | sudo bash`), it read the script's own next line instead
  of the user's answer, so typing YES was silently ignored. In unattended runs it made
  the upgrade exit at the prompt. It now reads the answer from the terminal, and skips
  the reset when there is none.
- **`uninstall.sh` pointed at old copies on deploy.agit8or.net** for reinstalling and
  for its own non-interactive instructions. It now points at the scripts in this
  repository, downloaded and read before running.

### Docs

- README, `INSTALL.md` and `DEPLOYMENT.md` described installs and updates coming from
  deploy.agit8or.net. They now describe the GitHub release flow from 2.2.90: where
  packages come from, how the updater installs and rolls back, `scripts/release.sh`,
  and the backup location `/var/backups/depl0y/`.

## [2.2.91] - 2026-10-10 🔐 Keys out of the world-readable service file

### Security

- **`SECRET_KEY` and `ENCRYPTION_KEY` are no longer stored in the systemd unit.**
  `install.sh` wrote both into `/etc/systemd/system/depl0y-backend.service`, which every
  local user can read (and `systemctl show` prints). With them, a local user could forge
  admin logins and decrypt every stored Proxmox, PBS, BMC and SSH credential. They now
  live in `/etc/depl0y/config.env` (`depl0y`, mode 0600), and the unit loads that file.
- **Existing installs are moved automatically by the in-app updater.** It takes the
  `ENCRYPTION_KEY` the running backend uses, so stored credentials keep working, and
  **replaces `SECRET_KEY`**, since it was exposed: everyone has to sign in again once. If
  the update rolls back, the previous unit file and `config.env` are restored. The same
  step fixes the unit's `PATH` on installs that only had the virtualenv on it.
- If other users have shell access to a Depl0y server installed before this version,
  treat the old `ENCRYPTION_KEY` as exposed: rotate the stored Proxmox, PBS and BMC
  credentials (tokens/passwords) on the systems themselves.

### Fixed

- **Re-running `install.sh` could make stored credentials unreadable.** It only looked
  for existing keys in the unit file; on installs that keep them in
  `/etc/depl0y/config.env` it found none and generated a new `ENCRYPTION_KEY`. It now
  reads keys the way systemd does (`config.env` when the unit loads it, else the unit).

## [2.2.90] - 2026-10-10 🔐 New updater: one root entry point, verified releases

### Security

- **In-app updates no longer need broad root access.** The old updater ran
  `scripts/upgrade.sh` from `/tmp` as `depl0y`, which needed root `cp`, `rsync` and
  `chown` with any arguments, so anything running as `depl0y` could become root. Updates
  are now done by a root-owned `/usr/local/sbin/depl0y-update`, the only root command in
  the new sudo rules (`scripts/sudoers.depl0y`). It takes no paths or versions from the
  backend: it installs the latest GitHub release, checks it against `SHA256SUMS`, refuses
  downgrades, writes into `/opt/depl0y` only as the user that owns each directory, keeps a
  backup, and rolls back if the backend does not come up healthy.
- **New installs get the current release.** `install.sh` downloaded its package from this
  project's server, which was still serving v1.3.7 (end of life, with fixed critical RCEs).
  It now downloads `depl0y.tar.gz` from the latest GitHub release and checks its sha256.
  `/api/v1/system-updates/download`, used by older copies of `install.sh`, now redirects
  to the same release asset.
- **The log viewer's `journalctl` rule takes fixed arguments.** It used to allow any
  arguments as root (for example `--vacuum-time`, which deletes journals).

### Changed

- `scripts/release.sh` publishes a release: tag, `depl0y.tar.gz` with a pre-built
  frontend, `SHA256SUMS`, and the CHANGELOG section as notes.
- Update progress is logged to `/var/log/depl0y-update/update.log`.
- Existing installs: the first update to this version installs the new updater
  automatically if the server's sudo rules still allow root `rsync`. Otherwise, run
  `sudo bash scripts/install-updater.sh` once from a release, then update again.

### Fixed

- **Fresh installs had no admin login.** `install.sh` created the admin user before the
  database tables existed; `create_admin.py` failed with "no such table: users" but the
  installer still printed "admin / admin". It now creates the tables first and fails loudly.
- **Fresh installs could not run system tools.** The installer's service unit set `PATH`
  to the virtualenv only, so `tar`, `sudo` and other tools were not found (the old in-app
  update failed with "No such file or directory: 'tar'"). The unit now has a normal `PATH`,
  and the backend calls `/usr/bin/sudo` by full path.
- `install.sh` reported "v1.3.7" and stored `app_version` 1.2.5 whatever it installed. It
  now uses the version of the release it downloaded.
- Installs made with an older `install.sh` whose in-app update fails: re-run the current
  `install.sh`, which installs the new updater.

## [2.2.89] - 2026-10-10 🔒 Self-update is admin-only

### Security

- **`POST /api/v1/system-updates/apply` now requires the admin role.** Any signed-in
  user, including viewers, could start a self-update, which downloads a release and runs
  its upgrade script on the Depl0y host. Viewers and operators now get 403 "Admin
  privileges required". Checking for updates and reading the update log are unchanged.

## [2.2.88] - 2026-10-10 🔒 No local shell for cloud template SSH

### Security

- **Cloud image template creation no longer runs commands through a local shell.**
  `_create_cloud_template_automated` built four `ssh … '<script>'` command lines and ran
  them with `subprocess.run(..., shell=True)`. The remote script is now passed to `ssh` as
  a single argument instead. Every value in those scripts was already checked against a
  strict pattern, so this is defense in depth, not a fix for a known injection. The
  commands sent to Proxmox are byte-for-byte the same as before. No `shell=True` calls
  are left in `backend/app`.

## [2.2.87] - 2026-10-10 🔒 Sudoers and VM agent hardening

### Security

- **Removed two root sudoers rules from `install.sh`.** `depl0y` could run
  `/bin/bash /tmp/depl0y-update-install.sh` as root, and `/tmp` is world-writable, so
  anything able to write that file (or any code running as `depl0y`) got root. It also
  could run `/opt/depl0y/scripts/update-wrapper.sh *` as root, which runs whatever path
  it is given with `bash`. Nothing in Depl0y uses either rule any more, so both are gone
  and the unused `scripts/update-wrapper.sh` is deleted. Existing installs keep the old
  rules until `/etc/sudoers.d/depl0y` is edited by hand.
- **The VM agent no longer runs commands through a shell.** The agent script served by
  `/api/v1/vm-agent/install.sh` now calls `subprocess.run` with argument lists and does
  the old `tail`/`grep`/`cut` filtering in Python. Output is unchanged. Agent version is
  now 1.0.1; already-installed agents keep the old script until reinstalled.

## [2.2.86] - 2026-10-10 🛡️ OSS Scanner build files

### Added

- **`.oss-scanner/Dockerfile`** builds the backend (Python 3.12 venv from
  `backend/requirements.txt`) and the frontend (Node 22, `npm ci && npm run build`)
  so Anthropic's free OSS Scanner can audit Depl0y offline. It ends with a smoke test
  that imports the FastAPI app.
- **`.oss-scanner/threat_model.md`** describes Depl0y's trust levels, untrusted input
  entry points, the components that matter most, and how we rate severity, for the
  scanner to read before it starts.

No application code changed.

## [2.2.85] - 2026-10-03 ✏️ MSPZero spelling

### Fixed

- **MSPZero is spelled as one word** in the "Help Us Grow" project list and its
  share message. 2.2.84 used "MSP Zero", matching the site's `og:site_name` and
  body copy, but the owner confirms the brand is MSPZero.

## [2.2.84] - 2026-10-03 🔗 Help Us Grow: real project data

Filled in the "Help Us Grow" project list from each project's own public page
(all verified HTTP 200 on 2026-10-03) instead of leaving placeholders.

### Added

- **The rest of the MSP Zero stack** in "Discover & share our other projects":
  clientst0r, OPNMGR, St0r and rem0te, each with the description from its own
  product page and a confirmed `mspzero.com/tools/<name>` URL. Depl0y is the
  fifth tool in that stack and is omitted from the list because it is the
  current project. MSP Reboot and MSP Zero still lead the list.

### Changed

- **MSP Zero now carries its real description** — "Free, open-source tools for
  MSP documentation, firewalls, infrastructure, backups and remote support. Use
  one, several or all five." It previously rendered with no description because
  none had been confirmed. The free/open-source/MIT wording is the project's own
  claim about itself, taken from mspzero.com.
- **The canonical share URL for Depl0y is now `https://mspzero.com/tools/depl0y`**
  rather than the GitHub repo. That page is Depl0y's public product page and
  reads better when shared with someone non-technical; the repo is still used for
  "Star This Project". The shared description is now the product page's own:
  "every Proxmox cluster, and the hardware underneath it, on one page —
  self-hosted and MIT licensed."

## [2.2.83] - 2026-10-03 ❤️ Help Us Grow

A reusable "Help Us Grow" call to action: a heart button in the header that opens
a support modal built around sharing.

### Added

- **"Help Us Grow" header button** with a gentle two-beat heartbeat and a soft red
  glow. The animation is scoped to the heart glyph alone, so the button never
  changes size and cannot shift its neighbours. Below 1100px the label drops and
  the heart stands alone, keeping its accessible name via `aria-label`/`title`.
  The heartbeat is wrapped in `prefers-reduced-motion: no-preference`; under
  reduced motion the static glow remains and nothing animates.
- **`HelpUsGrowModal`** — share, other projects, GitHub, sponsor and business
  sections, in that order, with sharing first and above the fold. Keyboard
  accessible: focus moves in on open, Tab/Shift+Tab are trapped, Escape and the
  backdrop close it, and focus returns to the trigger. Scroll is locked while open
  and released on close.
- **`frontend/src/config/projects.js`** — one place for project names, URLs and
  share copy, deliberately free of app-specific imports so it can be reused across
  sibling apps. The Sponsor section is driven by `SPONSOR_URL` and is omitted
  entirely (with the remaining steps renumbered) when it is null.
- **`frontend/src/utils/share.js`** — native share sheet with per-network
  fallbacks for LinkedIn, Facebook, X and email. No new dependencies; nothing is
  posted on the user's behalf, every path opens a composer the user submits.

### Fixed

- **`copyToClipboard` reported success when a copy had failed.** It ignored
  `document.execCommand`'s boolean result and always resolved `true`, so a blocked
  copy still showed "Copied". It now returns a real success boolean and the new
  modal only shows "Link copied!" / "Message copied!" on a genuine success,
  offering a selectable textarea to copy from manually otherwise. Existing callers
  ignore the return value and are unaffected.

### Changed

- `.header-right` gap tightened from 1.25rem to 0.85rem to absorb the extra
  control without crowding; verified free of clipping and overlap at 1440, 1200,
  1100, 900 and 390px.
- The modal backdrop deliberately omits `backdrop-filter`, unlike the smaller
  shortcuts and error-boundary modals. Blurring the full dashboard stretched a
  declared 200ms dismissal to ~880ms of starved frames; without it the modal
  closes in ~300ms. A smaller radius, `will-change: opacity` and `contain: paint`
  were each measured and none helped — only dropping the blur did. The scrim is
  darkened to 0.72 to compensate.

### Notes

- Share links use `https://github.com/agit8or1/Depl0y` as the canonical public URL.
  The dashboard URL is never shared, and `depl0y.mspreboot.com` remains unused
  because it does not resolve (see docs/github-about.md).
- MSPZero is listed by name and URL only — no description has been confirmed for it.

## [2.2.82] - 2026-09-29 📦 deploy.sh reconciles the venv

### Fixed

- **`deploy.sh` now installs `requirements.txt` into the live venv.** It copied code
  and restarted the service but never touched dependencies, which is how the venv
  came to sit 7 packages behind — carrying committed-but-uninstalled security fixes
  (see 2.2.81). The step runs `pip install -r requirements.txt` followed by
  `pip check`, and is keyed off a `sha256` stamp at
  `venv/.requirements.sha256` so an unchanged `requirements.txt` costs nothing.
  `set -e` means a failed install or a broken dependency tree aborts the deploy
  *before* the service is restarted, rather than restarting onto a bad venv. The
  script also fails loudly if the venv is missing instead of silently skipping.

## [2.2.81] - 2026-09-29 🔒 Validation handler leaked credentials and 500'd

Found while redeploying `/opt` from the repo and verifying the backend against
starlette 1.x. Both bugs are pre-existing — confirmed by A/B'ing the old and new
dependency sets side by side — not fallout from the upgrade.

### Fixed

- **A malformed request body returned 500 instead of 422.** The
  `RequestValidationError` handler stringified `ctx.error` but not `input`, which
  pydantic sets to the raw request body as `bytes` when the body cannot be parsed at
  all (e.g. a form-encoded POST to a JSON endpoint). `JSONResponse` then raised
  `TypeError: Object of type bytes is not JSON serializable` *inside the error
  handler*, so the client got a 500. `input` is now dropped and `ctx` values are
  stringified.

### Security

- **The validation handler no longer logs or echoes request bodies.** It called
  `logger.error(f"Request body: {body.decode()}")` and returned pydantic's `input`
  field to the caller. On `/auth/login` that is the plaintext password, so every
  malformed login attempt wrote live credentials to journald and reflected them in
  the 422 response. It now logs only the method, path, content-type and
  content-length; the 422 keeps `loc`/`msg`/`type`, which is what makes it
  actionable. The log line also uses `request.url.path` rather than `request.url`,
  so query strings are no longer captured either.

### Operations

- **The live venv was 7 packages behind `requirements.txt`**, including the
  fastapi/starlette/python-jose bumps from 304ed13 — those security fixes had been
  committed but never installed. `/opt/depl0y` is now redeployed from the repo and
  the venv matches `requirements.txt` (`pip check` clean). Verified on
  starlette 1.3.1: startup hooks still fire, the scheduler runs, and all 96
  parameterless GET endpoints return 200/401/422 with zero 5xx.

## [2.2.80] - 2026-09-29 🔑 SSH password auth on Ubuntu 24.04

New Ubuntu 24.04 VMs came up with password logins refused, despite cloud-init being
told `ssh_pwauth: true`.

### Fixed

- **Password SSH now actually works on Ubuntu 22.04/24.04 and Debian 12 cloud images.**
  Those images ship `/etc/ssh/sshd_config.d/60-cloudimg-settings.conf` containing
  `PasswordAuthentication no`. `/etc/ssh/sshd_config` has its
  `Include /etc/ssh/sshd_config.d/*.conf` line at the *top* of the file, and sshd takes
  the **first** occurrence of a directive — so the drop-in always beat the main config.
  cloud-init's `ssh_pwauth` handling and depl0y's own `sed` both edited only
  `/etc/ssh/sshd_config`, so neither had any effect and the VM stayed key-only.

  The generated user-data now strips `PasswordAuthentication`, `PermitRootLogin`,
  `KbdInteractiveAuthentication` and `ChallengeResponseAuthentication` from every shipped
  drop-in, writes its own `/etc/ssh/sshd_config.d/00-depl0y-ssh.conf` (sorted first, so it
  wins), and only then falls back to editing the main config for images that have no
  `Include` line.

### Changed

- The sshd reload is now gated on `sshd -t`, so a bad edit can no longer leave a freshly
  deployed VM with no SSH at all. It restarts `ssh.socket` as well as `ssh`/`sshd`, since
  Ubuntu 24.04 is socket-activated.
- `systemctl enable/start ssh` falls back to `sshd` for RHEL-family images instead of
  failing the runcmd step.
- The SSH-enablement commands live in one place,
  `app.services.cloudinit.SSH_PASSWORD_AUTH_RUNCMD`, shared by `CloudInitService` and the
  `cicustom` snippet built in `deployment.py`, which had drifted apart.

## [2.2.79] - 2026-09-18 🩺 BMC poll resilience

iDRAC tiles for several hosts were blank. The root cause was a stored BMC credential
mismatch (an OS password had been saved as the iDRAC password), but the resulting run of
401s exposed two poller defects that turned a transient failure into a permanently empty
tile.

### Fixed

- **A single slow BMC no longer blanks its tile.** `run_bmc_poll`'s error handler
  overwrote the cache entry with `power_state/health/model = None`. Older iDRACs
  (iDRAC 7 especially) intermittently miss the 15s connect timeout under load, so one
  bad cycle wiped a known-good reading for the next two minutes. The handler now
  preserves the last good values and marks the entry `stale: true`, alongside a new
  `last_success` timestamp so the UI can show how old the surviving data is.
- **Redfish reads retry before giving up.** `client.get_system_info()` — the call that
  gates every other Redfish field — now runs through `_retry_bmc()` (3 attempts, 2s
  apart) instead of failing on the first miss.
- **`idrac_use_ssh` is now honored.** `try_ssh` was computed as
  `bool(idrac_hostname) and has_ssh_creds`, ignoring the flag entirely, so clearing it
  in the UI had no effect. BMC-only addresses were attempting an OS SSH login every
  cycle, burning a connect timeout each and filling the log with
  `OS SSH failed for ...: Authentication failed`.

## [2.2.78] - 2026-09-15 🔐 Dependency security update

`pip-audit` reported 18 known vulnerabilities across 7 Python dependencies. Dependabot alerts were disabled on the repository and there is no CI, so none of this had surfaced. **16 of the 18 are now fixed**; the remaining two have no published fix.

### Security
- **`python-multipart` 0.0.26 → 0.0.31** — four advisories in form and multipart parsing. `PYSEC-2026-3040` is the significant one here: `parse_form()` did not validate `Content-Length` before using it to bound its read of the request body, so a negative value turned a bounded read into an unbounded one. Depl0y accepts ISO and OVA/VMDK uploads with nginx set to `client_max_body_size 10G`, so this sat directly on a reachable path.
- **`starlette` 0.49.1 → 1.3.1** — five advisories, including unvalidated Host-header URL reconstruction and `request.form()` silently ignoring `max_fields` and `max_part_size` for urlencoded bodies. Required **`fastapi` 0.121.3 → 0.141.1**: every fix is in starlette 1.x and the old FastAPI pinned `starlette<0.51.0`, so the fix was unreachable until FastAPI dropped its upper bound.
- **`pyasn1` → 0.6.4** (now pinned explicitly) — four DoS advisories in the BER/DER decoder: unbounded recursion on nested structures, quadratic OID parsing, unbounded long-form tag accumulation. Reached through `python-jose` and `rsa`, i.e. the JWT path. Required **`python-jose` 3.4.0 → 3.5.0**, which relaxes its `pyasn1<0.5.0` cap.
- **`weasyprint` 68.0 → 70.0** — `url_fetcher`, the documented mechanism for blocking `file://` and internal hosts when rendering untrusted input, was bypassable by two write paths.
- **`pytest` 8.3.5 → 9.0.3** (dev only), which required **`pytest-asyncio` 0.26.0 → 1.4.0** to lift its `pytest<9` cap.

### Known, unfixed
- **`paramiko` 3.5.1** — `rsakey.py` allows SHA-1 (`PYSEC-2026-2858`). No fixed release exists as of this version. Used for the SSH fallback to Proxmox nodes and BMCs.
- **`ecdsa` 0.19.2** — Minerva timing attack on P-256 (`PYSEC-2026-1325`). No fixed release. Transitive via `python-jose`.

### Changed
- **Dependabot alerts and automated security fixes enabled** on the repository, so the next round of advisories arrives on its own.
- **`scripts/screenshots/demo/inner.sh` accepts `DEMO_VENV`**, so the capture rig can be pointed at a candidate dependency set instead of the installed backend's virtualenv. That is how these upgrades were verified.

### Verification
There is no test suite and no CI, so each step was validated by running the full capture rig against a throwaway virtualenv built from the new pins: real backend, real REST API, JWT login, host registration, BMC credential attach, and 27 distinct pages driven in a browser. Both runs completed 27/27 with no application errors. `pip check` reports no broken requirements.

## [2.2.77] - 2026-09-15 🔒 HTTPS everywhere for the project host

### Fixed
- **The installer downloaded its payload over plain HTTP.** `install.sh` fetched `depl0y-latest.tar.gz` from `http://deploy.agit8or.net/api/v1/system-updates/download` — an unauthenticated channel, unpacked and installed as root. Now HTTPS, which the host has served with a valid certificate all along.
- **Install documentation told users to pipe plain HTTP into `sudo bash`.** `INSTALL.md` (served live in-app by `app/api/docs.py`) and the in-app Documentation page both led with `curl -fsSL http://deploy.agit8or.net/install.sh | sudo bash`. Both now fetch the installer from the repository over HTTPS to a file, with a `less` step before running it as root — matching the README, which was corrected in 2.2.75 while these two copies were missed.
- **Nine plain-`http://` references to the project host** upgraded to HTTPS across `install.sh`, `uninstall.sh`, `INSTALL.md`, `DEPLOYMENT.md` and `Documentation.vue`. `DEPLOYMENT.md` also quoted `UPDATE_SERVER = "http://…"`, which no longer matched `app/api/system_updates.py`.

### Changed
- **`INSTALLER_VERSION` is the single source of truth for the installer version.** It was set to `1.1.0`, never read, and shadowed by a hand-edited `Version 1.3.7` string in the banner — two version numbers, one of them dead. The banner now renders the variable and stays aligned for any version length.

## [Unreleased]

### Security
- **Secret-scanned the working tree and all 294 commits of history.** No credential is present in either. Every gitleaks finding (15 in the tree, 21 across history) was inspected and is a false positive: `YOUR_TOKEN` placeholders in documentation and API-explorer examples, npm integrity hashes in `package-lock.json`, and browser storage key *names* such as `COL_PREFS_KEY = 'depl0y_vm_col_prefs'`. A targeted pass for the shapes that matter to this project — GitHub PATs, Proxmox API tokens, Fernet keys, SSH private keys, AWS and Slack credentials — also found nothing, in the tree or in history.
- **GitHub secret scanning and push protection enabled** on the repository, alongside the Dependabot alerts turned on in 2.2.78.
- **Added `.gitleaks.toml`** so local scans come back actionable instead of noisy. It allowlists only matches confirmed by inspection, and adds a `depl0y-fernet-key` rule for the `ENCRYPTION_KEY` shape this project actually uses in `config.env`. Verified in both directions: the repository scans clean, and planted canary secrets — a GitHub PAT, an AWS key and a Fernet `ENCRYPTION_KEY` — are still caught.

### Fixed
- **`SECURITY.md` led with a superseded emergency.** The policy opened with a 🚨 URGENT banner for a v1.3.8 critical RCE from December 2025 — five minor versions ago — so anyone arriving today read it as an active incident. Its "Immediate Update Instructions" were `cd /opt/depl0y && git pull`, which never worked because `/opt/depl0y` is not a git checkout; that guidance was removed from the README in 2.2.75 but survived here. The supported-versions table listed only 1.1.x–1.3.8 and said nothing about the 2.x line actually shipping.
  The policy now opens with how to report a vulnerability — the reason GitHub surfaces this file, previously buried 120 lines down — followed by disclosure policy, a corrected supported-versions table, and the v1.3.8 material kept as a historical advisory rather than a live alarm.
- **Added a "Scanning this repository" section** to `SECURITY.md` covering gitleaks, `pip-audit` and `npm audit`.

### Changed
- **`LLM_DEPLOY_GUIDE.md` moved to `docs/LLM_DEPLOY_GUIDE.md`** and linked from the README documentation table and the feature reference. It documents a shipping feature but sat unreferenced at the repository root. Added a "Choosing a model" section covering the Model Catalog tab, which post-dated the guide, and corrected "four open-source inference engines" above a five-row table that included Stable Diffusion (an image generator, not an LLM engine).

### Removed
- **Five superseded v1.3.8 security documents** — `SECURITY_AUDIT_REPORT.md`, `SECURITY_FIXES_APPLIED.md`, `SECURITY_SUMMARY.md`, `FINAL_SECURITY_REPORT.md` and `RELEASE_v1.3.8.md`. All five dated from a single day in February 2026 and overlapped heavily; they formed a closed cluster citing only each other, with nothing in the README, `docs/`, the code or the installers referencing them. `SECURITY.md` — the actual security policy, linked from the README — is unaffected.

## [2.2.76] - 2026-09-15 🩹 Header layout fix, screenshot regeneration

### Fixed
- **Command palette button overlapped the global search field's "Ctrl K" hint**, garbling the header on every screen between roughly 1100px and 1500px wide. `.header-right` was `flex: 1`, so it split the free space evenly with `.header-left` and ended up narrower than its own buttons; `justify-content: flex-end` then overflowed them out of its *left* edge and the button landed on top of the hint. It now sizes to its content (`flex: 0 0 auto`) and the slack goes to `.header-left`, whose page title already truncates with an ellipsis. Found while reviewing the published screenshot gallery — the collision is visible in all 27 images shipped with 2.2.75.
- **HA page's "HA Manager" badge never populated.** `GET /pve-node/{id}/cluster/ha/status` returned a flattened object with `master_node`, `node_status` and `quorate`, but `HAManagement.vue` looks for an entry carrying `type === 'manager'` or a `status` key — so on a perfectly healthy cluster the badge simply did not render and the event timeline showed a placeholder. The endpoint now also returns `type` and a derived `status` (`active` / `no-master` / `inactive`), using the same derivation as `GET /api/v1/ha/status`. Additive only; no existing field changed.

### Changed
- **Screenshot gallery regenerated** against this release. The 2.2.75 images were captured while the demo mock server was still running pre-fix code, so the high availability view showed a red "Status unavailable" badge that does not reflect the product. Fixed by restarting the fixture stack after editing the mocks.
- **API explorer screenshot now has an endpoint selected.** It previously photographed with an empty detail pane, which read as a broken panel rather than the page's initial state.
- **`scripts/screenshots/capture.py`** gained an `api_explorer_endpoint` action; `demo/mock_pve.py`'s `h_ha_manager_status` returns the dict shape `app/api/ha.py` and `app/api/node.py` unwrap, instead of a list.

## [2.2.75] - 2026-09-15 📖 GitHub presentation, screenshot gallery, walkthrough video

### Fixed
- **Sidebar wordmark was unreadable in the light theme.** The global `h1` rule paints headings with `--text-primary`, which overrides the colour inherited from `.sidebar`. The sidebar keeps a dark gradient in every theme, so in light mode "Depl0y" rendered dark-on-dark. Pinned `.logo` to the sidebar's own foreground colour, as `.tagline` already was. Found while capturing the light-theme documentation screenshots.
- **npm advisories resolved** — vite 5 → 8 and @vitejs/plugin-vue 4 → 6, clearing the last outstanding advisories (replaces the stale June audit PR).

### Changed
- **README rewritten around what Depl0y is for**, not a feature dump. Theme-aware SVG wordmark, five accurate badges, a hero screenshot, three benefits, a "See it in action" tour of seven images grouped by outcome, and a factual comparison with the Proxmox web interface that says plainly what Proxmox should still be used for.
- **Exhaustive feature catalogue and implementation detail moved out of the README** into `docs/FEATURES.md` and `docs/ARCHITECTURE.md`; install, permissions and BMC setup into `docs/QUICKSTART.md`. `docs/INSTALLATION.md` became a pointer — it documented a Docker Compose/MariaDB deployment that contradicts what `install.sh` produces.
- **Install instructions now point at the in-repo installer over HTTPS** (`raw.githubusercontent.com/agit8or1/Depl0y/main/install.sh`). The copy hosted at `deploy.agit8or.net/downloads/install.sh` is still installer version 1.1.5 while the repository is at 1.3.7.
- **Dead project-website links removed.** `depl0y.mspreboot.com` does not resolve in public DNS.
- **Upgrade guidance corrected.** `cd /opt/depl0y && git pull && sudo bash deploy.sh` never worked for installed users — `/opt/depl0y` is not a git checkout and `deploy.sh` is hardcoded to a development path. Documented paths are now Settings → System Updates (which reads the latest GitHub release) or re-running `install.sh`, plus a backup procedure covering `config.env` *and* the database.
- **Cloud image list corrected** (Ubuntu 20.04/22.04/24.04, Debian 11/12, Rocky 8/9 — no AlmaLinux) and the noVNC CDN dependency documented.
- **MSPReboot section now states that managed hosting and commercial support are available**, replacing wording that said no paid support existed. Self-hosting remains free and MIT licensed; pricing, tiers and response times are deliberately left to mspreboot.com.

### Added
- **`docs/SCREENSHOTS.md` — a 27-view screenshot gallery**, 13 dark and 14 light, captured at 1440×1000 at 2× device scale from the running application with the panel's own Settings → Appearance selector rather than injected CSS. Table of contents, five workflow sections, and per image a heading, theme label, route, caption, alt text and full-size link. Generated from the capture manifest so captions cannot drift.
- **Walkthrough video** attached to the v2.2.75 release: a 3½-minute 1080p30 H.264 recording with burned-in captions, a 55-second highlight cut, a poster frame and SRT/VTT caption files. Linked from the README via a clickable poster, since GitHub renders neither `<video>` nor iframes in Markdown.
- **`scripts/screenshots/` — reusable capture tooling.** `manifest.py` records route, theme, dwell, section, caption and alt text per capture; `capture.py` drives them; `build_gallery.py` regenerates the gallery; `record_walkthrough.py` and `build_video.py` produce the video deliverables. `demo/` holds an isolated fixture stack: synthetic Proxmox and Redfish responses on loopback inside a private network namespace, `example.net` names and RFC 5737 documentation addresses. Both mock servers refuse every mutating verb with HTTP 403, so a capture run cannot act on infrastructure; every run reported `off-box requests attempted: 0`. No credentials are stored — the demo password and encryption key are supplied per run and apply only to a throwaway database outside the repository.
- **`docs/github-about.md`** — repository description, website guidance and topic list for the GitHub About panel, with the applied state recorded.
- **`docs/images/github/social-preview.png`** — 1280×640 crop for GitHub's social card (upload is web-UI only; no API exists for that field).

### Removed
- **`screenshots/` (54 PNGs + README)** — captured from v1.6.0 in the light theme, no longer representative, unreferenced once the new gallery landed, and `22-idrac-dashboard.png` leaked real host names through an incompletely redacted chart.
- **`docs/USER_GUIDE.md`** — zero inbound references, described an interface that no longer exists.
- **`frontend/src/views/CreateVM.vue.backup`** — editor backup, unreferenced and not compiled.
- `.gitignore`: dropped the `!frontend/dist/` negation so the build artifact stays ignored, and added capture working files, editor backups and stray databases.
- Deliberately kept: `INSTALL.md`, `DEPLOYMENT.md`, `CLOUD_IMAGES_*.md`, `PROXMOX_API_TOKENS.md` and `docs/CLOUD_IMAGES_INDEX.md` are named by `DOCS_FILES` in `backend/app/api/docs.py` and served by the in-app Documentation viewer and its PDF export.

## [2.2.74] - 2026-06-08 🧹 Sidebar: flatten subgroups (one click, not two)

### Changed
- **Removed the click-to-expand subgroup layer** introduced in 2.2.73. Two levels of collapse (section header + subgroup header, both interactive, both with their own persisted state, subgroups auto-opening on active routes) was confusing. Every item is now reachable in a single click from its parent section — related items are still grouped visually via thin horizontal dividers (`.nav-divider`), but the dividers are decorative, not interactive. Net result: same four sections, same items, no hidden second tier.

## [2.2.73] - 2026-06-08 🧹 Sidebar cleanup: 6 sections → 4, grouped subnav, slimmer footer

### Changed
- **Sidebar consolidated**. The old layout had six sections (Overview / Compute / Infrastructure / Storage / Admin / Account) with 40+ top-level entries, including redundant or related pages sitting at the same level (Datacenter/Cluster/Federation, Hosts/Nodes/Topology, Network/SDN/Firewall, Tasks/Audit/Logs/Notifications, etc.). Collapsed to four sections — Overview, Infrastructure, Storage, Admin — with related pages grouped under inline collapsible subgroups (Datacenter, Proxmox, Networking, HA & Replication, Backup, Images & Templates, Alerts & Reports, Users, Activity, System). Subgroups auto-expand when the current route matches one of their children; otherwise their open/closed state is persisted to localStorage.
- **Deploy lifted to the top of Overview** — the wizard hub is the most frequently used jumping-off point and was previously not in the sidebar at all (only reachable via Dashboard tiles).
- **About / Docs / Support / Bug Report moved to a compact footer link strip** below the version line. They were eating a full Account section for items most users open once.
- **Profile dropped from the sidebar** (already reachable from the header user-info link). Settings moved into Admin → System alongside Integrations/API Explorer/Updates/Health/Time Sync.

## [2.2.72] - 2026-05-29 🔁 Deploy wizards auto-refresh node status

### Fixed
- **Node online/offline badges didn't refresh in the Deploy / CreateVM / DeployLLM / CreatePVEVM wizards.** Each page called `api.proxmox.listNodes(hostId)` once on host-select and never again — so if a node powered on or off, the wizard kept showing the stale state until the user manually navigated away and back. Backend detection itself was fine (poller runs every 60s and writes the correct `status` to `proxmox_nodes`). Added a 10s auto-refresh while a host is selected (skipped when the tab is hidden, cleared on unmount), merging in place so an already-clicked node card stays selected across refreshes.

## [2.2.71] - 2026-05-25 ⏱ PBS HTTP timeouts split (connect/read) so circuit breaker can actually catch

### Fixed
- **`/tasks/running` still hit the 60s axios timeout** even after 2.2.70's parallelization + budgets, because `PBSService` used a single `timeout=30` value for `requests` — meaning a TCP connect to a down PBS host blocked for 30s before raising. My 8s `as_completed` budget would `break` out of the loop, but `ThreadPoolExecutor`'s `with` block waits for *all* submitted futures to drain, so the response still stalled until the 30s connect completed. And `_PBS_UNHEALTHY` only got set inside the future's exception handler — i.e. also 30s later — so the next 5s poll cycle saw it as healthy and reproduced the same hang. Split `timeout` to `(connect=3s, read=27s)` across all PBSService `requests` calls (`_get_ticket`, `_get`, `_post`, `_delete`): the first failed call now wall-clocks at ~3s, the pool drains in ~3s, and the circuit breaker is set in time for the next poll to skip the dead host entirely.

## [2.2.70] - 2026-05-25 🛠 Tasks-bar timeout + cloud-init regen fix

### Fixed
- **"Request timed out (/tasks/running)" red toast on every page.** The endpoint is hit every 5s by the global task bar and was iterating hosts → nodes sequentially, blocking ~30s per offline node (pve2/pve3) + ~30s per unreachable PBS server. Reworked to (a) skip nodes whose DB status isn't `online`, (b) run remaining `tasks.get(source="active")` calls in a `ThreadPoolExecutor` with a 12s wall-clock budget, (c) apply a 60s circuit breaker per PBS server after a failure (`_PBS_UNHEALTHY`) with an 8s budget on the PBS leg. Endpoint now responds in well under a second when peers are down.
- **VM creation appeared to "succeed" but the VM came up with the template's stale cloud-init (wrong user/password).** After cloning, `set ide2={storage}:cloudinit` returned `500 disk image ... already exists` because the cloned template carried over the cloud-init qcow2. Replaced with detach (`unlink idlist=ide2 force=1`) → re-attach so a fresh drive is generated against the new cicustom snippet, with `cloudinit/update` API as a fallback. Any complete failure is now logged at ERROR level (was a silent WARNING) so a stale-credential VM is obvious in the logs.

## [2.2.69] - 2026-05-25 🚑 DB pool exhaustion: pages hung waiting for connections

### Fixed
- **Pages stopped loading / showed "can't connect to Proxmox" toasts** because `sqlalchemy.exc.TimeoutError: QueuePool limit of size 5 overflow 10 reached, connection timed out` was hitting in production. Many endpoints hold a DB session for the full duration of a Proxmox API round-trip, so under the dashboard's concurrent fan-out (federation summary, alerts, resources, summary, nodes…) all 15 default slots filled within ~1s and subsequent requests waited 30s then failed at the ASGI layer (visible as `anyio.EndOfStream` in the logs). Engine config bumped to `pool_size=25, max_overflow=50, pool_timeout=10` — fast-fail and 75 max slots.
- **`/proxmox/{host_id}/nodes` was making a live `cluster.status` call while holding the DB session** (the live-status overlay introduced in 2.2.67). Under concurrent load this contributed to the pool exhaustion above. Reverted to DB-only — the poller is what marks nodes offline, and to compensate for the staleness window the poll interval is dropped from 5min → 1min (`scheduler.py`). Offline detection now lands in the UI within ~60s of a node going down.

## [2.2.68] - 2026-05-25 🛡️ GeoIP whitelist UX + SW cache busting in `npm run deploy`

### Fixed
- **`npm run deploy` was skipping the service-worker cache-busting step** that `deploy.sh` performs — so a deployed `sw.js` still claimed `CACHE_VERSION = 'v29'` and browsers kept serving stale chunk hashes (Security page chunk 404'd, pages required hard refresh). `npm run deploy` now stamps `dist/sw.js` with a build timestamp before the rsync, matching `deploy.sh`.
- **GeoIP "Add Country" defaulted action to `block` even in whitelist mode**, where only `allow` rules matter — so naïvely adding a country in whitelist mode did nothing. The modal now defaults to the action that's actually enforced in the current mode (`allow` in whitelist, `block` in blacklist), the header / button labels reflect the mode, and a warning box flags the dangerous "whitelist enabled with zero allow rules" state (which silently does nothing — Proxmox stays open).
- **GeoIP Mode description was vague** — the new copy says explicitly what each mode does ("block *everyone*; only countries listed below are allowed in").

## [2.2.67] - 2026-05-25 🩹 Deploy UX: live PVE status, longer timeout, GeoIP layout

### Fixed
- **Powered-off Proxmox nodes were shown as "online" in the deploy wizards.** `get_node_resources` hardcoded `status="online"` and the poller only updated nodes whose per-node API call succeeded, so a downed peer kept its last-known status forever. The poller now consults `cluster.status` first (which still works while one node is down — peers report it), explicitly marks unreachable nodes `offline`, and the `/proxmox/{host_id}/nodes` endpoint overlays a fresh `cluster.status` check (cached 30s) so the UI doesn't wait 5 min for the next poll cycle.
- **You could still click an offline node in `CreateVM`, `DeployLLM`, and `CreatePVEVM` wizards** — leading to a 30s hang on the downstream `loadStorage` / `loadNetwork` calls and a "Request timed out" toast. Offline cards are now grayed out, the dropdown disables them, and `selectNode` aborts with a warning toast.
- **Red "Request timed out" toast boxes on otherwise-healthy slow calls.** Global axios timeout bumped 30s → 60s (many Proxmox-proxied endpoints legitimately take longer than 30s on busy clusters), and the toast now names the path so it's clear which call timed out.
- **GeoIP tab layout misalignment.** `.section-body` had `padding: 0 1.5rem` on top of the already-padded `.card`, so settings rows sat further in than the rules table directly below them. Removed the redundant horizontal padding (also improves IP Access Control / Sessions tabs which share the pattern), added `flex-wrap` to setting rows so the Lookup input/button can wrap on narrow viewports, and made `.lookup-row` flex-based instead of a fixed 280px so it adapts on mobile.

## [2.2.66] - 2026-05-01 🚨 vm_unexpected_stop: auto-resolve + wider task filter

### Fixed
- **`vm_unexpected_stop` alert lingered forever** even when the VM was already running again (no auto-resolve path). The engine now acks any active alert for a VM as soon as it observes `status="running"` on the next tick, and clears the cooldown so a future genuine stop will fire again immediately.
- **Detector misclassified legitimate operations as "unexpected"** — the task-type keyword filter only matched `stop` / `shutdown` / `halt`. Reboots, migrations, snapshot/clone/backup/restore/template/destroy operations all transiently leave the VM in a stopped state without any of those keywords appearing. Filter widened to also match `reboot`, `reset`, `migrate`, `backup`, `vzdump`, `restore`, `snapshot`, `rollback`, `clone`, `template`, `destroy`. Time window widened from 5 → 10 minutes, and currently-running tasks of any age are also accepted (a 30-min migration shouldn't trigger this alert mid-flight).

## [2.2.65] - 2026-04-30 🛠️ Guest-agent endpoint 500-proofed

### Fixed
- `GET /pve-vm/{h}/{node}/{vmid}/guest-agent` returned 500 for VMs whose `get-fsinfo` / `get-users` reply contained a string entry where a dict was expected (`'str' object has no attribute 'get'`). Endpoint now skips non-dict entries in those list comprehensions and is wrapped in a final try/except so any future malformed sub-response also returns the standard `{available: false, data: null, error: ...}` shape instead of bubbling a 500. Console no longer logs an error per affected VM.

## [2.2.64] - 2026-04-30 🌐 VM list: live IP + Details

### Added
- **IP Address column** on the Managed VMs tab (the All Proxmox VMs tab already had one but only regex-matched the description). Both tabs now read **real IPs** from the QEMU guest agent — first non-loopback IPv4 of the first interface, with `+N` suffix and full list on hover when there are multiple. Falls back to the description-regex behaviour when the agent is unreachable.
- **Per-row Details button** on both tabs — opens the VM detail page directly. Clicking the VM name still works the same.
- Client-side IP cache with 60 s TTL and parallel fetch (chunks of 8) to keep the list quick.

## [2.2.63] - 2026-04-27 🔗 Top-level Add Node button

### Added
- **`+ Add Node` button alongside `+ Add Datacenter` in the page header.** From the top level: pick the target cluster from a dropdown, pick a standalone host from a dropdown, root password — done. Disabled with a clear tooltip when there are no eligible standalones or no multi-node clusters yet.
- The same modal is reused from the per-cluster `+ Add Node` button on each cluster card; the cluster picker is hidden when the cluster is already known.

## [2.2.62] - 2026-04-27 🔗 Streamlined cluster join + remove

### Added
- **`＋ Add Node` and `－ Remove Node` buttons** sit directly on every cluster's info row (next to the node count) — no longer buried in the More menu.
- **Add Node Wizard**: from a cluster card, pick a standalone host from a dropdown of *available* standalones, enter root password, click Join. Fingerprint + cluster node address are auto-fetched and tucked under "Advanced" (only override if the join fails). Success polls cluster status until the new node appears, then auto-deletes the standalone host entry.

### Changed
- **Remove Node modal** now loads the live cluster node list from `/cluster/{id}/status` and presents a dropdown — no more typing the exact node name. Cluster master is auto-disabled in the picker (you can't remove the box you're running the unjoin from).
- **Join Cluster modal** stripped of instructional copy and form hints. Required fields collapse to *Cluster + Root password*; fingerprint/addr live under an "Advanced" disclosure that's only shown after a cluster is selected.

## [2.2.61] - 2026-04-27 🧹 Host card actions: zoom-tolerant layout

### Fixed
- **Action row still overflowed at higher browser zoom** even after the previous consolidation. Restructured into two rows: `Open Cluster` as a full-width primary CTA on its own line, and a compact **icon-only** secondary row (PVE UI · Details · ⚡ Power · ⋮ More) that fits at any zoom level. Power state is now a colored dot (green/red/amber) instead of a text badge — same info, no chance of wrapping. All actions keep tooltips with full text labels.

## [2.2.60] - 2026-04-27 🧹 Host card action row cleanup

### Fixed
- **Host-card action row was 10 buttons wide and overflowed**, with the Power-button label wrapping ("⚡ Power" / "Mixed" stacked on two lines). Reduced to four primary buttons in the row — `Open Cluster`, `PVE UI`, `Details`, `⚡ Power` — with `Edit` / `Test` / `Poll Now` / `Join Cluster` / `Unjoin Node` / `Delete` consolidated into a single `⋮ More` dropdown. Power-button label and state badge now `nowrap` so they always sit on one line.

## [2.2.59] - 2026-04-27 ⚡ iDRAC page power menu + PBS polling fixes

### Added
- **Power dropdown on the iDRAC/iLO Management page**, in the always-visible status row of every server card. Same six actions as the host/node cards (On / Graceful Off / Force Off / Graceful Restart / Force Reset / Power Cycle), routed to the right backend per server type (`pve` / `pve_node` / `pbs` / `standalone`). Teleported with auto flip-up.

### Fixed
- **PBS servers without iDRAC (e.g. `pbs2`, a VM) were being added to the BMC poll cycle** because `idrac_hostname.isnot(None)` only excludes SQL NULL — the empty-string column slipped through. Filter now excludes both NULL and `""`. Also drops cache entries that no longer correspond to a configured BMC, so old polls of cleared rows stop showing stale "error" entries.
- **`pbs1` Redfish reads were timing out** at the new 8s per-call cap (its iDRAC takes ~5–6s for the first response on cold connections, plus thermal/power calls that can each push past 8s individually). Bumped the per-call timeout back up to 15s — still well below the original 20s, but enough headroom for slower BMCs.
- **Dashboard alerts overflow** when a backup audit log entry includes a long termproxy command. Title truncates to one line with ellipsis; detail clamps to 2 lines; full text accessible via hover tooltip.

## [2.2.58] - 2026-04-27 ✎ Manual model override for older iDRAC + offline-node task tolerance

### Fixed
- **All per-node Proxmox endpoints now tolerate an offline target node** instead of bubbling 500s into the dashboard console. Extracted `_is_offline_error()` helper in `node.py` matching `no route to host` / `connection refused` / `timed out` / `name or service not known` / `unreachable` / `network is unreachable`, and applied it to `/nodes/{node}/status`, `/vms`, `/lxc`, and `/tasks`. Offline shape: status returns `{status: "offline", error: ...}`, vms returns `{vms: [], containers: [], offline: true}`, lxc/tasks return `[]`. Other failure modes still 500.

### Background
- Confirmed against pve2 (iDRAC 7, R730xd): the BMC literally does not expose `Model`, `SystemPID`, `SystemID`, or any Dell OEM model field via Redfish — every endpoint returns blank or whitespace. iDRAC 7 firmware predates the Dell Redfish OEM extension that newer boxes use. Auto-detection isn't fixable for these — there's no field to read.

### Added
- **Manual model override** (admin only) via the new `🖥 ✎` pencil button on every host and node card. Sets `system_settings.model_override:<cache_key>` and instantly applies to the live BMC cache so the chip updates without waiting for the next poll. Auto-detected value is preserved as `auto_model` so we can restore it by clearing the override. New `PUT /api/v1/idrac/model-override/{cache_key}` endpoint backs it.
- Pre-seeded `model_override:pve_node:1` = `Dell PowerEdge R730xd` so pve2 reads correctly out of the gate.

## [2.2.57] - 2026-04-27 ⚡ Faster BMC refresh + SystemID-based model lookup

### Fixed
- **pve2 (and other 13G hosts) still showed `Dell PowerEdge (13G)` after a fresh poll** because the OEM `SystemPID` field is empty on iDRAC 8 too. The poll already retrieves Dell's `SystemID` (e.g. 1575 → `0x0627`) — same key the PCI lookup table is indexed by — but it was only stored, never used for model resolution. Now `get_system_info()` runs `lookup_dell_model_from_pci(SystemID)` before falling back to the generation label, so 13G boxes resolve to their actual PowerEdge model directly from Redfish — no Proxmox PCI query, works even when the host OS is offline.

### Improved
- **Redfish per-call timeout reduced from 20s → 8s**, so an unreachable BMC fails fast instead of stalling the whole poll cycle. Combined with the existing 10-worker thread pool, a slow/dead BMC now caps at ~8s rather than 20s.
- **"Refresh All" / "Poll" / changing the poll interval all now drive a continuous cache re-fetch** (every 1.5s for up to 20s) instead of two fixed checkpoints, so the UI updates as soon as each individual BMC poll finishes rather than waiting for the slowest one.

## [2.2.56] - 2026-04-27 ⚙️ Configurable BMC poll + Dell OEM model fallback

### Added
- **BMC poll interval is now user-configurable.** New `BMC poll: [1/2/5/10 min]` selector in the Cluster Nodes header (admin only); default stays at 2 min. Persisted in `system_settings.bmc_poll_interval_minutes`. Backend exposes `reschedule_bmc_poll()` which `PATCH /api/v1/system/settings` calls live, so the new cadence takes effect without a backend restart and a fresh poll is queued immediately.

### Fixed
- **Server model showing `Dell PowerEdge (13G)` instead of the actual model on iDRAC 8 / 13G boxes (e.g. pve2).** Redfish returns blank `Model` on those boxes; we now read `Oem.Dell.DellSystem.SystemPID` from the System resource (the human-readable PowerEdge name iDRAC emits as an OEM extension) before falling back to the manager-generation label. Also extended the PCI lookup to cover host-level (`pve:`) entries, not just `pve_node:` ones, and log unknown Dell subsystem IDs at info-level so the lookup table can be extended for any model that's still missing.

## [2.2.55] - 2026-04-27 ⚡ PVE OS shutdown/reboot + layout cleanup

### Added
- **Two-section power menu on every host + node card.** Top section runs through the **Proxmox OS** (`/api/v1/pve-node/{host}/nodes/{node}/status/{shutdown|reboot}` → `pvesh /nodes/{n}/status` `command=shutdown|reboot`) — works while the OS is alive but cannot turn a fully-off machine back on. Bottom section runs through the **iDRAC/BMC** (existing `/idrac/.../power/{action}`) — the only path that can power on a dead box, plus force-off / reset / power-cycle when the OS is unresponsive. When the host has no iDRAC configured, the bottom section is replaced with a hint pointing at Edit.
- New backend endpoint `POST /api/v1/pve-node/{host_id}/nodes/{node}/status/{command}` (admin-only, accepts `shutdown` or `reboot`).

### Fixed
- **Proxmox Hosts page layout overflow.** Action button row now wraps cleanly on narrow cards; long version/model chips truncate with ellipsis instead of pushing content outside the card; node header wraps the model chip below the node name when there's no horizontal room.

## [2.2.54] - 2026-04-27 ⚡ Power controls on host + node cards

### Added
- **Power dropdown on each Proxmox host card** (when host iDRAC is configured): Power On / Graceful Shutdown / Force Power Off / Graceful Restart / Force Reset / Power Cycle. Current power state shown as a badge on the trigger button.
- **Same dropdown on each node card** in the Cluster Nodes section, when that node has its own iDRAC configured (uses `POST /idrac/node/{id}/power/{action}`).
- Destructive actions (everything except Power On) prompt before executing. After any action, the BMC poll is kicked and the cache re-read so the state badge updates without needing another click.
- Menu uses `<Teleport>` + auto flip-up so it isn't clipped by the card or container — same pattern as the VM more-actions fix.

## [2.2.53] - 2026-04-27 🛠️ Poll Now triggers BMC refresh

### Fixed
- **"Poll" / "Refresh All" on Proxmox Hosts didn't pick up missing iDRAC-sourced data quickly.** Both buttons fetched the Proxmox node list but didn't kick the BMC poller, so server model / health / firmware fields stayed stale until the next scheduled BMC pass. Both now fire `POST /api/v1/idrac/poll` in parallel and re-read the cache at +2s and +8s (covers fast and slow iDRACs).

## [2.2.52] - 2026-04-27 🛠️ VM dropdown clip fix + task progress/ETA polish

### Fixed
- **Virtual Machines page — "More actions" dropdown was clipped when the list was filtered.** `.table-container` has `overflow-x: auto`, which (per CSS spec) forces `overflow-y` to behave as `auto` too — so the absolutely-positioned `.more-menu` got cut off below the shrunken container. The three menu instances now render via `<Teleport to="body">` with fixed positioning computed from the trigger button's bounding rect, with auto flip-up when there isn't room below. Closes on scroll/resize.
- **Floating task detail modal — "Started 1/21/1970" timestamp.** PVE/PBS-sourced tasks emit `started_at` as Unix seconds while depl0y-tracked tasks emit ISO strings; `new Date(seconds)` interpreted the number as milliseconds. New `toDate()` helper detects numeric epochs (< 1e12 → seconds, ≥ 1e12 → ms) and converts correctly. Same fix applied to `Tasks.vue`.
- **Task progress jitter — bar moved backwards between polls.** `progress_for_external` fell back to a time-based estimate whenever the log parser returned `None`, so a transient parse miss could drop progress below the previously-cached value. Now keeps the last-known parsed value when a poll fails to produce a percentage.
- **Interactive tasks no longer show a fake progress bar.** `vncshell` / `vncproxy` / `spiceshell` / `spiceproxy` / `termproxy` return `progress: null`; the bar hides instead of pretending to track an interactive session.
- **Stale console sessions no longer linger in the floating task bar.** PVE leaves `vncshell` / `vncproxy` / `spiceshell` / `spiceproxy` / `termproxy` UPIDs in "running" state long after the user closes the console tab; `/api/v1/tasks/running` now filters those types out so they don't accumulate in the running list.

### Added
- **ETA + Elapsed in the floating task detail modal**, computed from progress rate. Durations now format as `Xd Yh Zm` / `Xh Ym` / `Xm Ys` / `Xs` everywhere (running list, detail KV, Tasks page).
- **Server model chip on each Proxmox host card** (e.g. `🖥 Dell PowerEdge R730xd`) — visible without expanding the node list. Sourced from the BMC poll cache; falls back to the host-level entry, summarises as `Mixed (N models)` for clusters with non-identical hardware, and is hidden when no model has been collected yet.
- **Per-node server model chip in the Cluster Nodes section** of the Proxmox Hosts page — same data source, on every node card next to the node name.

## [2.2.51] - 2026-04-27 🛠️ Floating tasks PBS-task fix + Proxmox Hosts shows server model

### Fixed
- **Floating tasks panel was firing `GET /api/v1/tasks/null/localhost/.../log` for PBS tasks** and getting 422s in a tight loop. PBS-sourced tasks have `host_id: null` (correctly — they aren't on a Proxmox host) and a `server_id`, but `GlobalTaskBar.vue` was still routing them through the PVE `/tasks/{host_id}/...` path. Now routes by `task.source`: PBS tasks go through `/pbs-mgmt/{server_id}/tasks/{upid}/log` (which returns a flat `string[]`), PVE tasks keep the existing `{lines: [...]}` shape — handler normalises both.
- The Stop button is hidden on PBS tasks in the floating panel and the detail modal (PBS doesn't expose a stop endpoint via depl0y; the button would have failed the same way the log fetch did).

### Added
- **Proxmox Hosts → server model column.** Each node row now shows the server model (e.g. `Dell PowerEdge R730xd`) next to the node name, sourced from the BMC poll cache (`pve_node:{id}` entries from `/api/v1/idrac/status`). Empty when the BMC poll hasn't run yet or the node has no iDRAC configured.

## [2.2.50] - 2026-04-22 🔐 Security hardening pass

Comprehensive CVE + static-analysis scan across the codebase; everything critical or high-severity fixed in this release. No functional regressions expected — if something breaks, the most likely cause is a tighter input validator rejecting data the old code silently accepted.

### Dependency CVEs patched
- **python-jose 3.3.0 → 3.4.0** — `PYSEC-2024-232` (algorithm confusion) and `PYSEC-2024-233` (JWT-bomb DoS). Would have let a single crafted token hang a worker or bypass signature checks.
- **starlette 0.46.2 → 0.49.1** — `CVE-2025-54121` (event-loop block on large multipart) and `CVE-2025-62727` (`Range`-header quadratic-time ReDoS, unauth CPU exhaustion). Required bumping **fastapi 0.115.12 → 0.121.3** (starlette is a transitive dep).
- **weasyprint 66.0 → 68.0** — `CVE-2025-68616` SSRF-bypass via HTTP redirect; the PDF export path could have been steered at `169.254.169.254` metadata.
- **python-dotenv 1.1.0 → 1.2.2** — `CVE-2026-28684` symlink-follow arbitrary-file overwrite in `set_key`.
- **defusedxml 0.7.1** added (OVF parsing; see below).

### Command-injection fixes — `services/deployment.py::_create_cloud_template_automated`
- All shell-interpolated values (`host.hostname`, `node.node_name`, `storage`, `cloud_image.filename`, `node_ip`) now pass through strict regex validators at function entry; a malformed value raises `ValueError` instead of reaching the shell.
- `scp` upload converted from `subprocess.run(shell=True)` + f-string to an argv list.
- Boundary validation added to `CloudImageCreate` / `CloudImageUpdate` (`api/cloud_images.py`) — filename must match `[A-Za-z0-9._-]{1,255}`, `download_url` must be `http(s)://`. These are the fields that fed the shell in the first place.

### OVA/OVF import hardening — `services/vm_import_service.py`
- **ZipSlip / TarSlip** fixed. `extract_ova()` no longer calls `tarfile.extractall()` / `zipfile.extractall()` blindly. New `_safe_tar_members()` / `_safe_zip_members()` iterators drop any entry whose resolved path escapes the extract dir, plus symlinks / hardlinks / device files / absolute paths. A malicious OVA can no longer overwrite `/etc/passwd` or drop files under `/opt`.
- **XXE** fixed. OVF XML is now parsed via `defusedxml.ElementTree.parse` (external-entity / DTD attacks disabled). Stdlib `ET` is kept only for type hints.

### Authentication / authorisation
- `GET /api/v1/system/info` now requires authentication (was unauth; leaked app version + name).
- `POST /api/v1/setup/cloud-images/enable` and `POST /api/v1/setup/proxmox-cluster-ssh/enable` now require `require_admin` (were `get_current_user`; any signed-in viewer could trigger package installs + SSH-key exchange on Proxmox hosts).

### CORS is now configurable
- `BACKEND_CORS_ORIGINS` reads from a new `CORS_ORIGINS` env var (comma-separated). Set it in `/etc/depl0y/config.env`:
  ```
  CORS_ORIGINS=https://deploy.example.com,https://panel.example.com
  ```
  Localhost dev entries remain in place so `npm run dev` keeps working. The old wildcard `allow_methods=["*"]` / `allow_headers=["*"]` with `allow_credentials=True` — an invalid spec combination — is replaced by an explicit allowlist.

### Frontend XSS
- `AIReportDetail.vue` sanitises `report.rendered_html` through **DOMPurify** before `v-html`. LLM-produced markup can no longer smuggle `<script>` / inline event handlers / `javascript:` URLs into an admin session.

### Ancillary fix discovered during smoke tests
- `RequestValidationError` handler now stringifies the raw `ValueError` in `ctx.error`; pydantic-v2 includes the exception object, which broke `JSONResponse` serialisation (422 turned into 500 when a validator fired). Affected any endpoint using pydantic `field_validator` — now fully visible.

### Still open (deferred — cost/benefit or bigger change)
- JWT tokens remain in `localStorage`. Moving to an HTTP-only cookie flow is a bigger refactor; flagged, not shipped.
- `/vm_import_service.py` upload dir is still `/tmp/depl0y-imports` — hardcoded, low-risk on a single-tenant host.
- `paramiko.AutoAddPolicy()` still in use in `ssh_hw.py` + `updates.py` — acceptable for a first-contact panel that owns the inventory, flagged as known-accepted.
- 6 npm moderate advisories (vite / esbuild / vis-network / uuid) — all dev-time or low-impact; tracked.

## [2.2.49] - 2026-04-22 🛠️ Floating tasks show PBS jobs + HA status fixes

### Fixed
- **Floating Running Tasks now shows PBS jobs.** `/tasks/running` only polled PVE clusters; PBS-fired sync / verify / GC / prune / backup jobs returned a UPID but never appeared in the floating panel. Now polls every active PBS server via `/nodes/localhost/tasks?running=1` and merges results with PVE + tracker entries.
- **PBS task progress** — time-based estimate (capped at 50 %) for sync / verify / GC which can run for hours, so the bar never lies.
- **HA Manager Status no longer shows "No Master / 0 ⁄ 0".** `/pve-node/{host}/cluster/ha/status` was returning PVE's wrapper with `manager_status` nested, but the UI reads `master_node` / `node_status` at the top level. Flattened the response and added `quorate`, `nodes_online`, `nodes_total`.
- **`/api/v1/ha/status`** — replaced the SSH + `pvesh` path with proxmoxer, and now surfaces `master_node`, `nodes_online`, `nodes_total`, `node_status` alongside `enabled` / `protected_vms` / `quorum`.

## [2.2.48] - 2026-04-22 🕰️ Time Sync audit + remediation

### Added
- **New admin page `/time-sync`** — single-pane audit of clock + NTP state across every PVE node, PBS server, and iDRAC/BMC in the fleet.
  - Summary tiles: Total · OK · Drifting · Unreachable · NTP-enabled · NTP-disabled · NTP-unknown.
  - Matrix table: Target · Kind · Address · Local Time · Drift (colored by magnitude) · NTP state · NTP servers · Actions.
  - Per-row **Fix** button and a top-right **Fix All Drifting** batch action (admin only, with confirm).
  - Settings modal: configurable default NTP server + drift threshold (stored in `system_settings`).
- **Probe strategy per target kind:**
  - **PVE nodes** — `pve.nodes(x).time.get()` + SSH `chronyc tracking` / `timedatectl status`.
  - **PBS** — SSH into `PBSServer.hostname` using stored OS creds; parses `chronyc sources` / `timedatectl`.
  - **iDRAC / BMC** — Redfish Manager `DateTime` + `NTPConfigGroup.*` attributes.
- **Remediation:**
  - **PVE / PBS** — SSH: `timedatectl set-ntp true`, restart `chrony` / `systemd-timesyncd`, `chronyc makestep` to force immediate step.
  - **iDRAC** — PATCH `/Managers/iDRAC.Embedded.1/Attributes` with `NTPConfigGroup.1.NTPEnable=Enabled` + `NTPConfigGroup.1.NTP1=<server>`.
- **Scheduled drift check** — new apscheduler job `run_time_sync_drift_check` runs hourly. Fires alert (rule_key `time_sync:<kind>:<id>`) when drift > threshold or NTP disabled; auto-acks when drift clears.
- 30-second in-memory cache on `/status` so opening the page is instant after the first load.
- Endpoints: `GET /time-sync/status`, `POST /fix`, `POST /fix-all`, `GET|PUT /settings`.

### Changed
- **PBS Servers / Storage Servers labels restored** — v2.2.47 shortened them to "PBS" and "Storage"; that was too ambiguous next to the overview pages. Back to explicit labels.

### Live state (for reference)
- 13 targets detected: 5 PVE nodes + 2 PBS + 5 node iDRACs + 1 PBS iDRAC.
- 6 OK / 6 drifting / 1 unreachable.

### Known limitations
- API-token-only PBS entries can't be SSH'd from depl0y; NTP state shows unknown. Add username+password to the PBS record to enable.
- HPE iLO remediation not implemented (attribute path is Dell-specific). Dell iDRAC fully supported.
- First probe is slow (~60s) when BMCs are unreachable — bounded by TLS timeouts; 30s cache covers subsequent visits.

## [2.2.47] - 2026-04-22 🧹 Condensed sidebar menu

### Changed — sidebar cleanup
The menu had grown to **46 items**. Trimmed and reorganized:

- **Overview** (5 → 5): moved Federation behind admin-only (rarely used by daily operators).
- **Compute** (6 → 5): removed `VM Management` from the sidebar (route still exists, but it duplicated the `/vms` list; users get the same via the VM detail row). Renamed `VM Groups` → `Groups`.
- **Infrastructure** (9 → 9 but re-ordered): grouped by frequency of use: Proxmox Hosts / Nodes / Topology / iDRAC at the top; HA / Replication / Network / SDN / Firewall below. `Node Monitor` → `Nodes`. `HA Management` → `HA`.
- **Storage** (7 → 7): re-ordered to put aggregated views (Storage, PBS) first, then operations (Backup, Snapshots, Images). `PBS Management` → `PBS`. `Storage Management` → `Storage`.
- **Admin** (14 → 7 top-level + 7 behind "More ›"): surfaced the ones operators actually click daily (Alerts, Reports, Updates, Security, Linux Security, Users, Health). Moved rarely-used items into a collapsible **More** subsection (Audit Log, System Logs, Notifications, PVE Users, Integrations, API Explorer, Analysis).
- Dropped `Alert Rules` i18n key in favor of just `Alerts`, `Analysis` kept under More (Reports is the primary place now).

Net: **46 items → 25 visible + 7 behind More**. Section structure and persistence of collapsed state unchanged.

## [2.2.46] - 2026-04-22 🏃 PBS Run Now — correct /admin/ path

### Fixed
- **Run Now on any PBS job returned 502.** Backend was POSTing to `/config/sync/{id}/run` — which PBS 4.x returns 404 for. Run actions live under `/admin/<type>/{id}/run`. Same story for verify and prune jobs: `/config/verify/{id}/run` 404s, `/admin/verify/{id}/run` works.
- `PBSService.run_sync_job` no longer passes a `sync-direction` query param — PBS's admin endpoint rejects it with `schema does not allow additional properties` and infers the direction from the stored config.
- `POST /api/v1/pbs-mgmt/{id}/jobs/{job_id}/run` for sync / verify / prune all route through `/admin/...`.

### Verified
- POST against pbs1's push job `s-cd228a39-4d1d` now returns 200 with a fresh UPID: `UPID:pbs1:...:syncjob:PBS2...:root@pam!depl0y:`.

## [2.2.45] - 2026-04-22 📤 PBS push-sync jobs finally visible

### Fixed
- **Push-direction PBS sync jobs were invisible.** PBS 4.x split sync config by direction: `GET /config/sync` returns only **pull** jobs by default; push jobs require `?sync-direction=push` (or `all`). pbs1's hourly `backup → PBS2:PBS2` push job (`s-cd228a39-4d1d`, last state OK) was therefore never returned to depl0y.
- `PBSService.get_sync_jobs()` now fetches with `?sync-direction=all` first (falls back to both explicit pulls for older PBS), deduplicates by `id`, and exposes each job's `sync-direction` field to callers so the UI/alert engine can branch.
- `run_sync_job(job_id, direction)` passes the direction through to the PBS run endpoint — push-direction jobs were previously rejected by the run call.
- API `POST /pbs-mgmt/{id}/jobs/{job_id}/run` introspects the job's direction before triggering so a Run-Now on a push job works.

### Added
- **Create Sync Job modal** now has a **Direction** selector (Pull / Push). Labels on datastore fields flip accordingly (Local = destination for pull, source for push). Push requires PBS ≥ 3.3 on both ends.

### Verified
- Live response on pbs1 now includes the push job: `{"id":"s-cd228a39-4d1d", "sync-direction":"push", "store":"backup", "remote":"PBS2", "remote-store":"PBS2", "schedule":"hourly", "last-run-state":"OK"}`.

## [2.2.44] - 2026-04-22 🏷️ Topology custom labels + sync diagnosis

### Added
- **Right-click any node on the Topology graph to set a custom label.** Prompts for the new label; blank input restores the auto-generated one. Stored client-side in `localStorage` under `depl0y.topology.labels` — survives reloads. A small hint lives under the View toggle.

### Clarified (not code)
- **PBS sync jobs from pbs1 → pbs2 don't exist at the PBS level.** Verified both servers directly with ticket-auth:
  - pbs1 (192.0.2.8): `/config/sync=[]`, `/admin/sync=[]`
  - pbs2 (10.0.0.4): `/config/sync=[]`, `/admin/sync=[]`, **`/config/remote=[]`**
  Neither PBS has any sync job *or* a configured remote. Whatever the UI showed — PBS itself is empty. The Create-Sync-Job flow (v2.2.30) must have either failed to save or was not actually submitted. Try it again: PBS Management → Add Server (re-add pbs2 if not already registered), then use the **+ Create Sync Job** button on pbs1's card. First pick the remote (it'll scan pbs2's datastores), then the local datastore, schedule, Save.
  Network view of Topology: hard-refresh the page and look at the **View** toggle in the top-left toolbar — three buttons: **Infrastructure · Network · Combined**.

## [2.2.43] - 2026-04-22 🌐 Topology network view + PBS sync-jobs tile

### Added
- **Topology page now has three view modes** — Infrastructure / Network / Combined — toggled via a segmented button at the top-left toolbar.
  - **Network mode**: bridges explode into their `bridge_ports`, bonds appear as their own nodes with `bond_slaves` as child NICs, VLAN sub-interfaces get their own node type. BMC + storage are auto-hidden in this mode for readability.
  - **Cross-node L2 peer edges**: bridges with the same name on multiple PVE nodes (e.g. `vmbr0` spanning the cluster) get a dashed peer link so you can see where a VLAN or LAN domain extends.
  - New node types: **bond** (purple rounded), **nic** (cyan dot), **vlan** (teal dot).
  - Backend: new `view_mode` query param on `GET /api/v1/topology/graph` — `infrastructure` | `network` | `combined`.
- **PBS Management sync-job counter tile.** The per-server card now shows **Sync Jobs** as its own pill (total sync-type jobs + inline "N failed" sub-text in red if any last run with errors), plus a separate **Other Jobs** pill (verify / prune / tape-backup). Replaces the previous ambiguous "Jobs" pill that lumped everything together.

### Verified
- Network view on live cluster: 46 nodes (1 host, 4 nodes, 29 VMs, 10 bridges, 2 PBS) with 4 `l2-peer` edges plus 30 VM-attached edges.

## [2.2.42] - 2026-04-22 🛠️ Topology physics loop + pve05 apt repair

### Fixed
- **Topology graph still rendered blank after v2.2.41** — the rAF spam in the console was force-directed physics running indefinitely with nodes laid out beyond the viewport. The initial view wasn't calling `network.fit()` after stabilization and physics never turned off.
  - Now listens for `stabilizationIterationsDone`, then calls `network.fit({ animation: false })` and `setOptions({ physics: { enabled: false } })`.
  - Hard fallback: even if stabilization never fires, a 4-second `setTimeout` force-fits and kills physics.
  - Result: nodes are visible on load, rAF loop stops.

### Fixed (operator action taken)
- **pve05 `apt-get update` exit 100** — resolved directly on the host.
  - pve05 is Debian trixie which uses the deb822 `.sources` format (not `.list`). Two sources pointed at enterprise repos and returned 401:
    - `/etc/apt/sources.list.d/pve-enterprise.sources` → `https://enterprise.proxmox.com/debian/pve`
    - `/etc/apt/sources.list.d/ceph.sources` → `https://enterprise.proxmox.com/debian/ceph-squid`
  - Added `Enabled: no` to both. `proxmox.sources` already had `pve-no-subscription` configured, so the no-subscription repo was always working — the 401 from the enterprise repos was the only reason apt exited 100.
  - Verified: `apt-get update` now exits 0 on pve05.

## [2.2.41] - 2026-04-22 🔧 Topology canvas fix + sync-alert diagnosis

### Fixed
- **Topology page rendered a blank canvas** — two issues: `vis-network/styles/vis-network.css` was never imported (the library needs it for proper canvas layout), and `.topo-graph` used `min-height` only while the inner `.graph-container` tried to `height: 100%` — which collapses when the parent has no explicit height. Added the CSS import and set `.topo-graph` to `height: calc(100vh - 200px)`. Graph now renders all 84+ nodes on load.

### Clarified (not code)
- **pbs1 → pbs2 sync alerts aren't firing because pbs2 isn't in depl0y's DB.** `SELECT * FROM pbs_servers` returns only pbs1 (id=5). The alert engine can only watch servers it knows about; a pull sync job on pbs2 is invisible to us until pbs2 is re-added. **Re-add pbs2 under PBS Management → Add Server** (use Password auth per v2.2.29 or an API token). Alerts will start firing on the next engine cycle once pbs2 is registered and its `/config/sync` list contains a job whose `last-run-state` contains "error".
- **pve05 `apt-get update` exit code 100** is a Proxmox-without-subscription footgun, not a depl0y bug. The stock `/etc/apt/sources.list.d/pve-enterprise.list` points at `https://enterprise.proxmox.com` which returns 401 for unsubscribed hosts; `apt-get` always exits 100 when any repo fails, even though the other repos parsed successfully. That's why depl0y still shows **129 pending updates** despite the task failing. Fix on the node: disable the enterprise repo and enable the no-subscription one:
  ```bash
  # on pve05 as root
  sed -i 's|^deb |# deb |' /etc/apt/sources.list.d/pve-enterprise.list
  sed -i 's|^deb |# deb |' /etc/apt/sources.list.d/ceph.list 2>/dev/null || true
  echo 'deb http://download.proxmox.com/debian/pve bookworm pve-no-subscription' > /etc/apt/sources.list.d/pve-no-subscription.list
  apt-get update
  ```
  Then re-click Refresh in the UI.

## [2.2.40] - 2026-04-22 🗺️ Topology map + draw.io / PNG / SVG exports

### Added
- **New Topology page** at `/topology` (Infrastructure → Topology in the sidebar). Interactive live graph of the whole environment: PVE hosts, nodes, VMs, LXC, storage, network bridges, PBS servers, iDRAC/BMC. PBS sync edges show last-run state — dashed red when in error.
- **Filter toolbar** on the left: Show stopped VMs / LXC / storage / bridges / BMC / PBS / sync edges. Each toggle reshapes the graph.
- **Click a node** to jump to its detail page (VMDetail / NodeDetail / PBSManagement / IDracManagement).
- **Double-click** to zoom-focus on a node.
- **Exports:**
  - **draw.io** — uncompressed `.drawio` XML with mxCell vertices + edges. Opens directly in app.diagrams.net. Each node type maps to an appropriate mxShape (rounded/rhombus/hexagon/cylinder/triangle).
  - **PNG** — full-frame raster from the vis-network canvas. Filename `topology-YYYYMMDD-HHmm.png`.
  - **SVG** — synthesized from vis-computed positions; no canvas2svg dependency.
- Endpoint: `GET /api/v1/topology/graph` with query flags `include_stopped|include_bridges|include_storage|include_bmc|include_pbs|include_lxc|include_sync|refresh`. 60-second in-memory cache keyed by filter combo. Per-host + per-PBS fan-out via `ThreadPoolExecutor`. Graceful degradation: unreachable sub-trees attach `data.error` instead of 500ing.
- New deps: `vis-network@^10.0.2`, `vis-data@^8.0.3`.

### Performance
- Cold fetch 4.6s / cached 10ms on live infra (1 host, 5 nodes, 29 VMs → 84–88 nodes + 141–151 edges).

### Deferred
- Bridge-to-bridge uplink edges (bond_slaves / bridge_ports parsing) — node-to-bridge + VM-to-bridge already covered.
- Per-NIC MAC/IP on edges.
- Layout presets (hierarchical by layer) — force-directed default is usable.

## [2.2.39] - 2026-04-21 📣 PBS sync-failure alerts with jump-to-fix

### Added
- **Built-in alert rule: PBS sync job failed.** `alert_engine._check_pbs_sync_failed()` iterates every active PBS server, reads `/config/sync` + `/admin/sync`, and fires an alert for any job whose `last-run-state` contains "error". Alert severity `warning`, 30-minute cooldown.
- **Rule key** `pbs_sync_fail:{server_id}:{job_id}` — one alert per job, deduplicated.
- **Auto-resolve** — when the same job's next run returns state=ok, any open alert events for that job are auto-acknowledged. No stuck alerts when the problem clears itself.
- **Message includes** the target remote, remote datastore, local datastore, PBS-reported state, and when it failed.
- **Action URL** points at `/pbs-management?highlight=sync:{server_id}:{job_id}`. Clicking the notification scrolls to the failed sync row on the PBS Management page and pulses a red border around it for 4–6 seconds. Click **Run Now** (added in v2.2.30) to retry.
- `_fire_builtin()` now accepts an `action_url` so custom built-in rules can route the notification anywhere — previous checks still default to `/alerts`.

## [2.2.38] - 2026-04-21 🛡️ NodeDetail undefined-hostId guard

### Fixed
- **`/api/v1/pve-node/undefined/disk-io-rates` 422** and similar — `NodeDetail.vue`'s 10-second polling timer kept firing `loadNodeStatus` even when the route params were missing, and `loadRrd` called `diskIoRates` without guarding. Added a single `_routeReady()` gate used by `fetchHostName`, `loadNodeStatus`, `loadRrd` (including the delayed second `diskIoRates` sample) — no more requests to `/undefined/`. Existing interval cleanup on unmount stays.

## [2.2.37] - 2026-04-21 🔁 iDRAC log-tab fallback + inline BMC Edit

### Fixed
- **"Loading system event log…" stuck for 25+ seconds after clearing the SEL on pbs1.** The detail panel was falling back to SSH logs whenever Redfish returned empty — which is exactly what a cleared log looks like. For PBS with a **dedicated BMC** (idrac_hostname ≠ hostname) that SSH call lands on the iDRAC's racadm shell (~25s) with nothing useful to show. Fallback now only triggers on legacy setups where `idrac_hostname === hostname` (SSH goes to the OS journal there).

### Added
- **Inline "Edit" button next to BMC IP** on the iDRAC Details → Overview tab. Opens the existing Edit-BMC modal so you can update hostname, port, or credentials without digging through the actions row.

### Clarified (not code)
- **pbs1's DIMMSLOTA4 Warning is a real hardware fault**, not a stale log entry. The memory module itself is flagging an ECC-correctable condition at the BMC level. Clearing the SEL will never dismiss it. Reseat or replace the DIMM in slot A4 — that's the only fix.

## [2.2.36] - 2026-04-21 🛰️ Guest Agent info on VM Overview

### Added
- **New "Guest Agent" card on the VM Overview tab** showing everything the QEMU guest agent reports: hostname, OS name + version + kernel, timezone, agent version, logged-in users, network interfaces (with MAC + all IPv4/IPv6 addresses), and mounted filesystems (used / total + percent).
- **Endpoint:** `GET /api/v1/pve-vm/{h}/{node}/{vmid}/guest-agent` — aggregates `get-host-name`, `get-osinfo`, `get-timezone`, `get-users`, `get-fsinfo`, `network-get-interfaces`, `info`. Each sub-call wrapped in its own try/except so a missing command doesn't blank the whole response. 30-second server-side cache.
- **Graceful empty state** when the agent isn't responding — lists the 3 steps to enable it (turn on QEMU Guest Agent in Options → install `qemu-guest-agent` in the guest → reboot).

### Verified
- VM 120 (Ubuntu 24.04) on pve2: hostname=ubuntu, kernel 6.8.0-106-generic, eth0 at 192.0.2.69, 3 filesystems, qemu-guest-agent 8.2.2.

## [2.2.35] - 2026-04-21 🌗 PCIPassthrough dark-mode contrast

### Fixed
- **"Available PCI Devices on Node" was near-white in dark mode.** `PCIPassthrough.vue` referenced CSS variables that don't exist in this project's theme (`--bg-secondary`, `--bg-hover`). The `var(x, #f8f9fa)` fallback kicked in and rendered a light-grey block on dark backgrounds. Replaced with real theme vars (`--surface`) and an alpha-tint hover state that works in both themes. Also dropped stale hex fallbacks on vars that *do* exist (`--bg-card`, `--border-color`, `--text-secondary`) so a missed context doesn't flash light values.

## [2.2.34] - 2026-04-21 ✂️ VM Config + Hardware tab declutter

### Changed
- **Removed the 22 "Current: `xxx`" hints** scattered below every field label — the input already shows the current value. The hints just doubled the label height.
- **Dropped the 6 per-field Save buttons** on single-value text inputs (name, sockets, cores, memory, balloon, boot). They now **auto-save on blur + Enter** with a subtle "Saving…" / "Saved" chip — same UX as the dropdowns. Multi-field rows (Sockets × Cores groups, Audio, Startup order, Hotplug, RNG, SPICE, SMBIOS) keep explicit Save buttons because partial-save would break them.
- **Description textarea** keeps its Save button (blur-save while typing prose is hostile).
- **Tightened section padding** (1rem → 0.75rem) and grid gaps (0.85rem → 0.55rem) so the Config and Hardware tabs feel like a settings page, not a wizard.

Result: the CPU / Memory card alone dropped from ~12 buttons + 6 "Current:" spans to 2 buttons + no duplicate labels.

## [2.2.33] - 2026-04-21 🧹 VM details tabs layout polish

### Changed
- **Config / Hardware / Options tabs** reorganized into clearly-labeled sections with a consistent 2-column settings grid. Related fields group together instead of a long flat form: e.g. Hardware splits into **CPU**, **Machine & Firmware**, **Display / Controllers / Audio**; Options into **Guest OS**, **Startup & Hotplug**, **Devices & Integration**, **Toggles**.
- **Auto-save on change** for single-value dropdowns (CPU Type, BIOS, Machine Type, VGA, scsihw, OS Type) with a subtle "Saving…" / "Saved" chip. 400ms debounce. Multi-field rows (Sockets × Cores, Audio, Startup-order, Hotplug, RNG, SPICE, SMBIOS) keep explicit Save buttons.
- **Boolean fields** rendered as uniform toggle cards in a grid instead of scattered checkboxes.
- **Tables** (Disks / CD-ROMs / Unused / Network / Backup archives / Replication jobs) switched to a `.table-tidy` style: sticky headers, uniform 40-px rows, uppercase header labels, right-aligned action column with tooltip-only icons where space is tight.
- **Tab strip**: added scrollbar styling so it scrolls cleanly when the 14 tabs overflow on narrow viewports.

### Under the hood
- New script helpers wrap the existing save handlers with debounce + chip flash — `autoSaveConfig / autoSaveOpt / autoSaveHw / autoSaveHwCpu`. **No API calls changed.** Business logic untouched; this is pure layout + UX polish.
- All new styles use theme CSS variables (`--border-color`, `--surface`, `--bg-card`, `--text-primary`, `--text-secondary`, `--primary-color`) so dark-mode inherits correctly.

## [2.2.32] - 2026-04-21 📺 VM console aspect ratio fix

### Fixed
- **VM console was stretched / wrong size.** The canvas had `width: 100% !important; height: 100% !important` forced via CSS, which overrode noVNC's internal sizing and ignored the guest's native aspect ratio. Canvas now uses `max-width/max-height: 100%` so noVNC's `scaleViewport` controls actual dimensions, and the container is a flex centerer. Default scale mode changed to `local` (client-side scaling) so it works without guest-agent/mode-setting cooperation.

## [2.2.31] - 2026-04-21 🛑 PBS Delete-was-misleading + VM console WebSocket fix

### Fixed
- **iDRAC Management's PBS row had a "Delete" button that deleted the entire PBS server** when the user only wanted to remove the iDRAC config. Replaced with **"Clear BMC"** matching the PVE-node row's behavior. Tooltip explicitly states it does not remove the PBS entry. Full PBS-server deletion still lives on the PBS Management page where it belongs.
- **VM console WebSocket failed with code 1006** ("connection closed abnormally"). The backend always replied `Sec-WebSocket-Protocol: binary` even when the browser sent no subprotocol — per RFC 6455 the browser must reject any subprotocol it didn't request. Console relay now only echoes `binary` when the client actually asked for it. Fix applied to all 3 accept sites in `console.py` (per-VM, per-host, per-LXC paths).

## [2.2.30] - 2026-04-20 🔁 PBS sync visibility + Create Sync Job + Run Now

### Added
- **PBS Remotes** are now surfaced separately on the PBS Management dashboard. The "no sync jobs configured" message used to be misleading when a remote was defined but no scheduled pull job existed (true on pbs1 → PBS2). Card now reads e.g. `"No sync jobs yet. 1 remote configured but no scheduled pull. Use + Create Sync Job…"`.
- **Create Sync Job** button + modal: pick local datastore, pick remote, the form scans the remote (`/config/remote/{remote}/scan`) to enumerate its datastores, set schedule (defaults to `hourly`), optional `remove-vanished`. One-click create.
- **Run Now** button on each existing sync job — kicks off the job immediately and refreshes the summary 3s later.
- New endpoints: `GET /pbs-mgmt/{id}/remotes`, `GET /pbs-mgmt/{id}/remotes/{name}/scan`, `POST /pbs-mgmt/{id}/sync-jobs`, `DELETE /pbs-mgmt/{id}/sync-jobs/{job_id}`. `POST /pbs-mgmt/{id}/jobs/{job_id}/run` already existed; now exposed in the API client as `pbsMgmt.runJob`.
- PBS service: `get_remotes()`, `get_remote_datastores()`, `create_sync_job()`, `delete_sync_job()`.

### Notes
- pbs1's "discrepancy in space used vs pbs2" is the natural consequence of having no sync job — backups land on pbs1 and never replicate. After clicking **+ Create Sync Job** with PBS2 selected, scheduled hourly, the gap will close on the next run. Use **Run Now** to do a one-shot pull immediately.
- Cross-PBS drift alerts + automated remediation deferred to a follow-up — needs a scheduler job + alert_rule wiring.

## [2.2.29] - 2026-04-20 🎫 PBS password (ticket) auth

### Fixed
- **Adding a PBS server with password auth worked (server was saved), but all management endpoints then returned 400** "PBS server has no API token configured". The PBS client literally said password-only auth was "not supported"; callers gated on `api_token_id` being present.
  - `PBSService` now supports PBS's standard **ticket-based auth**: POSTs `{username, password}` to `/api2/json/access/ticket`, receives a ticket + `CSRFPreventionToken`, attaches them as the `PBSAuthCookie` cookie and CSRF header for subsequent requests. Ticket cached per host for 100 minutes (PBS tickets live 2h).
  - `_make_service()` now accepts either API token OR username+password; 400 only when neither is configured.
- **Form accessibility warnings** — added `autocomplete="username"` on the Username field and `autocomplete="off"` on the API Token ID.

### Verified
- Fresh password-auth PBS server: `/datastores`, `/jobs`, `/summary` all return 200.

## [2.2.28] - 2026-04-20 🩹 PBS add form + SEL cache + clear retry

### Fixed
- **Add PBS server required an API Token ID** even when password auth would do. Form now has an explicit "Authentication method" toggle (Password / API token). Only the fields for the chosen method are validated/submitted. Backend already accepted either — this is a UI-only fix.
- **iDRAC event log slow to load (pbs1 iDRAC 7 takes ~5s per fetch).** Added a 15-second TTL cache for `/pbs/{id}/idrac/logs` and `/idrac/node/{id}/logs`. First fetch unchanged (~5s cold); subsequent tab switches serve from cache in ~7ms. Cache is busted automatically when you hit Clear Event Log.
- **`clear_sel()` could fail on iDRAC 7's TLS handshake hiccups** (BadStatusLine). Now retries each endpoint once with a 500ms delay, and skips on HTTP 404 to the next fallback cleanly. The dual-path (Redfish generic → Dell OEM) is preserved.

### Clarified (not a code change)
- pbs1's lingering "Warning" is a **real hardware fault**, not a stale log. `bmc_status_cache` now reports `"health_reasons": ["Memory DIMMSLOTA4: Warning"]`. Reseat or replace the DIMM in slot A4 — the log-clear button can't fix a live component fault.

## [2.2.27] - 2026-04-20 📦 PBS dashboard, PVE+PBS updates, VM feature parity

### Added — PBS Management dashboard
- Per-PBS summary card showing total capacity, used/available, a colored usage gauge (green/amber/red by threshold), configured sync jobs with last-run state + next-run timestamp, and 24h backup activity (OK vs failed counts). Auto-refreshes every 60s.
- Endpoint: `GET /api/v1/pbs-mgmt/{id}/summary`.
- Gracefully degrades with an `error` field when PBS is unreachable or a sub-endpoint (e.g. `/config/pull` on older PBS builds) returns 404.

### Added — PVE + PBS update management
- New consolidated **Updates** dashboard at `/updates` (admin-only): single table with a row per PVE node and per PBS server, showing pending count, last-checked timestamp, Refresh and Apply actions.
- Refresh triggers a cached `apt-get update`, returns a UPID that's hooked into the task bar.
- Apply runs `dist-upgrade` via the Proxmox/PBS apt APIs, registered with `task_tracker` so progress shows at the top of the UI.
- Endpoints under `/api/v1/updates-mgmt/`:
  - `GET /overview` — whole-fleet pending counts.
  - `GET|POST /pve/{host_id}/{node}` (list / refresh / apply / task-status).
  - `GET|POST /pbs/{server_id}` (same shape).
- Permissions: list = any authenticated user; refresh = operator+; apply = **admin**, with a 5-min per-target rate limit + audit log entry.

### Added — VM management parity with Proxmox UI (task #9)
- **Hardware tab**: Display (VGA), SCSI Controller (`scsihw`), Audio Device (`audio0`), EFI Disk add/remove (for OVMF VMs), TPM v1.2/v2.0 add/remove.
- **Options tab**: OS Type (`ostype`), Hotplug chips (disk/net/usb/cpu/mem), ACPI, KVM hardware virt, Tablet pointer, Freeze CPU at startup, Guest reboot behavior, Start/Shutdown order + up-delay/down-delay, VirtIO RNG (`rng0`), SPICE Enhancements, SMBIOS1.
- **Backup tab**: one-click vzdump to any backup-capable storage + archive history table.
- **Replication tab**: list/add/edit/delete/run-now VM-scoped replication jobs.
- New endpoints: `POST|DELETE /pve-vm/{h}/{n}/{id}/tpm`, `.../efidisk`, `POST .../backup`, `GET .../backups`, `GET|POST|PUT|DELETE .../replication[/{job}]`, `POST .../replication/{job}/run`.
- Deferred: `qm monitor` console, per-VM IPSet/Alias firewall sub-tabs, per-package selection UI in the update Apply modal, kernel-reboot-required indicator.

## [2.2.26] - 2026-04-20 ⏱️ Progress parsing for externally-started tasks

### Fixed
- **Migration progress still wrong when migration was started outside depl0y.** `/tasks/running` explicitly skipped the progress parser for `source=proxmox` tasks (anything pulled from the cluster active list rather than initiated via our UI). Added `TaskTracker.progress_for_external(upid, host_id, node, started_at, task_type)` which fetches the task log (with an 8s TTL cache to avoid hammering PVE) and runs the same percentage parser. Monotonic per-UPID so a flaky poll can't move the bar backwards.
- Falls back to a time-based estimate capped at 60% when the log hasn't produced a percentage yet.
- Cache self-prunes when a task disappears from the running list.

## [2.2.25] - 2026-04-20 ⏱️ Accurate migration progress + VM edit audit

### Fixed
- **VM migration progress bar was overly optimistic.** `estimate_progress()` returned `elapsed / fixed_duration * 100` capped at 95%. For a qmigrate with `duration=300`, the bar hit 50% at 2.5 min elapsed regardless of actual migration state — so a large VM with 30 GB memory and 8 Gbps link could show 95% while it was still half-transferred.
  - Background poller now fetches the running task's log on each 5-second poll and extracts the highest `\d+(\.\d+)?%` it finds (matches Proxmox's `migration status: mem X%`, `transferred: N of M (Z%)`, `xfer X MB Y%`, etc.).
  - Parsed progress is monotonic (never moves backwards).
  - Time-based fallback capped at 60% instead of 95% — so until the log yields a real number, the bar can't lie past the halfway mark.

### Notes
- Task #9 — User asked for "rename / reconfigure / same features as Proxmox UI". Most of this already exists: `VMDetail.vue` (7.2k lines) has inline-edit for name, CPU cores, memory, disk, NIC, boot order, description, tags, cloud-init, ISO. Backend `vm_config.py` exposes: full config PUT, start/stop/reboot/suspend/resume, snapshots, clone, migrate, template convert, delete, disks (add/resize/move/detach/reattach/unused), NICs (add/update/remove), firewall rules+options, VNC ticket, cloud-init regenerate, tags (add/remove/bulk), PCI/USB/serial add+remove. If you're missing something specific, let me know which screen/action and I'll wire it.

## [2.2.24] - 2026-04-20 📜 Fix PBS event log loading after clear

### Fixed
- **PBS event log stuck on "Loading…" after clear** — loadServerDetail was routing PBS log reads through SSH because `isOsSshPrimary` is set on PBS. When `idrac_hostname` is a dedicated BMC (as with pbs1 on .12), SSH lands on iDRAC's racadm shell, not the OS journal — so the log fetch returned nothing. Logs now always try Redfish SEL first; only fall back to OS SSH journal if Redfish returns empty AND it's a legacy PBS where idrac_hostname == hostname.
- Empty event log now shows a friendly "Event log is empty" message instead of an empty table. Tells the user that health will refresh on the next 2-min poll.

## [2.2.23] - 2026-04-20 🔧 Per-DIMM health reasons + responsive detail load + Clear SEL shortcut

### Added
- BMC status cache now includes `health_reasons` — a list of the specific components currently reporting non-OK (e.g. `"Memory DIMMSLOTA4: Warning"`). Rendered in the Detected Issues panel on the Overview tab when per-sensor data isn't available, so real faults show up instead of the generic "no specific issues" message.
- `compute_current_health()` now drills into `/Systems/.../Memory` when the `MemorySummary` is non-OK to identify which DIMM slot is at fault (previously only said "Memory: Warning").
- "Clear the BMC event log" link inside the Detected Issues panel when the warning appears stale — operator no longer has to open the Logs tab to find the button.

### Fixed
- **iDRAC Details appeared stuck loading for slow BMCs (pbs1 iDRAC 7 takes 5–20s per Redfish call).** `loadServerDetail` was using `Promise.allSettled` on four parallel iDRAC calls, so the panel stayed blank until the slowest one finished. Now each of Info / Thermal / Power / SSH-Hardware writes its result into reactive state as it arrives; the Overview panel renders within ~5s instead of waiting ~20s.
- `_clearingSel` is now initialized on every wrapped server so the Clear button's disabled state works on first render.

### Notes
- pbs1 shows Warning because DIMM slot A4 genuinely reports `Status.Health=Warning` (capacity 15625 MiB / 16 GB — suggesting ECC issue). This is a real current fault — clearing the SEL will not resolve it. Consider reseating or replacing that DIMM.

## [2.2.22] - 2026-04-20 🩺 Current-state health, Clear SEL, Node Monitor IO Wait fix

### Added
- **Clear Event Log** button in the iDRAC Details → Logs tab for PVE nodes, PBS servers, and standalone BMCs. Clears the BMC System Event Log (no effect on hardware or guests). Tries Redfish's generic `LogService.ClearLog` first, falls back to Dell OEM `DellLogService.ClearLog` for older iDRACs.
- `POST /api/v1/idrac/node/{id}/clear-sel`, `POST /api/v1/idrac/{host_id}/clear-sel`, `POST /api/v1/idrac/standalone/{id}/clear-sel`, `POST /api/v1/pbs/{id}/idrac/clear-sel` (operator+, logged).

### Fixed
- **iDRAC "Warning" stuck on after incidents clear** — e.g. pve01 and pbs1 showing PSU warnings when every PSU currently reads OK. Root cause: Dell's rollup `Status.Health` incorporates stale SEL entries. Scheduler now recomputes overall health from *current* component-level state (PowerSupplies, Fans, Temperatures, Processors, MemorySummary) and prefers that over the rollup. Clearing the event log is still the right fix if you'd like the iDRAC's own web UI to also clear.
- **Node Monitor "IO Wait" showed all 0%** — data was correct (Proxmox returns iowait as a 0.0–1.0 fraction which `*100` converts to percent). Healthy hosts sit near 0.005%, which `toFixed(1)` rounded down to `0.0%`. New `fmtPct()` helper renders `<0.01%` for tiny values and 2 decimals for sub-1% values. Title changed to **"CPU I/O Wait"** with a tooltip explaining the metric.

## [2.2.21] - 2026-04-20 🧹 Reports page polish: delete, dark-mode, AI/Logic split

### Added
- **Delete reports** — new `DELETE /api/v1/ai-reports/reports/{id}` (operator+) and a delete icon per row in the Reports list. Confirms before deleting.
- **AI vs Logic source filter** on the Reports list with a per-row badge so deterministic reports are distinguishable from LLM-composed ones.

### Fixed
- **Dark-mode contrast on Reports pages** — `AIReports.vue`, `AIReportDetail.vue`: hardcoded white/gray/indigo colors replaced with theme variables (`--bg-card`, `--surface`, `--text-primary`, `--text-secondary`, `--border-color`). Severity chips and finding backgrounds use low-alpha tints that render correctly on both themes.
- **View / Regenerate button contrast** — button variants rewritten to transparent with theme-aware foreground instead of `background: white; color: #2563eb`. Adds a new `.btn-danger-outline` for the delete action.
- The "Raw Evidence" tab's embedded HTML renderer still uses a light background (its inline CSS is tuned for print) — intentional, single exception.

### Changed
- Menu label `🤖 AI Reports` → `📊 Reports` (URL stays `/ai-reports/*`).
- Report list rows are now fully clickable to open the detail page.

## [2.2.20] - 2026-04-20 🤖 AI Reports subsystem + dashboard cleanup

### Added
- **AI Reports** — new subsystem under `/ai-reports` (admin-only). Generate deterministic infrastructure reports now; add an OpenAI key under Settings to get AI-composed narrative + prioritized recommendations on top of the rules engine.
  - Report types: Health, Optimization, Redundancy, Power/Cost, Hardware Refresh, Capacity, Comprehensive.
  - Scopes: global, cluster, node.
  - Scheduling: daily / weekly / monthly / cron (daily/weekly/monthly fully automated; cron checked hourly for now).
  - Exports: Markdown + printable HTML.
  - Power/cost model: configurable kWh rate, per-node idle/load watt profiles, auto-prefers measured watts from `bmc_status_cache` when available.
  - Rules engine: CPU/RAM/storage pressure, HA gaps, backup coverage heuristics, uneven distribution, oversized allocations, under-utilized nodes, aging hardware (R420/520/620/720), headroom risk, high-cost/low-util combined, BMC warnings.
  - Hardware advisor: refresh class recommendations (R750/R760, EPYC-density, NVMe-first) with rationale — heuristics only, no fabricated pricing.
  - Metric snapshots: `node_metric_snapshots` captured every 5 min, pruned to 30 days.
  - New tables: `ai_provider_settings`, `power_cost_settings`, `node_power_profiles`, `ai_report_runs`, `ai_report_schedules`, `node_metric_snapshots`. Created via `create_all()` on startup — no Alembic run required.
  - Secrets: OpenAI key Fernet-encrypted via existing `ENCRYPTION_KEY`; never returned in responses.
  - Provider abstraction so a second LLM provider can be slotted in later.
  - 16 new endpoints under `/api/v1/ai-reports/*`.

### Fixed
- **Main Dashboard had duplicate tiles** — the big "rsb-card" row (VMs/Nodes/Storage/CPU/RAM) was followed by a small "rt-card" trending row that re-showed CPU/RAM/Storage %. Removed the duplicate row and folded trend arrows (↑/↓/→) into the main tiles.
- **Dashboard did not show total storage** — `/api/v1/dashboard/summary` now returns `storage_total_gb`. The Storage tile displays "X GB / Y GB total" even before the richer `/resources` payload loads.

## [2.2.19] - 2026-04-20 🔧 iDRAC unified IP, parallel poll, clickable dashboards

### Fixed
- **iDRAC polling never finished / missing data** — `run_bmc_poll` now polls all BMCs concurrently with a `ThreadPoolExecutor`. Full cycle drops from 150–300s serial to ~52s, and a slow or unreachable BMC no longer blocks the rest. SSH is wrapped in its own try/except so paramiko channel-open timeouts don't abort the Redfish + PCI lookup phases.
- **pve2 showed "Dell PowerEdge (13G)" instead of R730xd** — SSH timeout was aborting the block that runs the Proxmox PCI subsystem lookup. Lookup now always runs when Redfish returns a generic generation label.
- **pbs1 displayed no/low data after setting a dedicated BMC IP** — scheduler no longer forces PBS SSH to `idrac_hostname`; scheduler now always tries both Redfish and SSH against the single BMC IP.
- **`/pbs/*/idrac/ssh/hardware` and `/ssh/logs` returning 502** — iDRAC SSH (racadm CLI) can't execute Linux commands. These endpoints now return an empty shape with `_ssh_error` instead of erroring, so Redfish data still renders in the UI.
- **`/api/v1/tasks/running` missed live migrations** — switched to `tasks.get(source="active")`. The old call returned completed tasks only.
- **Cloud-init images miscounted as real VMs** — added `is_cloud_template()` heuristic (matches `template=1`, names containing `-cloud-image`/`_cloud_image`/`-cloudinit`, or vmid 9000-9999 + stopped + "cloud" in name). Applied to `get_vms`, dashboard summaries, and cluster overview counts.
- **`/api/v1/dashboard/summary` 500** — `is_cloud_template` was imported into the wrong function scope; promoted to module-level import.

### Changed
- **Removed "Use SSH instead of HTTPS (Redfish)" checkbox in Edit BMC** — one IP per BMC, both protocols always attempted using the same credentials. `idrac_use_ssh` retained as legacy DB column but ignored.
- **Redfish default timeout: 10s → 20s** — iDRAC 7 is slow under concurrent requests.

### Added
- **Clickable dashboards everywhere** — stat cards, count pills, and server/host/VM names across: iDRAC Management (8 status tiles filter + auto-expand), main Dashboard (5 resource cards + storage total), ClusterOverview (VM/CT counts), FederatedDashboard (5 global cards + per-host rows), Cluster (6 summary cards), Datacenter (4 cluster-total rows + per-host items + node distribution), HAManagement (4 status items), Containers (running pill filter), VirtualMachines (Managed-tab name links).

## [2.2.13] - 2026-04-18 🐛 Fix SSH iDRAC details still blank after Vue reactivity miss

### Fixed
- **PBS and SSH-mode iDRAC Details now show full hardware info** — status cache pre-populate in `expandServer` set `srv._info` to a minimal object before `loadServerDetail` ran. When SSH data arrived and replaced `srv._info` with the full object, Vue's reactivity system missed the object identity change and did not re-render. Fixed by: (1) skipping the status pre-populate for SSH-mode servers so `_info` stays null until SSH data arrives, and (2) resetting `srv._info = null` at the start of `loadServerDetail` for SSH mode to guarantee a clean null→object transition that Vue always detects

---

## [2.2.12] - 2026-04-18 🐛 Fix iDRAC SSH Fallback Skipped When Status Cache Pre-Populates Info

### Fixed
- **PBS and SSH-mode iDRAC details now fully populated** — when a server's status cache had data (Power/Health/Model from the background poll), clicking "Details" would pre-populate `_info` from that cache. This caused the SSH hardware fallback check `if (!srv._info)` to skip the SSH call, leaving manufacturer, serial, BIOS, memory, and CPU blank. Fixed by checking `!srv._redfishOK` instead — SSH hardware is always fetched when Redfish fails, regardless of whether minimal status data is already cached

---

## [2.2.11] - 2026-04-18 🖧 iDRAC Management: Show All Nodes for BMC Configuration

### Fixed
- **All ProxmoxNodes now appear in iDRAC/iLO Management** — previously only nodes with `idrac_hostname` already set were listed. This meant the page appeared empty until iDRAC was configured elsewhere. Now all physical nodes appear, each with a "Configure BMC" button so credentials can be set directly from this page
- **Node name preserved after saving BMC config** — `Object.assign` with the save payload was overwriting `_bmcTarget.name` with `undefined`, causing the node name to disappear. Fixed to only update iDRAC-specific fields
- **Clearing node iDRAC no longer removes it from the list** — nodes always appear regardless of whether iDRAC is configured

---

## [2.2.10] - 2026-04-18 🖧 iDRAC Management: Remove Proxmox Datacenter Entries

### Fixed
- **Proxmox datacenter (ProxmoxHost) entries removed from iDRAC/iLO Management** — `pve.example.net` and similar cluster connection endpoints were appearing in the hardware management list. ProxmoxHosts are cluster API endpoints, not physical servers. Individual physical servers are represented by ProxmoxNodes, which already have their own per-node iDRAC entries. The iDRAC/iLO page now shows: ProxmoxNodes (physical servers), PBS servers, and standalone BMCs only

---

## [2.2.9] - 2026-04-18 🐛 Fix iDRAC Management Delete Button for PVE Hosts/Nodes

### Fixed
- **iDRAC Management: Delete button called wrong API for PVE hosts/nodes** — the "Delete" button in the server list was wired to `deletePBS()` for ALL non-standalone server types. Clicking Delete on a PVE host (ID=1) triggered `DELETE /api/v1/pbs/1` → 404 because no PBS server exists with that ID. PVE hosts and PVE nodes cannot be deleted from the iDRAC Management page (use their respective management pages instead). The Delete button is now only shown for PBS servers and standalone BMCs

---

## [2.2.8] - 2026-04-17 📊 Fix Disk I/O and Network Chart Auto-Scaling

### Fixed
- **Disk I/O and Network charts show "max" at idle** — `MultiLineChart` was auto-scaling the Y-axis to the actual data maximum. When disk or network activity was near zero (e.g. 0.01 MB/s), the tiny value filled the full chart height making it appear saturated. Added `minMax` prop (minimum value for the Y-axis ceiling) and set it to `1 MB/s` for both Disk I/O and Network charts in NodeMonitor. Idle lines now appear near the bottom as expected

---

## [2.2.7] - 2026-04-17 🖧 iDRAC/iLO Per-Node Support + NodeDetail 422 Fix

### Added
- **iDRAC/iLO per Proxmox node** — hardware monitoring and power control now works per physical server (ProxmoxNode) instead of only per datacenter (ProxmoxHost). Nodes with iDRAC credentials configured appear in the iDRAC/iLO Management dashboard alongside PVE hosts, PBS servers, and standalone BMCs
- **Backend node endpoints** — `/idrac/node/list`, `/idrac/node/{id}/info`, `/idrac/node/{id}/thermal`, `/idrac/node/{id}/power`, `/idrac/node/{id}/power/{action}`, `/idrac/node/{id}/logs`, `/idrac/node/{id}/sensors`, `/idrac/node/{id}/manager`, `/idrac/node/{id}/network`, `/idrac/node/{id}/processors`, `/idrac/node/{id}/memory`, `/idrac/node/{id}/storage`, `/idrac/node/{id}/firmware` and SSH variants
- **BMC poll includes nodes** — scheduler's `run_bmc_poll()` now polls all ProxmoxNodes with `idrac_hostname` set, populating the status cache with key `pve_node:{id}`
- **Frontend node loading** — IDracManagement.vue loads ProxmoxNodes with iDRAC configured and displays them in the unified server list with full expand/detail support
- **api.js node methods** — `api.idrac.listNodes()`, `getNodeInfo()`, `getNodeThermal()`, `getNodePowerUsage()`, `getNodeLogs()`, `getNodeSensors()`, `nodepower()`, `getNodeManager()`, `getNodeNetwork()`, `patchNodeNetwork()`, `getNodeProcessors()`, `getNodeMemory()`, `getNodeStorage()`, `getNodeFirmware()` and SSH variants

### Fixed
- **NodeDetail 422 error** — navigating from Dashboard to NodeDetail with missing route params (`hostId`/`node` = `undefined`) no longer fires API calls. Added guard that shows a friendly error state instead

---

## [2.2.6] - 2026-04-17 🔄 Fix Alert Duplicates + Always-Visible Running Tasks

### Fixed
- **Alert duplication after silence** — `_fire_builtin` now checks the DB for any existing unacknowledged or snoozed event with the same `rule_key` before creating a new one. Prevents duplicate alerts after backend restarts or cooldown expiry when the condition is still true
- **Permanent silence didn't stick** — "Silence permanently" now sets `snooze_until = 2099-01-01` in addition to acknowledging the event. The DB dedup check finds this far-future snooze and blocks re-fire forever, surviving backend restarts
- **Running Tasks section now always visible** — moved above the tab bar so all running Proxmox tasks (backups, migrations, etc.) are visible regardless of whether you're on the Depl0y or All Proxmox Tasks tab. The section polls `GET /tasks/running` every 5s continuously
- **Backend node fallback** — `GET /tasks/running` now falls back to querying Proxmox directly for node names if the DB node cache is empty, preventing missed tasks on freshly-added hosts

---

## [2.2.5] - 2026-04-17 🏷️ Hide Cloud-Init Templates from VM List + Fix Running Task Detection

### Added
- **VM list: hide cloud-init templates by default** — VMs converted to Proxmox templates (`template=1`) are now excluded from the VM list by default. A "Show templates (N)" checkbox in the filter bar lets you toggle visibility. Template count is shown in the badge. This prevents cloud-init base images from being counted in resource totals or cluttering the VM list

### Fixed
- **Running task detection** — `GET /tasks/running` used `t.get("status", "x") == ""` which missed tasks where Proxmox omits the `status` key entirely for actively-running tasks. Changed to `not t.get("status")` to correctly catch absent key, `None`, and empty string — backup jobs and other running tasks now appear reliably

---

## [2.2.4] - 2026-04-17 🔄 Running Tasks: Show All Proxmox Tasks (Not Just Depl0y-Initiated)

### Added
- **`GET /tasks/running` now polls Proxmox live** — in addition to Depl0y-tracked tasks (from in-memory tracker), the endpoint now queries all active Proxmox hosts/nodes directly for currently-running tasks. Backup jobs, migrations, and any other tasks started from the Proxmox GUI will now appear in: the dashboard Running Tasks widget, the Tasks page Depl0y tab, and everywhere that calls `/tasks/running`

---

## [2.2.3] - 2026-04-17 🔕 Fix False "Node offline" Alerts

### Fixed
- **False "Node offline: pve05" critical alert** — alert engine was checking all `proxmox_nodes` rows including orphaned records from deleted hosts. Orphaned nodes are never polled so their `last_updated` stays old forever, causing spurious critical alerts. Alert engine now only checks nodes whose `host_id` maps to an existing active host. Also increased the offline threshold from 5 → 10 minutes to tolerate backend restarts during deployments
- **Cleanup** — deleted 1 orphaned `proxmox_nodes` row (pve05 on deleted host ID 2) from the database
- **Dismissed** — the false pve05 critical alert has been acknowledged

---

## [2.2.2] - 2026-04-17 🔧 Fix Live Task Poll 500 Error

### Fixed
- **Tasks live poll 500 errors** — `running=1` is not a valid Proxmox API parameter for `GET /nodes/{node}/tasks`. Changed the live running-task poll to fetch the most recent 100 tasks (no filter) and filter client-side for tasks with no status (which is how Proxmox indicates a task is still running). Removed invalid `running` param from both backend and frontend

---

## [2.2.1] - 2026-04-17 🔄 Tasks: Live Proxmox Running-Task Poll

### Fixed
- **Tasks page shows completed status for tasks still running in Proxmox** — the "Running Tasks" section was computed from a one-time snapshot of the task list that was loaded when the PVE tab was opened. Tasks started after page load or still running after a backend restart were not tracked. Now polls Proxmox directly every 5s using `?running=1` filter across all hosts/nodes, so running tasks are always live and accurate regardless of in-memory state
- **Backend `node_tasks` endpoint** — added `running` query param pass-through to Proxmox so the frontend can request only currently-running tasks

---

## [2.2.0] - 2026-04-17 🔕 Alert Snooze Durations + Task Progress Fix

### Added
- **Alert silence with duration** — the 🔕 snooze button now shows a dropdown with: 1 hour, 4 hours, 24 hours, 7 days, or Silence permanently. Previously only "Dismiss" was offered. Backend `POST /alerts/{id}/snooze` endpoint added with `hours` param (null = permanent). `snooze_until` column added to `alert_events` table. Active alert list filters out snoozed alerts until their snooze window expires

### Fixed
- **Task progress indicator** — replaced misleading time-based % estimates with an honest indeterminate animation bar in both the Running Tasks widget and the Tasks page. Proxmox tasks do not report real progress percentages via API, so the old estimates (e.g. "45%") were inaccurate and confusing

---

## [2.1.9] - 2026-04-17 🔄 Dependency Updates

### Changed
- **Frontend:** Updated npm lockfile — bumped `@babel/parser` and other transitive dependencies to latest patch versions
- **Backend:** Updated Python dependencies — proxmoxer 2.0.1→2.3.0, fastapi 0.104→0.115, uvicorn 0.24→0.34, pydantic 2.5→2.11, SQLAlchemy 2.0.23→2.0.40, paramiko 3.4→3.5, alembic 1.13→1.15, pydantic-settings 2.1→2.8, python-dotenv 1.0→1.1, qrcode 7.4→8.2, aiofiles 23→24, email-validator 2.1→2.2, pyyaml 6.0.1→6.0.2, pytest 7→8, httpx 0.25→0.28, and other minor version bumps

---

## [2.1.8] - 2026-04-17 🚀 VM Migrate — Fix Local Disk Migration

### Fixed
- **Migrate fails "can't live migrate attached local disks without with-local-disks option"** — Proxmox internally requires the `with-local-disks` parameter (hyphenated form) when migrating VMs with locally-attached disks. Backend now passes `with-local-disks: 1` using Python dict key syntax (bypasses Python kwarg naming restriction) whenever `targetstorage` is specified

---

## [2.1.7] - 2026-04-17 🚀 VM Migrate — Remove Invalid Proxmox 9 Parameters

### Fixed
- **Migrate 400 "with_local_disks not defined in schema"** — `with_local_disks` was removed from the Proxmox VE 8+/9 qemu/migrate API schema. Removed it from `MigrateRequest`, backend kwargs, and frontend modal entirely. `targetstorage` alone is sufficient to move disk images in Proxmox 9

---

## [2.1.6] - 2026-04-17 🚀 VM Migrate — Smart Storage Detection

### Fixed
- **Migrate 500 "storage not available on node"** — backend now auto-sets `with_local_disks=1` whenever `targetstorage` is provided (required by Proxmox when moving disk images). Frontend now fetches VM config on modal open, detects which source storages the VM's disks use, and auto-selects a matching or first-available storage on the target node. Removed the misleading "Same as source" (value=`1`) option which fails when storage names differ between nodes
- **Migrate modal now shows VM disk storages** — hint text below the target storage dropdown shows exactly which storages the VM's disks live on, making it clear why a target storage is required

---

## [2.1.5] - 2026-04-17 ⚙️ Running Tasks Widget + Migrate 500 Fix

### Fixed
- **VM migrate 500 error** — `force` is not a valid Proxmox qemu/migrate API parameter; removed it. Also made `with_local_disks`, `migration_type` conditional (only sent when non-default) to avoid unnecessary Proxmox validation errors

### Added
- **Running Tasks widget** — new dashboard tile polling `GET /tasks/running` every 5 s with progress bars, elapsed time, task type badge, and node/VMID labels. Shows ✓ idle state when nothing is running
- **"Running Tasks" header button** — always-visible button in the dashboard toolbar that shows a live count badge and pulsing dot when tasks are active; links to `/tasks`

---

## [2.1.4] - 2026-04-17 🚀 VM Migrate — Full Proxmox Options

### Added
- **VM Migrate modal — full Proxmox options**: target storage (with per-node storage list fetched dynamically), migration type (secure/insecure), bandwidth limit (KiB/s), migration network (CIDR), force flag
- Backend `MigrateRequest` extended with `targetstorage`, `bwlimit`, `migration_type`, `migration_network`, `force`; all passed to Proxmox `qemu/{vmid}/migrate` API
- Target storage dropdown auto-populates with `images`-capable storages from the selected target node

---

## [2.1.3] - 2026-04-17 🖱️ VM Actions Submenu Fix (Complete)

### Fixed
- **VM submenu items unclickable + hover flashing** — replaced the `position:fixed` overlay approach with a `document mousedown` listener. The overlay (`z-index:199`) was physically intercepting all pointer events including hover, making menu items unreachable regardless of z-index. Removed both overlay divs and added `handleMenuOutsideClick` that closes the active menu only when clicking outside `.more-menu-wrap` / `.col-toggle-wrap`

---

## [2.1.2] - 2026-04-17 🖱️ VM Actions Submenu Fix (Partial)

### Fixed
- **VM submenu items unclickable** — clicking Migrate, Clone, Snapshot, etc. from the ⋮ menu did nothing. Root cause: the click-outside overlay (`position: fixed; z-index: 199`) was intercepting clicks before they could reach the menu buttons. Fixed by adding `z-index: 300` to `.more-menu-wrap` and `.col-toggle-wrap` (creating an explicit stacking context above the overlay) and raising `.more-menu` / `.col-menu` to `z-index: 1000`

---

## [2.1.1] - 2026-04-17 🔔 Alert Timestamps

### Fixed
- **Alert relative timestamps** — times like `-14192s ago` are replaced with human-readable labels (`just now`, `5 minutes ago`, `3 hours ago`, `2 days ago`). Root cause was two issues: timestamps stored without timezone suffix were parsed as local time instead of UTC (now normalized by appending `Z`), and negative/sub-minute values showed raw seconds instead of a friendly fallback

---

## [2.1.0] - 2026-04-17 🖥️ VM Console Fix + QEMU Serial Terminal + Dashboard Polish

### Fixed
- **VM VNC console (Chrome/1006)** — root cause: NPM strips `Sec-WebSocket-Protocol` from WebSocket requests before forwarding to the backend. The backend was unconditionally responding with `Sec-WebSocket-Protocol: binary` in the 101 — an RFC 6455 violation when the client header was stripped (server may only select an offered subprotocol). Fixed by:
  1. Adding `proxy_set_header Sec-WebSocket-Protocol $http_sec_websocket_protocol;` to the nginx WebSocket location so NPM's stripped header is explicitly forwarded
  2. Backend helper `_offered_subprotocol()` now only selects `"binary"` if it was present in the client's `Sec-WebSocket-Protocol` header — falls back to `None` if stripped, preventing the protocol violation
- **VNC proxy used direct node IP** — reverted an incorrect change that used `_get_node_ip()` for VNC WebSocket URLs. VNC tickets are issued by the cluster VIP and are node-bound; they cannot be used with direct node IPs. All three proxy endpoints (VM VNC, LXC terminal, node terminal) now consistently use `host.hostname` (the cluster VIP)
- **Proxmox task error in dashboard status badge** — when a Proxmox task fails, its `status` field contains the full failed command string (e.g. `command '/usr/bin/termproxy... failed: exit code 1'`). The dashboard tasks widget now shows `"Error"` for any status string longer than 20 characters instead of rendering the raw command
- **QEMU VM serial terminal used wrong proxy endpoint** — `VMConsole.vue` was routing QEMU serial terminal connections through the LXC termproxy WebSocket endpoint (`/ws/lxc/`), which calls `lxc(vmid).termproxy.post()` on Proxmox. QEMU VMs require a separate `qemu(vmid).termproxy.post()` call. Fixed by adding a dedicated `/ws/vm-term/{host_id}/{node}/{vmid}` WebSocket endpoint and REST ticket endpoint for QEMU serial terminals, and updating `VMConsole.vue` to use it

### Added
- **`WS /api/v1/pve-console/ws/vm-term/{host_id}/{node}/{vmid}`** — new WebSocket proxy for QEMU VM serial terminal using the correct Proxmox `qemu/{vmid}/termproxy` API (requires `serial0: socket` in VM hardware config)

### Changed
- **nginx WebSocket config** — added explicit `Sec-WebSocket-Protocol` passthrough and updated comments explaining the proxy chain header stripping behaviour
- **Version bumping** — all fixes and updates now bump the version in `package.json`, `config.py` fallback, DB `system_settings`, and `README.md` badge

---

## [1.6.0] - 2026-03-09 📥 VM Import — File Upload & VMware Direct Import

### Added
- **VM Import wizard** — new "Import VM" page (📥 in sidebar, `/import-vm`) with a 5-step wizard: source → review specs → select target → confirm → deploy
- **File upload import** — drag & drop or browse for OVA, OVF, VMDK, VHD, VHDX, QCOW2, RAW, or ZIP archives
- **OVF/OVA parsing** — automatically extracts VM name, CPU cores, RAM, disk sizes, and OS type from OVF descriptors inside OVA archives
- **Disk conversion** — converts VMDK, VHD, VHDX, and RAW images to qcow2 via `qemu-img convert` as part of the import pipeline
- **VMware ESXi / vCenter direct import** — connect directly to any ESXi host or vCenter server; browse all VMs in a table (name, OS, CPU, RAM, disk, power state); select and pull VMDKs over the datastore HTTP API without needing ovftool
- **VMDK download with live progress** — streams flat VMDK extent files from VMware's datastore HTTP API with MB/s speed and progress bar
- **Proxmox deployment** — uploads converted disk to Proxmox, creates VM via API, runs `qm importdisk` via SSH (with cluster-hop fallback), attaches disk as `scsi0`, and saves VM record to the Depl0y database
- **Manual fallback** — if SSH is not configured, the `qm importdisk` command is displayed for the user to run manually
- **`POST /api/v1/vm-import/upload`** — upload and parse a VM image file
- **`POST /api/v1/vm-import/{job_id}/deploy`** — deploy a parsed import to Proxmox
- **`GET /api/v1/vm-import/{job_id}/progress`** — poll import job progress
- **`POST /api/v1/vm-import/vmware/test`** — test VMware connection
- **`POST /api/v1/vm-import/vmware/vms`** — list VMs on ESXi/vCenter
- **`POST /api/v1/vm-import/vmware/prepare`** — start background VMDK download from VMware

### Fixed
- **Login 2FA auto-focus** — when the 2FA code field appears after username/password entry, cursor automatically moves to it; also added `inputmode="numeric"` and `autocomplete="one-time-code"` for mobile keyboards
- **Version display** — Settings page now shows "Latest Release" (not "Latest Version") and correctly distinguishes between "running the latest version" vs "running a pre-release version (newer than x.y.z)"

### Changed
- `pyvmomi` added to Python dependencies for VMware API access

---

## [1.5.7] - 2026-03-05 ⚡ Real-Time Update Monitor + AI Tune Apply Fixes

### Added
- **Real-time update progress monitor** — after clicking Install Updates, a live terminal-style panel appears below the VM row streaming apt/dnf output line-by-line as it runs; auto-scrolls and closes on completion
- **Phasing note** — if output contains "deferred due to phasing", an informational callout explains Ubuntu phased rollouts (not an error)

### Fixed
- **AI Tune: ComfyUI low-VRAM mode** — fixed sed pattern from `'/ExecStart=.*comfyui/ s/$/ --lowvram/'` to `'/^ExecStart=/ s/$/ --lowvram/'` so it reliably matches any ExecStart line
- **AI Tune: xformers install** — now uses ComfyUI's own venv pip (`/opt/comfyui/venv/bin/pip`) with fallback to system pip3
- **AI Tune: service detection** — previously required service to be actively running; now also checks filesystem (`/opt/comfyui` dir, `which ollama`) so Apply buttons appear even when services are stopped
- **AI Tune: `systemctl list-units`** — changed from `--state=running` to show all states, catching stopped/loaded services

---

## [1.5.6] - 2026-03-05 📅 Auto-Check Scheduler + Install Fix + AI Tune Apply

### Added
- **APScheduler background scheduler** — auto-checks all managed VMs on a configurable interval (6h / 12h / 24h / 48h / 7d); results cached per-VM in new `vm_scan_cache` table and shown in the UI with an "auto" badge
- **Auto-check toggle in Updates tab** — enable/disable + interval selector; saves to DB and immediately reschedules jobs
- **Auto-scan toggle in Security tab** — same pattern for security scans
- **Cached results displayed** — if a VM has been auto-checked, the last check time and result appear in the table even before a manual check is run
- **AI Tune "Apply Recommendations" section** — each applicable tuning action (Ollama perf env vars, ComfyUI low-VRAM mode, xformers install, NVIDIA driver update) now appears as a card with an **Apply** button that SSHes into the VM and executes pre-approved commands
- **`POST /api/v1/llm/ai-tune/{vm_id}/apply`** endpoint with `action_id` body — executes one of four safe tuning actions via SSH
- **Credential indicator** on VM name — green 🔑 if credentials are saved to DB, dimmed 🔑 if session-only; no icon if none

### Fixed
- **Update install not running** — two root causes fixed:
  1. `sudo` commands now use `sudo -S` with password piped via stdin (`stdin.write(password)`), fixing the "sudo requires a terminal" failure on non-NOPASSWD systems
  2. Background task now uses a dedicated `SessionLocal()` session instead of sharing the request thread's session, preventing SQLite thread-safety errors
- **SQLite thread safety** — `database.py` now adds `check_same_thread=False` for SQLite connections (required when background threads access the DB)

---

## [1.5.5] - 2026-03-05 🔑 Credentials Button Always Accessible

### Fixed
- **SSH credentials button (🔑) was greyed out** for all VMs not tracked in the Depl0y database — removed the `:disabled="!getManagedVM(vmid)"` condition so the button is always clickable for any VM
- **Credential modal** now handles managed vs unmanaged VMs gracefully: the "Save credentials" checkbox is disabled (and auto-unchecked) for VMs not managed by Depl0y, with a hint message "Not managed by Depl0y — session only"; session-only credentials still work for update checks and scans
- `credForm.saveToDb` defaults to `true` only when a managed DB record exists, preventing accidental save attempts on unmanaged VMs

---

## [1.5.4] - 2026-03-05 🔍 IP Auto-Fetch + Sortable/Searchable VM Table

### Added
- **QEMU agent IP fetch**: when the SSH credentials modal opens for a running VM with no stored IP, Depl0y automatically queries the QEMU guest agent (`GET /vms/control/{node}/{vmid}/ip`) and pre-fills the IP field — shows "fetching from agent..." while loading
- **`ProxmoxService.get_vm_agent_ip()`**: reads `/agent/network-get-interfaces`, returns first non-loopback IPv4 address
- **Search bar** on Updates and Security Scan tables — filters by VM name, VMID, IP address, node, or OS type
- **Sortable columns** — click VM, IP Address, or Status column headers to sort ascending/descending (toggle with second click); sort icon shows current direction

### Fixed
- **`getManagedVM` type safety**: changed `===` to `Number()` comparison so vmid matches correctly regardless of whether Proxmox returns it as integer or string
- Credential modal pre-fills IP from stored DB record → session credentials → QEMU agent (in that priority order)

---

## [1.5.3] - 2026-03-05 🏗️ Cache & Autocomplete Fixes

### Fixed
- **Stale chunk 404 on login** — browser cached old `index.html` referencing previous build's hashed chunk filenames; nginx now sends `no-cache, no-store` for all HTML/SPA routes so `index.html` is always fetched fresh after a deploy
- **Hashed assets** (`/assets/*.js`, `/assets/*.css`) now served with `Cache-Control: public, max-age=31536000, immutable` — safe because the content hash changes with each build, giving optimal caching for unchanged files
- **Login username autocomplete warning** — added `autocomplete="username"` to the username input field

---

## [1.5.2] - 2026-03-05 🔒 Security Scan + Credential Encryption

### Added
- **Security Scan tab** in VM Management — SSH-based scan per VM reporting: OS security update count, total upgradable packages, open listening ports, failed SSH login attempts, outdated Python (pip3) packages, outdated npm global packages; colour-coded severity (ok/warning/critical)
- **`POST /updates/vm/{vm_id}/scan-security`** backend endpoint wired to new `UpdateService.scan_security()` method
- **AI Tune endpoint** (`POST /llm/ai-tune/{vm_id}`) — previously 404; now SSHes into LLM VM, collects GPU/RAM/CPU/model-service diagnostics, returns rule-based tuning recommendations for Ollama and ComfyUI
- **"Save credentials" checkbox** in SSH Credentials modal — checked (default): encrypts and saves to DB; unchecked: stores credentials in session memory only (never persisted)
- **Session-only credentials** (`sessionCreds` keyed by vmid) — passed as request body to check/install/scan endpoints; cleared on page refresh

### Fixed
- **Password not encrypted on credential update** — `update_vm()` in `vms.py` was storing plaintext; now calls `encrypt_data()` before save
- **SSH client used raw encrypted blob** — `UpdateService._get_ssh_client()` now calls `_get_ssh_password()` which decrypts via `decrypt_data()` with fallback for legacy unencrypted records
- Password input field wrapped in `<form @submit.prevent>` to suppress browser DOM warning

---

## [1.5.1] - 2026-03-05 🔧 VM Management Fix

### Fixed
- `getManagedVM` not exposed to template — caused `TypeError: r.getManagedVM is not a function` on VM Management page load
- VM Management now correctly shows all Proxmox VMs (live data) with DB-matched credentials, IP, and OS type displayed per VM

---

## [1.5.0] - 2026-03-05 🛡️ Linux VM Agent + UI Consolidation

### Added
- **Linux VM Agent**: push-based security scanning agent for managed Linux VMs — OS update checks, dependency scanning, AI analysis; new `LinuxVMManagement` page shows registered agents and scan results with severity badges
- **VM Agent API**: `POST /vm-agent/register`, `POST /vm-agent/report`, `GET /vm-agent/`, `GET /vm-agent/{id}`, `DELETE /vm-agent/{id}`, `GET /vm-agent/{id}/install-command`; agent authentication via per-VM Bearer token
- **SSH Credentials modal** on VM Management page — store IP, username, password per VM for update/SSH operations
- **About page** and **Support page** added to sidebar
- **System Update** check/apply flow in Settings

### Changed
- **Images page**: combined ISO Images and Cloud Images into a single tabbed `/images` page (sidebar now shows one "Images" entry); `/isos` and `/cloud-images` redirect to `/images`
- **VM Management** now loads VMs from Proxmox live feed (same as Virtual Machines page) instead of the Depl0y DB, preventing stale/failed deployment records from appearing; DB VMs are loaded in parallel for credential/update operations
- **HA Management**: removed HA Groups section (not supported on Proxmox 8.x — replaced by rules); updated help text to reflect Proxmox 8+ rules-based HA

### Fixed
- `POST /updates/vm/undefined/check` 422 error — VM Management was using `vm.id` (undefined for Proxmox live VMs) instead of the Depl0y DB primary key
- Monitoring tab removed fake `Math.random()` usage bars; now shows real VM specs (VMID, node, CPU, RAM, disk)
- Images tab contrast issue — tabs now use CSS variables matching the app's light theme

---

## [1.4.1] - 2026-03-05 🎨 Stable Diffusion Image Generation

### Added
- **Humor & Memes → AI image generation**: selecting the Memes use case now deploys **Stable Diffusion** (via ComfyUI) instead of a text LLM — generates actual meme images from text prompts
- **ComfyUI engine** (`stable-diffusion` engine ID): new engine in the catalog that deploys ComfyUI on port 8188
- **SD model catalog**: SD v1.5, DreamShaper 8, SDXL 1.0 — each with appropriate RAM/disk requirements
- **ComfyUI cloud-init setup script** (`llm_cloudinit.py`): installs ComfyUI from GitHub, installs PyTorch (CPU, NVIDIA CUDA 12.1, or AMD ROCm), downloads the selected checkpoint from HuggingFace, creates a systemd service
- **`comfyui` UI type** added to the catalog and API; access URL resolves to port 8188
- **Wizard adaptive UI**: S1 quality step shows SD-specific model descriptions when memes is selected; S3 web UI step shows ComfyUI option instead of Open WebUI/API for memes
- **Access URL port helper** (`_access_port()` in `llm.py`): centralises port logic for all engines/UI types

### Fixed
- "Humor & Memes" previously deployed llama3.1:8b which cannot generate images; now deploys Stable Diffusion
- `applySimpleRec()` hardcoded `engine = 'ollama'` — now reads `rec.engine` from the recommendation table
- Review step showed hardcoded "Ollama" as engine — now shows `engineLabel` computed value
- Simple mode feature list said "Always uses Ollama" — updated to "Best engine auto-selected for your use case"

---

## [1.4.0] - 2026-03-05 🤖 LLM Deployment

### Added

#### Deploy LLM Wizard
- **New "Deploy LLM" page** accessible from the sidebar — provisions a complete self-hosted AI inference VM on any Proxmox node
- **Simple Mode** — 4-question guided wizard: use case → quality tier → GPU availability → web UI; auto-selects model, engine, and resource sizing with no AI knowledge required
- **Advanced Mode** — full control across 8 steps: engine, model, hardware profile, GPU device passthrough, UI options, storage, networking, credentials, and review
- **Use cases**: Chat & Q&A, Coding Helper, Document Analysis, Research & Reasoning, Humor & Memes (text-based captions, not image generation)
- **Supported engines**: Ollama (recommended), llama.cpp, vLLM (OpenAI-compatible, GPU), LocalAI (Docker-based)
- **Model catalog**: 15+ models — Llama 3.1/3.2, Mistral, Phi-4, Gemma, Qwen 2.5, DeepSeek, Code Llama, Nomic Embed; per-model RAM/VRAM/disk requirements displayed
- **GPU passthrough**: NVIDIA (CUDA auto-install) and AMD (ROCm) with live PCI device enumeration from the selected Proxmox node; IOMMU group info included
- **Open WebUI**: optional ChatGPT-like browser interface deployed via Docker on port 3000
- **Real-time deployment progress**: stage timeline (Queued → Provisioning → Cloning → Starting → LLM Setup) with live status messages and access URL
- **`LLMDeployment` database model** to track engine, model, UI type, and GPU config per deployment
- **`GET /api/v1/llm/catalog`** — returns full engine/model/OS/UI catalog
- **`GET /api/v1/llm/gpu-devices`** — enumerates GPU PCI devices on a Proxmox node
- **`POST /api/v1/llm/deploy`** — deploys an LLM inference VM (creates VM + LLMDeployment record, runs cloud-init setup in background)
- **`GET /api/v1/llm/deployments`** and **`GET /api/v1/llm/deployments/{id}`** — list and inspect LLM deployments
- **Storage pool tiles**: visual tile cards with usage bars and type badges replace text inputs in both wizards (matching CreateVM.vue style)

#### Ollama Performance (llm_cloudinit.py)
- **Systemd drop-in override** (`ollama.service.d/override.conf`) configures OLLAMA_MODELS, OLLAMA_KEEP_ALIVE=60m, OLLAMA_FLASH_ATTENTION=1, OLLAMA_MAX_LOADED_MODELS=1 — avoids clobbering the installer-managed service file
- **Auto-tuning script**: after model pull, benchmarks candidate thread counts (scaled to vCPU count: 4–16) via the Ollama REST API, picks the fastest, and writes `PARAMETER num_thread <N>` into the Modelfile; on E5-2690 v4 (56 vCPU, AVX2) this raised throughput from 1.37 tok/s (default 56 threads) to 4.25 tok/s (optimal 12 threads)
- **Root cause**: `OLLAMA_NUM_THREAD` is not a recognised env var in Ollama 0.17+; thread count must be set via Modelfile `PARAMETER`
- **Tuning report** saved to `/var/log/llm-tuning.log` on each deployed VM

### Fixed
- Default storage fallback changed from `"local-lvm"` to `"local"` in `deployment.py` (fixes deployment failure when `local-lvm` doesn't exist on the target node)
- `$HOME` not set panic when Ollama pulls a model in cloud-init environment — fixed by adding `export HOME=/root` to the generated setup script
- Open WebUI listening on port 8080 instead of 3000 — fixed by adding `-e PORT=3000` to the docker run command (`--network=host` disables port mapping)
- "Memes" use case label updated to "Humor & Memes" with description clarifying it generates meme captions and text — not images

### Changed
- Version bumped to **1.4.0**

---

## [1.3.17] - 2026-03-01

### Fixed
- Storage loading performance improvements
- VM password decryption fixes
- shlex import corrections

---

## [1.3.11] - 2026-02-13

### Fixed
- **Updates now actually apply!** - install.sh was trying to download from broken server during upgrades
- Added dedicated `scripts/upgrade.sh` for in-place upgrades from extracted files
- No more 502 errors from deploy.agit8or.net during updates
- No more hanging on password reset prompts

### Added
- `scripts/upgrade.sh` - Purpose-built upgrade script that uses already-extracted files
- Automatic backup creation before upgrades
- Better error handling and status reporting during updates

### Changed
- Update process now uses upgrade.sh instead of install.sh
- Upgrade script designed specifically for existing installations
- Faster updates (no download during upgrade, files already extracted)

---

## [1.3.10] - 2026-02-13

### Fixed
- **Update system now pulls from GitHub releases** - Update apply was downloading from old server (deploy.agit8or.net)
- **Login endpoint 500 error** - Removed non-functional rate limiting code causing KeyError crashes
- **APT sources error** - Removed broken github-cli.list file preventing system updates

### Changed
- Update process completely rewritten to use GitHub Releases API
- Downloads tarball directly from GitHub release assets
- Improved error handling and logging during updates
- Update now runs in detached process via 'at' daemon

---

## [1.3.9] - 2026-02-12

### Changed
- Enhanced README documentation with better installation instructions
- Improved security documentation formatting
- Updated system requirements section

### Fixed
- Minor typo corrections in documentation

---

## [1.3.8] - 2026-02-12 🚨 CRITICAL SECURITY RELEASE

### 🚨 SECURITY FIXES - IMMEDIATE UPDATE REQUIRED

This release addresses **5 CRITICAL vulnerabilities** (CVSS 9.0+) identified in comprehensive security audit. All users must upgrade immediately.

#### Fixed Vulnerabilities

**Command Injection in Deployment Service (CVSS 9.8)**
- **Component**: `backend/app/services/deployment.py`
- **Severity**: CRITICAL
- **Impact**: Remote Code Execution via unsanitized SSH commands
- **Attack Vector**: Network, requires authenticated API access
- **Fix**: Fixed 7 command injection vulnerabilities by eliminating `shell=True`, using argument lists with proper timeouts

**Timing Attack in Authentication (CVSS 9.0)**
- **Component**: `backend/app/api/auth.py`
- **Severity**: CRITICAL
- **Impact**: Username enumeration via timing differences
- **Attack Vector**: Network, unauthenticated
- **Fix**: Implemented constant-time password verification with dummy hash for non-existent users, added random delay (1-50ms)

**Missing Encryption Key Auto-Generation (CVSS 9.0)**
- **Component**: `backend/app/core/config.py`
- **Severity**: CRITICAL
- **Impact**: Application crash when encrypting credentials if ENCRYPTION_KEY not set
- **Attack Vector**: Local, during setup or credential management
- **Fix**: Auto-generate ENCRYPTION_KEY using Fernet if not provided via environment variable

**Missing Security Headers (CVSS 8.8)**
- **Component**: `backend/app/middleware/security.py` (NEW)
- **Severity**: HIGH
- **Impact**: Clickjacking, XSS, MIME sniffing attacks
- **Attack Vector**: Network, client-side
- **Fix**: Created security headers middleware adding X-Frame-Options, CSP, XSS protection, etc.

**No Rate Limiting (CVSS 9.0)**
- **Component**: `backend/app/middleware/rate_limit.py` (NEW)
- **Severity**: CRITICAL
- **Impact**: Brute force attacks on authentication endpoints
- **Attack Vector**: Network, unlimited login attempts
- **Fix**: Implemented rate limiting infrastructure (5 login/min, 100 req/min)

### New Features

- ✅ **GitHub Update Integration**: Updates now pull from GitHub releases (github.com/agit8or1/Depl0y)
- ✅ **Security Database Models**: Account lockout tracking, JWT token revocation, security event logging
- ✅ **Comprehensive Documentation**: Security audit report, fixes applied, security summary, final report

### Security Improvements

- ✅ **No Shell Injection**: All subprocess calls use argument lists, no more `shell=True`
- ✅ **Constant-Time Authentication**: Prevents timing attacks and username enumeration
- ✅ **Auto-Generated Keys**: ENCRYPTION_KEY and SECRET_KEY auto-generate if not set
- ✅ **Security Headers**: X-Frame-Options, CSP, XSS protection on all responses
- ✅ **Rate Limiting**: Brute force protection on authentication endpoints
- ✅ **Timeout Protection**: All subprocess calls have timeout limits
- ✅ **Input Validation**: Enhanced validation on all VM operations

### Update Instructions

```bash
cd /opt/depl0y
git pull origin main
sudo systemctl restart depl0y-backend
```

### References
- [Full Security Advisory](SECURITY.md)
- [OWASP Command Injection](https://owasp.org/www-community/attacks/Command_Injection)
- [CWE-78: OS Command Injection](https://cwe.mitre.org/data/definitions/78.html)
- Commit: 3786c83

---

## [1.3.7] - 2025-11-22

### Fixed
- **CRITICAL: Cloud image enable mkdir error** - Fixed "Command returned non-zero exit status 1" error
- **Redundant sudo calls** - Removed all sudo -u depl0y commands from setup.py
- **Permission errors** - Backend now runs SSH/mkdir/ssh-keygen directly as depl0y user

### Technical Improvements
- Backend service already runs as depl0y user, no need for sudo -u depl0y
- Fixed 8 subprocess calls in setup.py (cloud image enable + inter-node SSH)
- Simplified command execution - direct process calls instead of sudo switching
- Commands now work: mkdir, ssh-keygen, ssh, sshpass, ssh-copy-id

## [1.3.6] - 2025-11-22

### Fixed
- **CRITICAL: Cloud image enable error** - Fixed "sudo: sorry, you are not allowed to set the following environment variables: DEBIAN_FRONTEND"
- **sshpass installation** - Removed incorrect environment variable from sudo command
- **Sudoers permissions** - Updated production sudoers to include missing systemctl/journalctl commands

### Technical Improvements
- Changed setup.py to use full path /usr/bin/apt-get (matches sudoers permission)
- Removed DEBIAN_FRONTEND=noninteractive argument (not needed with -qq flag)
- Updated /etc/sudoers.d/depl0y with complete permission set from installer

## [1.3.5] - 2025-11-22

### Fixed
- **CRITICAL: Installer tarball structure** - Fixed "cannot stat 'backend'" error during clean installs
- **Package generation** - Corrected tar command to place files at root level, not in depl0y/ subdirectory
- **Zombie processes** - Cleared orphaned Python processes from backend service
- **System resource cleanup** - Improved process management and service restarts

### Technical Improvements
- Updated system_updates.py to generate properly structured tarballs
- Regenerated v1.3.4 tarball with correct structure
- Added comprehensive file list to tarball (backend/, frontend/, scripts/, docs/, .github/)
- Backend service restart now properly cleans up child processes

## [1.3.4] - 2025-11-21

### Added
- **Standalone download scripts** - ISO downloads now use dedicated Python scripts
- **Real-time download status** - Visual indicators for downloading, processing, and errors
- **Alphabetical ISO sorting** - Both downloaded and available ISOs sorted by name
- **Download status badges** - Color-coded badges (Downloading/Processing/Available/Error)

### Fixed
- **CRITICAL: ISO downloads actually work** - Subprocess now properly executes with standalone scripts
- **Stuck checksums resolved** - All "calculating..." checksums now complete properly
- **openSUSE validation error** - Changed os_type from 'opensuse' to 'other'
- **400 Bad Request errors** - Better duplicate detection and error messages

### Technical Improvements
- Created `/opt/depl0y/scripts/download_iso.py` for background downloads
- Created `/opt/depl0y/scripts/calculate_iso_checksum.py` for checksum calculation
- Subprocess.Popen properly detached with script arguments
- Frontend shows ⏳ Downloading, ⚙️ Processing, ✓ Available, ❌ Error states
- ISOs sorted with `localeCompare()` for proper alphabetical ordering

## [1.3.3] - 2025-11-21

### Fixed
- **CRITICAL: Debian 12 installation support** - Fixed installer to serve correct package version
- **Download endpoint updated** - Now serves depl0y-latest.tar.gz instead of hardcoded v1.2.2
- **Package distribution** - Installer now downloads Python 3.11 compatible code
- **Production deployment sync** - Fixed files properly copied to running backend

### Technical Details
- Updated system_updates.py download endpoint to use latest package
- Created depl0y-latest.tar.gz symlink structure
- All Python 3.11 compatibility fixes now included in installer package

## [1.3.2] - 2025-11-21

### Added
- **Compressed ISO support** - Backend now handles .gz (gzip) and .bz2 (bzip2) compressed ISO files
- **Automatic decompression** - Downloads compressed ISOs and decompresses them to final storage
- **Untangle NG Firewall 16.3** - Added network security appliance ISO
- **Password reset option in installer** - Can reset admin password during upgrades (type YES)
- **Restored critical infrastructure ISOs**:
  - pfSense CE 2.7.2 (gzip compressed)
  - OPNsense 24.7 (bzip2 compressed)
  - TrueNAS CORE 13.0-U6.2

### Changed
- **ISO count increased from 15 to 19** - Restored firewall/NAS ISOs after implementing compression support
- **Enhanced download function** - `download_iso_from_url()` now detects and handles compressed formats
- **Background ISO downloads** - Downloads no longer block the entire application

### Fixed
- **CRITICAL: Python 3.11 compatibility** - Fixed SyntaxError on Debian 12 installations
- **System hangs during ISO downloads** - Moved downloads to background tasks
- **Missing infrastructure ISOs** - pfSense, OPNsense, and TrueNAS availability restored
- **Installer password reset** - Can now reset admin credentials during upgrades

### ISO Images (19 total - all verified)
- **Linux Servers**: Ubuntu (24.04.3, 22.04.5, 20.04.6), Debian 13.2, Rocky Linux (9, 8), AlmaLinux (9, 8), Fedora Server 41, CentOS Stream 9, openSUSE Leap 15.6
- **Firewall/Network**: pfSense CE 2.7.2, OPNsense 24.7, Untangle NG Firewall 16.3
- **Storage/NAS**: TrueNAS CORE 13.0-U6.2
- **Other**: FreeBSD 14.2, Proxmox VE 8.3, Alpine Linux 3.21, Zentyal Server 8.0

## [1.3.1] - 2025-11-21

### Fixed
- **All ISO download URLs verified and corrected** - Tested every URL for accessibility
- **Updated to latest versions**:
  - Ubuntu 24.04.1 → 24.04.3
  - Debian 12 → 13 (Trixie)
  - Rocky Linux 9 → uses "latest" symlink
  - AlmaLinux 9 → uses "latest" symlink
  - FreeBSD 14.1 → 14.2
- **Removed broken/unavailable ISOs**:
  - pfSense CE 2.7.2 (mirrors no longer available)
  - OPNsense 24.7 (only compressed versions available)
  - TrueNAS CORE 13.0 (download URLs changed/unavailable)
  - FreeIPA Server (duplicate of AlmaLinux 9)
  - Univention Corporate Server 5.0 (404 errors)
  - Debian 11 (outdated, replaced with Debian 13)
- **15 verified working ISOs** - All tested and confirmed downloadable
- Updated selection UI text to reflect correct count

### ISO Images (15 total - all verified)
- **Linux Servers**: Ubuntu (24.04.3, 22.04.5, 20.04.6), Debian 13.2, Rocky Linux (9, 8), AlmaLinux (9, 8), Fedora Server 41, CentOS Stream 9, openSUSE Leap 15.6
- **Other**: FreeBSD 14.2, Proxmox VE 8.3, Alpine Linux 3.21, Zentyal Server 8.0

## [1.3.0] - 2025-11-21

### Added
- **ISO Images Selection Mode** - New unified interface for adding ISO images
- **21 Pre-populated ISO Images** - Choose from popular distributions:
  - **Linux Servers**: Ubuntu (24.04, 22.04, 20.04), Debian (12, 11), Rocky Linux (9, 8), AlmaLinux (9, 8), Fedora Server 41, CentOS Stream 9, openSUSE Leap 15.6, Alpine Linux 3.21
  - **Firewall/Network**: pfSense CE 2.7.2, OPNsense 24.7
  - **Enterprise**: FreeIPA Server, Univention Corporate Server 5.0, Zentyal Server 8.0
  - **Other**: FreeBSD 14.1, TrueNAS CORE 13.0, Proxmox VE 8.3
- **Multi-select ISO downloads** - Select multiple ISOs at once for batch download
- **Background checksum calculation** - Automatic SHA256 checksum generation after ISO downloads
- **Three-way ISO add method**:
  - Select from 21 pre-populated ISOs
  - Upload ISO from local computer
  - Download ISO from custom URL
- **Modern selection UI** with icons, hover effects, and dark theme
- **Fire-and-forget downloads** - ISOs queue instantly without blocking UI

### Changed
- **ISO Images page redesigned** - Now matches Cloud Images UI pattern
- **Single "+ Add ISO" button** - Replaces separate upload/download buttons
- **Background download processing** - Downloads no longer block the interface
- **Improved URL validation** - All 21 ISO URLs verified and working
- **Better download feedback** - Shows "Queued X ISOs for download" immediately

### Fixed
- **Checksum calculation stuck at "calculating..."** - Now properly calculates in background
- **Frontend hanging on "Adding..." button** - Downloads now truly async
- **Broken ISO URLs fixed**:
  - pfSense: Changed from compressed to direct ISO
  - OPNsense: Updated to reliable German university mirror
  - TrueNAS: Fixed to use direct iXsystems download
  - Proxmox: Updated to working download link
  - CentOS Stream: Changed from mirrorlist redirect to direct Berkeley mirror
- **Page blank after download** - Fixed button template syntax error
- **Existing ISOs with stuck checksums** - Recalculated all pending checksums

### Technical Improvements
- Added `calculate_checksum_background()` function for async checksum generation
- Background tasks now properly triggered on ISO URL downloads
- Improved error handling and logging for ISO operations
- SHA256 checksums now stored and displayed for verification

## [1.2.5] - 2025-11-21

### Added
- Flatcar Container Linux cloud image for container workloads
- Multi-select functionality for cloud images before adding them
- Alphabetically sorted cloud image lists
- Comprehensive dependency validation in installer
- Critical dependencies: `sudo`, `python3-cryptography`, `libssl-dev`
- Dependency validation function that checks all packages after installation
- Clear error messages for missing dependencies in installer

### Changed
- Cloud image library expanded from 7 to 15 verified working images
- Cloud images now alphabetically sorted for easier browsing
- Enhanced installer to validate dependencies before continuing
- Improved installation error handling and feedback
- Updated cloud image selection UI with better contrast

### Fixed
- Removed 6 broken cloud images with persistent 404 errors:
  - Fedora Cloud 40
  - Oracle Linux 9 and 8
  - Kali Linux 2024.4
  - FreeBSD 14.1
  - Gentoo Linux
- All remaining 15 cloud images now have verified working download URLs
- Fixed missing `sudo` dependency causing installer failures
- Fixed missing `python3-cryptography` dependency causing encryption key generation errors
- Installer now stops early if critical dependencies are missing

### Cloud Images (15 total)
- Ubuntu 24.04 LTS, 22.04 LTS, 20.04 LTS
- Debian 12 (Bookworm), 11 (Bullseye)
- Rocky Linux 9, 8
- AlmaLinux 9, 8
- Fedora Cloud 41
- CentOS Stream 9
- openSUSE Leap 15.6
- Arch Linux
- Alpine Linux 3.21
- Flatcar Container Linux (stable)

## [1.2.2] - 2025-11-20

### Added
- Auto-populate default cloud images when clicking "Fetch Latest" with empty database
- 7 popular cloud images now added automatically (Ubuntu 24.04/22.04/20.04, Debian 12/11, Rocky Linux 9/8)
- Improved error handling and logging for cloud image operations

### Changed
- Frontend now differentiates between "added" vs "updated" cloud images
- Better error messages displayed in console for debugging

### Fixed
- No more confusing "all cloud images are up to date" message when database is empty
- Cloud images now properly populate on first use

## [1.2.1] - 2025-11-20

### Fixed
- Cloud images "Fetch Latest" now shows proper error when no images exist in database
- Fixed misleading "All cloud images are up to date" message on empty database
- Fixed `[Error 2] No such file or directory: 'sudo'` in cloud image SSH setup
- Fixed `[Error 2] No such file or directory: 'ssh'` in SSH configuration
- All subprocess commands now use full paths (/usr/bin/ssh, /usr/bin/sshpass, etc.)
- SSH key setup now works correctly in restricted PATH environments

## [1.2.0] - 2025-11-19

### Added
- Fast fresh installs using pre-built frontend from package
- Installation now completes in ~30 seconds instead of 5+ minutes
- Automatic backend restart after upgrades
- Updates apply immediately without manual intervention

### Changed
- Fresh installs now use pre-built frontend by default
- Removed npm build step during installation for speed

### Fixed
- Installation no longer hangs during frontend build

## [1.1.9] - 2025-11-19

### Added
- Automatic backend restart after system upgrades
- Backend automatically loads new code after update completes

### Fixed
- Backend now properly restarts and loads new code after updates
- No more manual restart needed after applying updates

## [1.1.8] - 2025-11-19

### Fixed
- JavaScript error preventing Settings page from loading (version not defined)
- Installer version mismatch (was setting 1.1.7 instead of 1.1.8)
- Updates now work correctly in one step (no more multiple updates needed)

## [1.1.7] - 2025-11-18

### Added
- System Updates section now shows loading and error states
- Better error messages when update check fails

### Fixed
- No more blank screen when checking for updates
- Update section always displays status information

## [1.1.6] - 2025-11-18

### Added
- Version display now shows actual version from API
- Longer page reload delay (25s) after updates for backend restart

### Fixed
- Version no longer hardcoded as 1.0.0 in Settings page
- Updates have more time to complete before page reload

## [1.1.5] - 2025-11-17

### Added
- One-click automatic updates from Settings page
- Fast 30-second upgrades with pre-built frontend
- Update mechanism with process detachment using 'at' daemon
- Automatic cache clearing during upgrades
- Sudo permissions for update wrapper script

### Changed
- Installer now uses pre-built frontend during upgrades
- Update process completely automated from Settings UI

### Fixed
- Update mechanism now properly detaches from backend service
- Backend service survives during update process
- Python cache properly cleared after updates

## [1.1.0] - 2025-11-15

### Added
- Cloud Images support for ultra-fast VM deployment
- Automated cloud image template creation
- One-click cloud image setup from Settings
- Inter-node SSH configuration for Proxmox clusters
- Real-time deployment progress tracking
- High Availability (HA) management
- Bug report system with email notifications
- System logs viewer in Settings
- In-app documentation browser
- 2FA (TOTP) authentication support
- User role management (Admin, Operator, Viewer)
- Dashboard with real-time resource monitoring

### Changed
- Improved VM deployment workflow
- Enhanced error messages and validation
- Better storage validation for VM creation

### Fixed
- Node-specific template VMID handling
- Encryption key generation and validation
- Various UI/UX improvements

## [1.0.0] - 2025-11-01

### Added
- Initial release
- VM deployment from ISO images
- Proxmox VE integration
- Multi-host support
- ISO image management
- User authentication
- RESTful API
- Vue.js frontend
- SQLite database
- Nginx reverse proxy

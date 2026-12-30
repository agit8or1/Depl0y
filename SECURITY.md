# Security Policy

## Reporting a Vulnerability

**Please do not report security vulnerabilities through public GitHub issues.**

Instead, report them privately in either of these ways:

- **GitHub:** use [Report a vulnerability](https://github.com/agit8or1/Depl0y/security/advisories/new) on the repository's Security tab. Only the maintainers can see the report.
- **Email:** **agit8or@agit8or.net** with the subject line "Depl0y Security Vulnerability".

You should receive a response within 48 hours. If for some reason you do not, please follow up via email to ensure we received your original message.

Please include the following information:

- Type of issue (e.g. buffer overflow, SQL injection, cross-site scripting, etc.)
- Full paths of source file(s) related to the manifestation of the issue
- The location of the affected source code (tag/branch/commit or direct URL)
- Any special configuration required to reproduce the issue
- Step-by-step instructions to reproduce the issue
- Proof-of-concept or exploit code (if possible)
- Impact of the issue, including how an attacker might exploit it

## Disclosure Policy

When we receive a security bug report, we will:

1. Confirm the problem and determine the affected versions
2. Audit code to find any similar problems
3. Prepare fixes for all supported releases
4. Release patched versions as soon as possible

Reports are prioritised by severity, exploitability, exposure and impact.
Actively exploited issues are triaged immediately. Fixes come with regression
tests, and issues users need to act on are published as
[GitHub security advisories](https://github.com/agit8or1/Depl0y/security/advisories).

## Supported Versions

We release patches for security vulnerabilities for the following versions:

| Version | Supported | Notes |
| ------- | --------- | ----- |
| 2.2.x   | :white_check_mark: | Current release line. Security fixes land here. |
| 2.0.x – 2.1.x | :warning: | Not maintained. Upgrade to the latest 2.2.x. |
| 1.x     | :x:       | End of life. Contains fixed critical RCEs — see [Historical advisories](#historical-advisories). |

Always run the [latest release](https://github.com/agit8or1/Depl0y/releases/latest).

## Security & Code Quality

Security, reliability and code quality are part of every change, not a
pre-release step. Every pull request runs the full test suites, static security
analysis (CodeQL and Bandit), linting, dependency and secret scanning, and checks
that code-quality debt does not grow. Dependencies are regularly audited against
published advisories, and a broader audit covering coverage, container images,
SBOMs and performance runs regularly. Releases are signed.

The checks, their baselines and the recorded exceptions are documented in
[docs/TESTING.md](docs/TESTING.md), and the rules every change follows in
[docs/ENGINEERING_STANDARDS.md](docs/ENGINEERING_STANDARDS.md). No software can be
guaranteed free of vulnerabilities; if you find one, please report it as
described above.

## Security Best Practices

When deploying Depl0y in production:

### Authentication
- The installer creates the `admin` account with a random password and shows it once. Change it after the first sign-in
- Enable 2FA (TOTP) for all admin accounts, and require it with
  **Security → 2FA Policy → Require 2FA** (for admins or for everyone). While the
  policy applies to an account that has not enrolled yet, that account can only
  enrol, view its profile and sign out: every other API call, every API key the
  account owns and every console session (VM/LXC console, node shell) is refused
  until it enrols
- Use strong, unique passwords (minimum 12 characters)
- Regularly rotate passwords and API tokens
- Single sign-on (OpenID Connect, **Integrations → OIDC / SSO**) only signs in
  existing Depl0y accounts that are linked to the provider identity; it never
  creates accounts. Leave *link by e-mail* off unless every user of the
  provider is trusted to own the address it reports, and unlink identities
  (same page) when people leave. TOTP and the 2FA policy apply after single
  sign-on exactly as after a password

### Network Security
- Use HTTPS in production (configure SSL/TLS certificates)
- Restrict network access to trusted IPs when possible
- Place Depl0y behind a firewall
- Use a VPN for remote access

### Data Protection
- Regularly backup your database
- Encrypt sensitive data at rest
- Use encrypted connections to Proxmox hosts
- Store encryption keys securely

### System Hardening
- Keep Depl0y updated to the latest version
- Regularly update the host operating system
- Regularly update Proxmox VE to the latest stable version
- Monitor system logs for suspicious activity
- Disable unused features and services

### Access Control
- Follow the principle of least privilege
- Use role-based access control (Admin, Operator, Viewer). Viewers are
  read-only. Operators manage guests (VMs, containers, their disks, snapshots,
  backups, consoles). Physical servers (BMC power, event logs, OS package
  updates), node evacuation, shared storage, cluster join data, Proxmox ACLs
  and global settings are admin-only
- Scope operators and viewers to the Proxmox hosts they need (Users → Host
  Access). Every API route that addresses a Proxmox host, node or VM checks
  that access, and lists only show those hosts; the role still decides what
  the user may do there. Admins reach every host. PBS servers, standalone
  BMCs, ISOs and cloud images are shared and not scoped per host
- Regularly audit user accounts and permissions
- Remove inactive user accounts promptly

### Proxmox Integration
- Use API tokens instead of passwords when possible
- Create dedicated users for Depl0y in Proxmox
- Limit permissions to only what's needed
- Enable Proxmox audit logging

### Database Security
- Use strong database passwords
- Restrict database access to localhost when possible
- Regularly backup the database
- Keep SQLite updated

### Updates
- Use the built-in update mechanism from Settings. It backs up the code, the
  built frontend and the database (`/var/backups/depl0y/<version>-<time>/`) and,
  if the new version fails to install or start, restores all three, so schema
  changes made by the failed version are undone. Changes made between the
  backup and the rollback are lost
- Test updates in a non-production environment first
- Review release notes before applying updates
- Subscribe to release notifications on GitHub

## Scanning this repository

Secret scanning and Dependabot alerts are enabled on GitHub, with push
protection on. Every automated check, and how to run each one locally, is listed
in [docs/TESTING.md](docs/TESTING.md). The security scans in short:

```bash
# Secrets, in the working tree and in full history.
# .gitleaks.toml allowlists confirmed false positives — documentation
# placeholders, npm integrity hashes and browser storage key names.
gitleaks dir . --config .gitleaks.toml
gitleaks git . --config .gitleaks.toml

# Known vulnerabilities in the hash-pinned Python lockfile (what installs get).
pip-audit -r backend/requirements.txt --require-hashes --disable-pip
# CI also audits every pin for every Python version in the universal lock, and the
# lowest versions backend/requirements.in allows; see .github/workflows/security.yml.

# Frontend dependencies.
(cd frontend && npm audit)

# Static security analysis (medium and high findings must be zero).
pip install --require-hashes -r scripts/quality/requirements.txt
bandit -r backend/app scripts --ini .bandit -ll -ii
```

These scans are expected to come back clean apart from advisories recorded in
the changelog as having no published upstream fix, and the reviewed exceptions
listed in [docs/TESTING.md](docs/TESTING.md#exceptions).

## Known Security Considerations

### Credential Storage
- Proxmox credentials are encrypted using Fernet symmetric encryption
- Encryption key must be kept secure and backed up
- Loss of encryption key means loss of stored credentials

### API Security
- API uses JWT tokens for authentication
- Access tokens last the configured session timeout (8 hours by default);
  refresh tokens are httpOnly cookies
- API keys (`X-API-Key: dk_...`) act as their owner and follow the same role
  and mandatory-2FA rules; they cannot open console sessions
- Console WebSockets (`/api/v1/pve-console/ws/...`) never carry the access token.
  The page first calls `POST /api/v1/pve-console/ws-ticket`, which returns a
  random ticket that works once, for about 30 seconds, for that one user and
  that one VM, container or node. Only the ticket appears in the socket URL, so
  proxy and server access logs hold nothing reusable

### Single sign-on (OpenID Connect)
- Authorization-code flow with PKCE (S256), `state` and `nonce`. The state,
  nonce and code verifier are bound to the browser in a 10-minute, encrypted,
  HttpOnly, SameSite=Lax cookie, used once
- The ID token is verified against the provider's JWKS (cached, refetched on
  an unknown key id for key rotation). Only RS/PS/ES 256/384/512 signatures are
  accepted; `none` and HMAC algorithms are refused. `iss` must equal the
  discovered issuer, `aud` must contain the client ID (with `azp` checked),
  `exp`/`iat` are checked with 60 seconds of leeway, and the nonce must match
- The redirect URI comes from the settings, never from the request's Host
  header; the page to return to after sign-in must be a relative path on
  Depl0y itself
- The client secret is stored Fernet-encrypted and never returned by the API
- Single sign-on passes the same checks as a password login: IP allow-list,
  IP and account lockouts, disabled accounts, TOTP, the 2FA policy; successes
  and failures go to the audit log and the login history

### Content-Security-Policy
- nginx (`nginx-depl0y.conf`) and the backend send the same policy: scripts
  only from Depl0y itself and the pinned noVNC / xterm.js releases on
  cdn.jsdelivr.net, no inline script and no `eval`, no framing
  (`frame-ancestors 'none'`), no plugins, connections only to Depl0y (including
  its WebSockets) and the OpenStreetMap geocoder. Styles allow `'unsafe-inline'`
  because xterm.js and Leaflet inject style elements

### Trust of managed hosts (TLS certificates and SSH host keys)
- Connections to Proxmox, PBS, BMCs and VMware without "Verify SSL" are pinned
  to an approved certificate (Settings → TLS certificates); SSH connections to
  nodes and BMCs are pinned to an approved host key (Settings → SSH host keys).
  A changed certificate or key is always refused before credentials are sent
- By default the **first** certificate or key seen for a new host is trusted
  automatically (trust on first use). Such entries are flagged **unconfirmed**
  on those settings pages until an admin compares the fingerprint with the host
  (`openssl x509 -noout -fingerprint -sha256 -in /etc/pve/local/pve-ssl.pem`,
  `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`) and clicks **Confirm**.
  Each first-use trust is also written to the audit log
- If depl0y may be on the same network as an attacker when it first contacts a
  host, set "Unknown hosts" to **Refuse until an admin approves** on both pages
  before adding hosts. New hosts are then held as pending until approved

### Secrets at rest
- Host, BMC and guest passwords, API secrets, TOTP secrets, and mail, Slack, PagerDuty and webhook secrets are
  encrypted with `ENCRYPTION_KEY`. API keys, refresh tokens and VM agent tokens are stored as hashes. Anyone who can
  read both the database and `/etc/depl0y/config.env` can decrypt the first group: protect backups of both

### Files and downloads
- Imported disk images are inspected before use and refused if they point at other files. Archives are extracted
  within limits on entries, size and free space
- ISO and cloud image downloads accept http and https only, never the Depl0y server itself or link-local addresses,
  and check the size limit and the checksum if one is set. Private addresses are allowed, since local mirrors are normal
- Images are not scanned for malware. Use images from sources you trust

### Services in deployed AI VMs
- Ollama, ComfyUI and the other services in an AI VM listen on all of its addresses, most without a login. Keep these
  VMs on a trusted network or put a firewall rule in front of them

More: [architecture](docs/security/architecture.md), [deployment hardening](docs/security/deployment-hardening.md),
[incident response](docs/security/incident-response.md).

## Security Updates

Subscribe to releases on GitHub to receive notifications about security updates:
https://github.com/agit8or1/Depl0y/releases

## Verifying releases

From 2.2.93 every release is signed with [minisign](https://jedisct1.github.io/minisign/).
Each release has three assets: `depl0y.tar.gz`, `SHA256SUMS` and `SHA256SUMS.minisig`.
`install.sh` and the in-app updater check the signature against the release key below
before using the checksum, and refuse unsigned releases. The signature's trusted comment
names the release (`depl0y vX.Y.Z`), so a signature cannot be reused for another version.

Release public key (also in [`minisign.pub`](minisign.pub)):

```
RWSr/WW0BJrhEcOJU3TiPs935jc6Qqy7yjLeuu5l+jaG0jlZ0CaHHRjH
```

To check a release by hand:

```bash
V=vX.Y.Z
for f in depl0y.tar.gz SHA256SUMS SHA256SUMS.minisig; do
  curl -fsSLO "https://github.com/agit8or1/Depl0y/releases/download/$V/$f"
done
minisign -V -P RWSr/WW0BJrhEcOJU3TiPs935jc6Qqy7yjLeuu5l+jaG0jlZ0CaHHRjH -m SHA256SUMS   # expect: Trusted comment: depl0y $V
sha256sum -c SHA256SUMS
```

---

## Historical advisories

### v1.3.8 — December 2025 — critical RCE (fixed)

Multiple remote code execution paths were fixed in v1.3.8: command injection in
the setup and system-update APIs and in the deployment service, plus sensitive
data exposure in logs and a weak cryptographic key. All were resolved by
eliminating `shell=True`, applying `shlex.quote()` to dynamic parameters,
validating input with strict patterns, adding subprocess timeouts, and
generating strong keys. Fixing commit:
[`3786c83`](https://github.com/agit8or1/Depl0y/commit/3786c83).

This is retained for the record. The 1.x line is end of life — if you are still
running it, upgrade to the current 2.2.x release rather than following the
1.3.8-era instructions, which assumed `/opt/depl0y` was a git checkout. It is
not; see the README's upgrade section.

- [OWASP Command Injection](https://owasp.org/www-community/attacks/Command_Injection)
- [CWE-78: OS Command Injection](https://cwe.mitre.org/data/definitions/78.html)

## Comments on this Policy

If you have suggestions on how this process could be improved, please submit a pull request or open an issue.

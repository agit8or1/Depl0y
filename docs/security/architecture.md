# Security architecture

Depl0y runs on one server and holds the credentials of the hypervisors, backup servers, BMCs and guests it manages.
Whoever controls Depl0y controls that infrastructure, so the design aims to keep each user inside their role and to
keep data from outside (requests, guests, images, other hosts) from becoming commands, paths or markup.

## Parts and trust

| Part | Runs as | Trusted with |
|---|---|---|
| nginx | www-data | TLS, static files, proxying |
| Backend (FastAPI) | `depl0y` | database, `ENCRYPTION_KEY`, Depl0y's SSH key |
| Updater `depl0y-update` | root, started through one sudo rule | installs signed releases, backs up, rolls back |
| Proxmox VE | its own | reached with one API account per host, and over SSH as root for what the API cannot do |
| VM agent (optional) | root in the guest | reports scans, runs a fixed list of actions that an administrator queued |

Trust boundaries: browser to API; API to Proxmox, PBS, BMC and VMware; API to nodes over SSH; API to guests over SSH;
VM agent to API; and content from the internet (images, archives, release data).

Proxmox sees every Depl0y user as the same account. Depl0y's own checks are therefore the only thing that separates
operators from administrators, and they run before anything is sent.

## Shared controls

| Control | Module | What it does |
|---|---|---|
| Sign-in, roles, host access | `app/api/auth.py` | sessions, API keys, 2FA policy, `require_operator`, `require_admin`, per-host grants |
| Names and addresses | `app/core/identifiers.py` | strict types for nodes, storages, volumes, files, addresses, PCI IDs and more |
| Proxmox options | `app/core/guest_options.py` | which options a role may pass on; unknown options are refused |
| Commands | `app/services/execution.py` | the only place that starts programs; quotes every value |
| SSH and TLS trust | `app/services/ssh_trust.py`, `tls_trust.py` | pinned host keys and certificates |
| Disk images, archives | `app/services/disk_image.py` | inspects images, limits extraction |
| Downloads | `app/services/downloads.py` | allowed addresses, size, disk space, checksum, atomic result |
| Stored secrets | `app/core/secret_store.py` | encryption at rest, masking in responses |
| Errors and logs | `app/core/errors.py`, `logsafe.py` | safe messages with a reference, no log injection |
| Audit log | `app/api/audit.py` | who did what, from where, with which result |

`backend/tests/test_secure_architecture.py` fails the build when code goes around them.
See [secure development](secure-development.md) for how to use them.

## Disk conversion

Conversion works on files of a node and needs root there, so it has the most layers: typed request, role and host check,
source and destination resolved through the Proxmox API, one fixed program sent over standard input with quoted
arguments, and checks on the node itself (paths stay inside the storage, no links, read-only source, no references to
other files, never overwriting). At most two run per host; they can be cancelled and are written to the audit log.

## Known limits

- SSH access to nodes is as root. Proxmox has no narrower login for `qm`, `qemu-img` or storage paths.
- API keys have no scopes of their own: they can do what their owner can, except change the owner's credentials.
- Access is per Proxmox host, not per storage or per VM.
- Background jobs live in memory. A restart ends them; an interrupted conversion can leave a `.depl0y-convert-*.partial` file.
- First contact with a host trusts its key unless strict mode is on (see [deployment hardening](deployment-hardening.md)).

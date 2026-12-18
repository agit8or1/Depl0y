# Feature reference

The complete catalogue of what Depl0y does. The [README](../README.md) covers the
short version; this page is the detail. Which of these are verified on real
infrastructure, and which are built but not yet verified, is tracked in the
[roadmap](../ROADMAP.md).

---

## Proxmox VE management

**Virtual machines**
Start / stop / reboot / suspend / resume, configuration editing (CPU, RAM, disks,
NICs), snapshots, clone, migrate, convert to template, per-VM firewall rules,
noVNC console and a QEMU serial terminal. (The console page loads the noVNC
client from `cdn.jsdelivr.net`, so the browser needs outbound access to it.)

**LXC containers**
Lifecycle, configuration editing, snapshots, and an xterm.js terminal.

**Nodes**
RRD metric charts, VM and LXC listings, storage browser, network configuration,
task log, node terminal, and OS-level shutdown / reboot through `pvesh`.

**Cluster**
Status, node list, HA resources, quorum monitoring, and whether the HA services
run on every node. Nodes can be joined to a cluster (the fingerprint is fetched
automatically) or removed.

**HA rules and groups**
On Proxmox VE 9 the HA page manages **HA rules**: create, edit, enable/disable and
delete *node-affinity* rules (which nodes HA resources run on, with priorities,
optionally strict) and *resource-affinity* rules (keep HA resources on the same
node or on different nodes). Rules made by the Failover Wizard are marked. On
Proxmox VE 8 the same page manages **HA groups** instead. A resource's failover
node is shown from these real settings.

**Replication**
Job create / edit / delete, force-sync, and log viewer.

**Node maintenance and evacuation**
A read-only preview for every VM and container on a node. It shows where each one would go and why,
classed as movable online, downtime required, blocked or unknown. It checks local disks, bind
mounts, ISOs, PCI/USB passthrough, HA rules, quorum, destination storage, and RAM and disk capacity
summed over all proposed moves. Admins then carry out the reviewed plan. Each move is checked again,
followed to the end of its Proxmox task and confirmed on its target. Guests that need downtime move
only when picked explicitly. Powering the node off stays a separate step. See
[NODE_MAINTENANCE.md](NODE_MAINTENANCE.md).

**Failover wizard**
Makes one VM or container restart on another node automatically if its node
fails, using Proxmox's own HA manager (so failover keeps working when Depl0y is
down). There is nothing to tune; the wizard:

- lists every guest as *Protected*, *Ready*, *Needs disk move* or the reason it
  cannot fail over;
- checks cluster votes (3 nodes, or 2 and a QDevice) and quorum, the HA service
  on each node, where every disk lives, attached ISOs, unused disks and
  passthrough devices;
- chooses the mode from the storage: **shared storage** (Ceph, NFS, iSCSI; no
  data loss) or **ZFS replication** every 2 minutes (up to about 2 minutes of
  changes lost). Node-local LVM and directory storage cannot fail over; if the
  node has shared or ZFS storage the wizard offers to move the disks there
  first;
- applies a fixed setup: HA resource with one restart then one relocation,
  preferring the current node and failing over to the node with the most free
  memory, failback on, strict placement with replication, local ISOs ejected,
  and the cluster HA shutdown policy set to `migrate` if none is set. With
  replication, HA is enabled only after the first copy has finished;
- can remove the protection again, including the replication job it created.

Proxmox VE 9 gets an HA node-affinity rule; Proxmox VE 8 an equivalent HA group.

**Firewall**
Cluster-, node- and VM-level rules, security groups and IPsets.

**Backup**
Schedule CRUD, manual triggers, and Proxmox Backup Server datastore browsing.

**Storage**
Pool management, content browsing, ISO and cloud-image management.

**Ceph**
The Ceph Manager page (admin only) shows health, capacity, the OSD tree, pools,
monitors, managers, metadata servers and CephFS, and manages their lifecycle
through the Proxmox VE API:

- **Setup**: detects whether Ceph is installed and initialised on a node, then
  walks through install, `ceph/init` (public and optional cluster network,
  default size / min_size) and the first monitor. Installing the packages is
  the CLI-only `pveceph install`, which Proxmox's own UI runs in an interactive
  terminal. Depl0y shows the exact command (release and repository chosen in
  the page) and a link to the node shell instead of running it over SSH: it
  rewrites the node's APT sources and installs packages as root, prompts, runs
  for minutes with no task to track or cancel, and is needed on every node.
- **OSDs**: create on a chosen disk, with optional separate DB/WAL disk,
  encryption and device class. The disk picker lists every disk and only lets
  unused ones be chosen; the OS disk and disks holding LVM, ZFS, partitions or
  another OSD are shown with the reason. In / out / start / stop, and destroy
  (optionally wiping the disk), which is refused while the OSD is still *in* or
  *up*, lives on another node, or Ceph's `safe-to-destroy` check says data
  still depends on it.
- **Monitors / managers / metadata servers**: create and remove. Removing the
  last monitor, a monitor whose removal would leave too few monitors in quorum
  (or that Ceph itself reports as unsafe), the last manager, or the last MDS
  while a CephFS exists is refused with an explanation.
- **CephFS**: create (needs an MDS; optionally added as Proxmox storage) and
  destroy (optionally removing its pools and storage entries).
- **Pools**: create and delete.

Destroying an OSD, a pool or a CephFS needs its name typed to confirm; the API
requires the same `confirm` value. Every change is admin-only, scoped to hosts
the user may reach, written to the audit log with its parameters (refusals
included), and long operations appear in the task bar with their Proxmox UPID.

**Networking**
Bridge / bond / VLAN configuration with apply-pending support, plus SDN/VNet views.

**Offline tolerance**
Host and node endpoints (`status`, `vms`, `lxc`, `tasks`) return clean empty
payloads when a node is powered off, so a dead node does not take the dashboard
down with it.

---

## Multi-environment view

- **Multiple Proxmox endpoints** in one installation, each with its own
  credentials (API token or username/password) and TLS verification setting.
- **Aggregate summary** — VM, node and storage totals computed across every
  registered endpoint.
- **Federated dashboard** — cross-site VM and node overview in a single view.
- **Map view** — registered sites plotted on an OpenStreetMap/Leaflet map, marked
  online or offline. (Requires outbound access to the tile server from the
  browser.)

---

## Out-of-band hardware (iDRAC / iLO)

- **Redfish dashboard** — health, power state, temperature and wattage for every
  BMC-equipped server in one table, backed by a background poller.
- **Two-section power menu** on host cards, node cards and the iDRAC page. The
  top section acts through the Proxmox OS (graceful shutdown / reboot via
  `pvesh`); the bottom section acts through the BMC (Power On, Force Off,
  Graceful Off, Reset, Power Cycle, PXE). The BMC path is the only one that can
  power on a machine that is fully off. PXE sets a one-time network boot
  (`Boot.BootSourceOverrideTarget = Pxe`, `Once`) and then restarts the server,
  or powers it on if it is off. It is refused with a clear message, before
  anything is changed, when the BMC does not list `Pxe` as a boot override
  target, and the server is not reset if setting the override fails.
- **Server model detection** — Redfish `Model`, then Dell `SystemPID`, then Dell
  `SystemID`, then a PCI subsystem lookup, then the manager generation tag. This
  resolves PowerEdge model names even on 13G boxes where the standard `Model`
  field is blank. On iLO the standard `Model` is used, falling back to the iLO
  generation (for example "HPE ProLiant (Gen10/Gen10 Plus)").
- **Manual model override** — editable model chip on the host/node card,
  persisted in `system_settings`. Needed for older iDRAC 7 BMCs that expose no
  model metadata at all.
- **Configurable poll interval** — 1 / 2 / 5 / 10 minutes, stored globally; the
  backend reschedules the job and queues an immediate poll when it changes.
- **Continuous post-poll refresh** — "Refresh All" / "Poll Now" re-reads the
  cache every 1.5 s for about 20 s, so each server appears as soon as its own BMC
  answers rather than after the slowest one.
- **Hardware inventory** — CPUs, DIMMs, storage controllers and drives, firmware
  versions, BMC NICs, and the system event log.
- **Daily firmware check (Dell only)** — Dell's public catalog XML is parsed daily
  and compared against installed BIOS / iDRAC versions, with direct support
  links. HPE firmware is inventoried but not version-checked.
- **Vendors** — Dell iDRAC (7 / 8 / 9) and HPE iLO over Redfish v1, plus
  SSH-based hardware reporting for hosts whose BMC does not answer Redfish.
  A legacy TLS adapter is mounted so iDRAC 7 boxes negotiate successfully.
- **HPE iLO 4 / 5 / 6** — model from the standard `Model` field (ProLiant name),
  iLO generation and server generation from the manager, POST state and the
  iLO 5/6 per-subsystem health summary (`Oem.Hpe`, or `Oem.Hp` on iLO 4).
  The event log is the Integrated Management Log (read with `$expand`, repaired
  entries marked); "clear event log" clears the IML through its
  `LogService.ClearLog` action and leaves the iLO Event Log alone. Fans are shown
  in percent, as iLO reports them. Storage combines DMTF Storage with HPE
  SmartStorage (Smart Array) controllers; iLO 4 DIMM and firmware inventory use
  its older resources. Power actions use the reset types the iLO advertises:
  PXE sets a one-time boot override and restarts (or powers on), Graceful Off
  falls back to a momentary power-button press on iLO 4, and Graceful Restart /
  Power Cycle return a clear "not supported on this iLO" error instead of a
  failing call. Time Sync reads and sets iLO NTP servers in `Managers/1/DateTime`
  (iLO uses them only with DHCP-supplied NTP off, after an iLO reset).
  Verified against HPE-documented response shapes in tests only — no HPE
  hardware has been tested.

---

## Power and energy cost

- **Power & Energy Cost page** (`/power-cost`) — current draw, kWh and
  electricity cost per day and per 30-day month for every node, with totals.
- **Measured vs estimated** — energy is the time-weighted average of the BMC
  readings history (`bmc_readings`, up to 120 days, gaps over 15 minutes
  skipped) when a node has at least an hour of readings; otherwise it is
  estimated from the node's idle/load power profile and its CPU history (or
  current CPU). Each figure is labelled with its source.
- **Window and host filter** — 1 to 120 days of history; per-host access
  applies. PBS and standalone BMCs with power readings are listed too (without
  a host filter). A host-level BMC counts for a node only when the host has a
  single node.
- The electricity rate, currency and power profiles are edited in AI report
  settings.

---

## Dashboard

- Drag-and-drop widget grid with a masonry layout.
- Widgets for CPU, RAM, storage, network traffic, disk I/O, VM status, alerts,
  activity feed, node status grid, recent tasks and quick actions.
- Every tile links through to the management view behind it.
- Each widget refreshes on its own schedule.

---

## Deployment and import

**Cloud images**
Built-in catalogue of 19 generic cloud images — Ubuntu 22.04 / 24.04 / 26.04 LTS,
Debian 12 / 13, Rocky Linux 8 / 9 / 10, AlmaLinux 8 / 9 / 10, CentOS Stream 9 / 10,
Fedora Cloud 44 / 45, openSUSE Leap 16.0, Arch Linux, Alpine 3.25 and Flatcar
(Proxmox VE image), kept current on existing installs by a catalogue sync —
with per-OS provisioning: hostname, user, SSH key, static IP, DNS, package lists and
the QEMU guest agent. Each image's OS family picks the generator: cloud-init with
apt / dnf / zypper / pacman / apk package names and systemd or OpenRC (Alpine)
service handling, or an Ignition config for Flatcar. FreeBSD is not offered as a
cloud image (deploy it from ISO). Ubuntu 24.04 is the image verified in production;
the others are covered by config-generation tests only. See the
[cloud images guide](../CLOUD_IMAGES_GUIDE.md#how-each-os-is-provisioned) and the
[roadmap](../ROADMAP.md).

**VM import**
Upload OVA, OVF, VMDK, VHD, VHDX, QCOW2 or RAW images, or connect to an ESXi
host or vCenter and pull VMs over the network (pyVmomi). OVF descriptors are
parsed for name, CPU, RAM, disk and OS type; VMDK/VHD/VHDX disks are converted
to qcow2 with `qemu-img`.

**LLM deployment**
Runs an open-source LLM as a self-hosted VM. Start from the model catalogue —
open-weight models such as Llama 3.2 (1B/3B/8B), Qwen 2.5 (0.5B–7B, including
the Coder variants), Gemma 2 and Phi-3.5 Mini — each listed with its parameter
count, download size, context length and VRAM requirement, filterable by
category (chat, code, vision, reasoning, embedding) and by size. Depl0y then
builds the guest and installs the serving stack around the chosen model.

Engines: Ollama, llama.cpp (a pinned `llama-server` release serving the chosen
GGUF model), vLLM (OpenAI-compatible, NVIDIA only) and LocalAI (pinned image,
model installed from its gallery), plus Stable Diffusion (ComfyUI). Optional
NVIDIA (CUDA) or AMD (ROCm, from AMD's signed repositories) GPU passthrough —
the device is attached before first boot — with driver installation, and add-ons
such as Open WebUI wired to whichever engine is deployed. Downloads are pinned
and checksum-verified where upstream publishes digests. The in-guest setup
reports its stage, failures and completion back to the deployment screen. The
wizard only offers engine / model / GPU / OS / UI combinations the backend can
deploy. Simple mode asks four questions; advanced mode exposes the full matrix.
Deployed instances are tracked on their own tab.

Full walkthrough: [Deploy LLM guide](LLM_DEPLOY_GUIDE.md).

---

## Access control and auditing

- **Roles** — Admin, Operator and Viewer, enforced at the route level.
- **2FA** — TOTP with QR-code enrolment and backup codes. It can be made
  mandatory for admins or for everyone; until an account enrols, its API keys
  and console sessions are refused too.
- **Host pinning** — TLS certificates and SSH host keys of managed hosts are
  pinned; first-use entries are flagged until an admin confirms them.
- **Encryption at rest** — Proxmox passwords, API token secrets and BMC
  passwords are stored Fernet-encrypted using the key in
  `/etc/depl0y/config.env`.
- **Audit log** — every user action and system change, with filtering.
- **Single sign-on** — OpenID Connect (authorization code + PKCE) for existing
  accounts, linked by provider identity or, if allowed, by verified e-mail on
  the first sign-in. TOTP and the 2FA policy still apply. Admins see and
  remove links under Integrations → OIDC / SSO.
- **Rate limiting** and standard security headers, including a
  Content-Security-Policy without inline script or `eval`, on the API and the
  web app.
- **Per-host permissions** — operators and viewers can be scoped to specific
  Proxmox endpoints; every host, node and VM route, console and list honours
  that scope.

---

## Operations

- **VM update management** — check and install OS updates on managed Linux VMs
  over SSH, with live streaming output and a configurable automatic check
  interval.
- **Linux VM agent** — a push agent enrolled per VM with a single-use token.
  Every 12 hours it reports pending OS updates (apt, dnf, yum or zypper, with
  security-only counts where the package manager provides them, and whether a
  reboot is required), basic security checks (sshd settings, host firewall,
  failed systemd units, listening ports) and outdated pip packages.
- **Agent remediation** — off by default per agent. Once an admin enables it, an
  admin can queue one of a fixed set of actions: apply security updates, apply
  all updates, reboot if required, or restart a named systemd service. There is
  no way to run other commands. Each action is audit-logged, runs once and
  expires after 24 hours if not picked up. The agent fetches it over HTTPS on a
  5-minute check (nothing listens on the VM) and reports the exit status and the
  end of the output, shown in the UI and the audit log. The agent pages and
  routes are admin-only.
- **Alerts** — rule-based alerting with an event history. Each alert rule
  picks its channels — in-app, generic webhooks, Slack, PagerDuty — and any one
  of them alone is enough. When the condition clears, or the alert is
  dismissed or acknowledged, an `alert.resolved` goes to the same channels;
  PagerDuty gets `resolve` with the same dedup key as the `trigger`, so the
  incident closes. Only a successful reading below the threshold clears an
  alert: if the data cannot be read (endpoint unreachable, API error or
  timeout, node offline or not polled for 10 minutes, missing value) the state
  is unknown — nothing fires, nothing resolves and open alerts stay open. The
  same applies to the automatic resolves of built-in alerts (VM running again,
  PBS sync job reporting OK, clock drift read back within the threshold with
  NTP confirmed on). Built-in alerts page PagerDuty when they are critical or
  their category is ticked under Integrations → PagerDuty (node offline,
  storage critically full, backup failure, high memory, login failures);
  the severity mapping there applies. PagerDuty uses the integration key (or
  routing key) saved on that page, and **Send test alert** sends and resolves
  a test event.
- **Notifications** — in-app notification centre and webhook dispatch.
- **InfluxDB / Grafana export** — Integrations → Monitoring pushes metrics in
  InfluxDB line protocol every 10–3600 s (default 60) when enabled, to
  InfluxDB 2.x/3.x/Cloud (`/api/v2/write`, org + bucket + token) or 1.x
  (`/write`, database, optional username/password and retention policy), with
  a TLS-verification switch and a **Test connection** button that writes one
  `depl0y_connection_test` point. Measurements: `depl0y_node` (CPU, memory,
  root disk, network rates, uptime, guest counts), `depl0y_guest` (status,
  CPU, memory, network and disk counters per VM/container), `depl0y_storage`
  (usage per pool) and `depl0y_bmc` (power state, watts, max temperature,
  health from the BMC poll). Node figures come from the node poll and BMC
  figures from the BMC cache; guests and storage cost one `/cluster/resources`
  call per Proxmox endpoint per push, plus one `rrddata` call per online node
  for network rates. Failures are logged and never stop the scheduler. The
  token and password are stored Fernet-encrypted and masked in the UI.
  Settings saved before this release keep working but start disabled. A
  Grafana dashboard (Flux, InfluxDB 2.x data source) is in
  `docs/grafana/depl0y-influxdb-dashboard.json`.
- **Scheduled AI reports** — AI Reports → Schedules runs reports daily,
  weekly, monthly or on a cron expression (5 fields, UTC, crontab
  day-of-week numbering; invalid expressions are rejected with a 422).
  Daily/weekly runs keep the creation time of day and weekday; monthly runs
  keep the day of the month and fall back to the month's last day (Jan 31 →
  Feb 28 → Mar 31). Due schedules are picked up within 5 minutes; slots missed
  while the panel was down are skipped, not replayed. Every finished run sends
  an in-app notification to admins and the schedule's creator; per schedule it
  can also be emailed (SMTP settings from System Settings, recipients from the
  schedule or `smtp_to`), sent to generic webhooks as `report.completed`, and
  posted to Slack.
- **Bulk operations** — act on many guests at once.
- **Tasks** — running and historical Proxmox task views.
- **API explorer** — browse and exercise the Depl0y REST API from inside the panel.
- **Time sync audit** — compare and remediate clock drift across nodes. Proxmox nodes are read and fixed on their
  own OS, as root with Depl0y's SSH key at the address Proxmox reports for the node; BMCs through Redfish.
- **Topology view** — a graph of registered sites, nodes and guests.

---

## API

- Swagger UI: `/api/v1/docs`
- ReDoc: `/api/v1/redoc`
- In-app: sidebar → **API Explorer**

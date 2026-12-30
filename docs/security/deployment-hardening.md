# Deployment hardening

- **Network.** Put Depl0y on a management network or behind a VPN. Open only nginx (80/443). The backend listens on
  127.0.0.1:8000 and should stay there.
- **HTTPS.** Configure a certificate in nginx and redirect HTTP. Without HTTPS, passwords and tokens cross the network in
  plain text.
- **Accounts.** Turn on *Require 2FA* for everyone. Give operators only the hosts they need. Remove unused API keys and
  give the others an expiry date.
- **Host trust.** On networks you do not fully trust, set *Unknown hosts* to *Refuse until an admin approves* for TLS
  certificates and SSH host keys before adding hosts, and compare fingerprints.
- **Proxmox account.** Use an API token instead of a password. A dedicated user can have a role limited to what you use:
  `VM.*`, `Datastore.*`, `Sys.Audit`, and `Sys.Modify` only for node maintenance and downloads by URL.
- **SSH to nodes.** Needed for disk conversion and import, cloud image templates, cloud-init files, node updates, time
  repair, HA-ZFS and Ceph setup. All of these need root on the node. If you use none of them, do not install Depl0y's
  key. You can limit the key to the Depl0y server with `from="address"` in the node's `authorized_keys`.
- **sudo.** `/etc/sudoers.d/depl0y` allows the service a few exact commands: the updater, restarting itself,
  reading its own log and installing `sshpass`. Do not widen it.
- **systemd.** The unit runs as `depl0y` with a private `/tmp`. If you add your own limits, keep `/var/lib/depl0y`,
  `/var/log/depl0y`, `/var/backups/depl0y` and `/opt/depl0y/.ssh` writable.
- **Containers.** The backend image runs as UID 10001. Volumes of older setups need `chown -R 10001` once.
- **Backups.** Back up `/var/lib/depl0y/db` and `/etc/depl0y/config.env`, encrypted and in different places.
- **Switches.** `DISK_CONVERSION_ENABLED=false` in `config.env` turns disk conversion off.
- **AI VMs.** Their services have no login of their own. Keep them on a trusted network.
- **Updates.** Use the built-in updater. It verifies the signature, backs up and rolls back. If you use `install.sh`, take
  it from the latest release, not an old copy.

# Incident response

For administrators who suspect that their Depl0y server or an account was misused. An advisory about a flaw does not mean
that your installation was attacked.

1. **Contain.** Block access to Depl0y at the firewall, or `systemctl stop depl0y-backend`. Guests keep running.
2. **Keep evidence** before changing anything: copy `/var/lib/depl0y/db`, `/var/log/depl0y`, `/var/log/nginx`,
   `/var/log/depl0y-update` and the output of `journalctl -u depl0y-backend`. On Proxmox nodes keep
   `/var/log/pveproxy/access.log`, `/var/log/pve/tasks` and `journalctl -u ssh`.
3. **Look.** In *Audit log*: sign-ins from unknown addresses, new users, role changes, new API keys, trusted host keys or
   certificates, imports and conversions, changed integrations. In *Users*: unknown accounts, 2FA switched off. On the
   nodes: `/root/.ssh/authorized_keys`, cron jobs, systemd units, new users, unknown guests and hook scripts.
4. **Update** to the latest release with the built-in updater, or from a fresh `install.sh`.
5. **Replace credentials** if there are signs of misuse: Depl0y passwords and 2FA, API keys, Proxmox tokens, PBS, BMC,
   VMware and guest passwords, integration secrets and Depl0y's SSH key (remove the old public key from every node). A
   password reset by an administrator ends that user's sessions and API keys.
6. **Rebuild** a node on which someone unauthorized ran commands as root. It cannot be cleaned reliably.
7. **Report** a flaw in Depl0y privately, see [SECURITY.md](../../SECURITY.md).

Maintainers: confirm, find affected versions, prepare the fix and the advisory in private, publish both together with the
release, credit the reporter, and say in the advisory whether misuse is known. Do not claim or deny it without evidence.

# Installation

**The installation guide now lives in [QUICKSTART.md](QUICKSTART.md).** It covers
requirements, the installer, connecting a Proxmox endpoint, attaching a BMC,
permissions and troubleshooting.

Short version — on an Ubuntu or Debian VM of its own:

```bash
curl -fsSL https://raw.githubusercontent.com/agit8or1/Depl0y/main/install.sh -o install.sh
less install.sh          # read it before running it
sudo bash install.sh
```

Then open `http://<server-ip>/` and sign in as `admin` with the
random password that the installer showed at the end. Change it after the first sign-in.

**Python 3.11 or newer is required** (since 2.2.124: Pillow 13, the first release
without critical advisories, dropped 3.10). Ubuntu 24.04 and Debian 12/13 ship it.
On Ubuntu 22.04 the installer installs the distribution's `python3.11` and builds
the backend virtualenv with it. An existing install on Python 3.10 cannot update
in-app: the update stops at the dependency step and restores the running version.
Re-run `install.sh` from the new release (it keeps your data and configuration),
then update normally.

Backend dependencies are installed from `backend/requirements.txt`, a lockfile
with a sha256 hash for every package (`pip install --require-hashes`). The installer,
the in-app updater, `deploy.sh` and the Dockerfiles all use it.

---

If a verified source package lacks prebuilt frontend assets, both fresh installs
and upgrades use npm ci with development dependencies and lifecycle scripts
disabled. A missing or inconsistent lockfile stops the build.

## About the Docker Compose path

This file previously documented a Docker Compose deployment backed by MariaDB,
driven by `scripts/setup.sh` and `docker-compose.yml`. Both files are still in
the tree, but that path is **not the supported one and is not routinely tested**.
The experimental setup script requires Docker and either the Compose plugin or
standalone docker-compose to be provisioned and verified by the administrator
before setup. It does not download or install these tools.

It also diverges from what `install.sh` produces:

| | `install.sh` (supported) | `docker-compose.yml` |
|---|---|---|
| Database | SQLite at `/var/lib/depl0y/db/depl0y.db` | MariaDB in a container |
| Process manager | `depl0y-backend` systemd unit | Compose |
| Web server | nginx on the host | container |

Because the two produce different layouts, the upgrade, backup and
troubleshooting instructions in [QUICKSTART.md](QUICKSTART.md) and
[ARCHITECTURE.md](ARCHITECTURE.md) apply to the `install.sh` layout only.

If you want the container path maintained, please open an issue — it would be
good to know someone is using it.

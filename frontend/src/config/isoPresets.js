// Installer ISO presets offered by Images.vue and ISOImages.vue (one list, so the two
// views cannot drift). Only releases supported upstream; every URL was checked to
// return HTTP 200 on 2026-12-12. Compressed images (.iso.bz2) are decompressed by the
// backend download (app/api/isos.py); `filename` is the name after decompression.
// Removed in the 2026-12 refresh: Ubuntu 20.04, Fedora 41, openSUSE Leap 15.6,
// FreeBSD 14.2, Proxmox VE 8.3, OPNsense 24.7, TrueNAS CORE, pfSense CE 2.7.2 and
// Untangle (no public download of a current pfSense CE or NG Firewall ISO).
const iso = (name, filename, os_type, version, download_url, icon) =>
  ({ name, filename, os_type, version, architecture: 'amd64', download_url, icon })

export const ISO_PRESETS = Object.freeze([
  iso('Ubuntu 26.04 LTS Server', 'ubuntu-26.04.1-live-server-amd64.iso', 'ubuntu', '26.04.1', 'https://releases.ubuntu.com/26.04/ubuntu-26.04.1-live-server-amd64.iso', '🟠'),
  iso('Ubuntu 24.04 LTS Server', 'ubuntu-24.04.5-live-server-amd64.iso', 'ubuntu', '24.04.5', 'https://releases.ubuntu.com/24.04/ubuntu-24.04.5-live-server-amd64.iso', '🟠'),
  iso('Ubuntu 22.04 LTS Server', 'ubuntu-22.04.5-live-server-amd64.iso', 'ubuntu', '22.04.5', 'https://releases.ubuntu.com/22.04/ubuntu-22.04.5-live-server-amd64.iso', '🟠'),
  iso('Debian 13 (Trixie)', 'debian-13.8.0-amd64-netinst.iso', 'debian', '13.8', 'https://cdimage.debian.org/debian-cd/current/amd64/iso-cd/debian-13.8.0-amd64-netinst.iso', '🔴'),
  iso('Rocky Linux 10', 'Rocky-10-latest-x86_64-minimal.iso', 'rocky', '10', 'https://download.rockylinux.org/pub/rocky/10/isos/x86_64/Rocky-10-latest-x86_64-minimal.iso', '🟢'),
  iso('Rocky Linux 9', 'Rocky-9-latest-x86_64-minimal.iso', 'rocky', '9', 'https://download.rockylinux.org/pub/rocky/9/isos/x86_64/Rocky-9-latest-x86_64-minimal.iso', '🟢'),
  iso('Rocky Linux 8', 'Rocky-8-latest-x86_64-minimal.iso', 'rocky', '8', 'https://download.rockylinux.org/pub/rocky/8/isos/x86_64/Rocky-8-latest-x86_64-minimal.iso', '🟢'),
  iso('AlmaLinux 10', 'AlmaLinux-10-latest-x86_64-minimal.iso', 'alma', '10', 'https://repo.almalinux.org/almalinux/10/isos/x86_64/AlmaLinux-10-latest-x86_64-minimal.iso', '🔵'),
  iso('AlmaLinux 9', 'AlmaLinux-9-latest-x86_64-minimal.iso', 'alma', '9', 'https://repo.almalinux.org/almalinux/9/isos/x86_64/AlmaLinux-9-latest-x86_64-minimal.iso', '🔵'),
  iso('AlmaLinux 8', 'AlmaLinux-8-latest-x86_64-minimal.iso', 'alma', '8', 'https://repo.almalinux.org/almalinux/8/isos/x86_64/AlmaLinux-8-latest-x86_64-minimal.iso', '🔵'),
  iso('Fedora Server 45', 'Fedora-Server-netinst-x86_64-45-1.4.iso', 'fedora', '45', 'https://download.fedoraproject.org/pub/fedora/linux/releases/45/Server/x86_64/iso/Fedora-Server-netinst-x86_64-45-1.4.iso', '🔷'),
  iso('CentOS Stream 10', 'CentOS-Stream-10-latest-x86_64-boot.iso', 'centos', '10', 'https://mirror.stream.centos.org/10-stream/BaseOS/x86_64/iso/CentOS-Stream-10-latest-x86_64-boot.iso', '🟣'),
  iso('CentOS Stream 9', 'CentOS-Stream-9-latest-x86_64-boot.iso', 'centos', '9', 'https://mirror.stream.centos.org/9-stream/BaseOS/x86_64/iso/CentOS-Stream-9-latest-x86_64-boot.iso', '🟣'),
  iso('openSUSE Leap 16.0', 'Leap-16.0-offline-installer-x86_64.install.iso', 'other', '16.0', 'https://download.opensuse.org/distribution/leap/16.0/offline/Leap-16.0-offline-installer-x86_64.install.iso', '🟢'),
  iso('Proxmox VE 9.3', 'proxmox-ve_9.3-1.iso', 'proxmox', '9.3', 'https://enterprise.proxmox.com/iso/proxmox-ve_9.3-1.iso', '📦'),
  iso('FreeBSD 15.1', 'FreeBSD-15.1-RELEASE-amd64-disc1.iso', 'freebsd', '15.1', 'https://download.freebsd.org/releases/ISO-IMAGES/15.1/FreeBSD-15.1-RELEASE-amd64-disc1.iso', '👹'),
  iso('FreeBSD 14.5', 'FreeBSD-14.5-RELEASE-amd64-disc1.iso', 'freebsd', '14.5', 'https://download.freebsd.org/releases/ISO-IMAGES/14.5/FreeBSD-14.5-RELEASE-amd64-disc1.iso', '👹'),
  iso('OPNsense 26.7', 'OPNsense-26.7-dvd-amd64.iso', 'opnsense', '26.7', 'https://pkg.opnsense.org/releases/26.7/OPNsense-26.7-dvd-amd64.iso.bz2', '🛡️'),
  iso('TrueNAS Community 25.10', 'TrueNAS-SCALE-25.10.8.iso', 'truenas', '25.10.8', 'https://download.truenas.com/TrueNAS-SCALE-Goldeye/25.10.8/TrueNAS-SCALE-25.10.8.iso', '💾'),
  iso('Alpine Linux 3.25 (virt)', 'alpine-virt-3.25.0-x86_64.iso', 'other', '3.25.0', 'https://dl-cdn.alpinelinux.org/alpine/v3.25/releases/x86_64/alpine-virt-3.25.0-x86_64.iso', '⛰️'),
  // "Development Edition" is the name of Zentyal's free edition, not a pre-release.
  iso('Zentyal Server 8.1', 'zentyal-8.1-development-amd64.iso', 'other', '8.1', 'https://download.zentyal.com/zentyal-8.1-development-amd64.iso', '🏢')
])

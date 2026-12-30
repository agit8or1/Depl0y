# Security testing

All checks, how to run them and their exceptions: [TESTING.md](../TESTING.md). This page covers what is special about
security tests.

- **Never against real systems.** Tests use fake Proxmox APIs, fake SSH, local test servers and temporary directories.
  They do not need or contact a cluster. Do not point them at one.
- **Hostile values are harmless.** Injection tests use values such as `x;touch marker` and check that the command stays one
  word, or run it in a temporary directory where the marker must not appear.
- **Real tools where it matters.** With `DEPL0Y_TEST_QEMU_IMG=/path/to/qemu-img` the image tests convert real files.
  Without it they are reported as skipped.
- **Generated shell** is run through `bash` or parsed with `shlex` in the tests, not only compared as text.

| Area | Tests |
|---|---|
| Architecture rules | `test_secure_architecture.py` |
| Command runner, quoting, SSH trust | `test_execution.py`, `test_openssh_host_keys.py`, `test_ssh_trust.py` |
| Conversion and import | `test_disk_convert.py`, `test_vm_import.py` |
| Downloads and images | `test_downloads.py`, `test_iso_vm.py` |
| Roles, hosts, options | see [authorization](authorization.md) |
| Sessions, 2FA, keys, stored secrets | `test_account_security.py` |
| Installer and updater | `scripts/tests` |
| Escaping in the browser | `frontend/tests`, `frontend/src/**/*.spec.js` |

When a report comes in: reproduce it with a fake, write the failing test, fix the shared control rather than the one
route, search for the same pattern elsewhere, and add an architecture rule if one can catch it.

What these tests do not cover: penetration testing, a real Proxmox cluster, and browsers other than the ones Vitest
simulates.

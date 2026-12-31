# Credential management

| Secret | Stored as |
|---|---|
| Depl0y passwords | bcrypt hash |
| Refresh tokens, VM agent tokens, enrollment tokens | SHA-256 hash of a random value |
| API keys | bcrypt hash and a short prefix |
| 2FA secrets | encrypted; backup codes as hashes |
| Proxmox, PBS, BMC, VMware and guest passwords and tokens | encrypted |
| Mail, Slack, PagerDuty, webhook, OIDC, InfluxDB and AI provider secrets | encrypted |
| `ENCRYPTION_KEY`, `SECRET_KEY` | `/etc/depl0y/config.env`, readable by root and `depl0y` |
| Depl0y's SSH key | `/opt/depl0y/.ssh`, mode 0700 |

Encryption is Fernet from the `cryptography` package. Settings and 2FA secrets of older versions are encrypted when the
updated backend first starts; nothing has to be done by hand.

## Rules

- Responses show a mask or "set", never the value. Sending the mask back leaves the secret unchanged.
- No secret in a URL, command line, log, exception text or browser storage.
- A stored guest password is sent only to the VM's own address. If the address changes, the login must be entered again.
- A BMC that moved to another address is followed only if it shows the certificate that was approved before.

## Changing secrets

Depl0y never changes production credentials by itself. To replace one, create the new credential on the target, enter it
in Depl0y, test the connection, then remove the old one. `ENCRYPTION_KEY` cannot be replaced in place: with another key,
stored secrets read as empty and must be entered again. Back it up separately from the database.

# Authorization

## Roles

| Area | Viewer | Operator | Admin |
|---|---|---|---|
| See hosts, guests, storage, tasks of granted hosts | yes | yes | yes, all hosts |
| Start, stop, create, change, delete guests; snapshots; backups; consoles | no | granted hosts | yes |
| Guest options that reach the node (`args`, hook scripts, bind mounts, PCI/USB/serial devices, privileged container features) | no | no | yes |
| Import and convert disks, download listed images | no | granted hosts | yes |
| Edit the cloud image list, delete images | no | no | yes |
| Nodes: updates, power, node shell, evacuation, network, Ceph, HA-ZFS | no | no | yes |
| Users, API keys of others, settings, integrations, SSH and TLS trust, logs, Depl0y updates | no | no | yes |
| Own profile, password, 2FA, API keys, sessions | signed in | signed in | signed in |

API keys act as their owner under the same rules, including the 2FA policy. They cannot create or revoke keys, change the
password, set up 2FA, end sessions or open consoles.

Background jobs check rights when they are created and record their owner. Only the owner and administrators can see or
cancel import and conversion jobs. Jobs on an AI VM are visible to users with access to that VM's host.

## Sessions

An access token belongs to a session. Signing out, revoking the session, or an administrator's password reset ends it at
once. Changing your own password ends your other sessions. A reset by an administrator also revokes the user's API keys.

## Test matrix

| Question | Test |
|---|---|
| Does every route require a user, or is it listed as public? | `test_secure_architecture.py` |
| Does each sensitive route require the right role? | `test_role_requirements.py` |
| Can a user reach a host that was not granted, on any route? | `test_host_scoping.py` |
| Are dangerous guest options refused for operators and allowed for admins? | `test_guest_options.py` |
| Who can convert, follow and cancel a conversion? | `test_disk_convert.py` |
| Who can see import jobs? | `test_vm_import.py` |
| What can an API key not do? What ends a session? | `test_account_security.py` |
| Console tickets: one use, one user, one target | `test_console_auth.py` |
| Agents: enrollment, own actions only | `test_vm_agent_enrollment.py`, `test_vm_agent_remediation.py` |

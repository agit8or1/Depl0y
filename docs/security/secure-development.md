# Secure development

Short rules for people and AI assistants. CI checks most of them
(`backend/tests/test_secure_architecture.py`, `test_role_requirements.py`, `test_host_scoping.py`).

1. **Routes** need `get_current_user`, `require_operator` or `require_admin`. If a host is named anywhere but in the
   `host_id`, `vm_id` or `node_id` parameters, call `ensure_host_access` or `scope_to_hosts`. A route that is open on
   purpose goes into `PUBLIC_ROUTES` in the architecture test.
2. **Input** uses the types of `app.core.identifiers`. Free-form Proxmox options go through
   `guest_options.check_options`. A valid name can still be the wrong one: look it up in Proxmox before acting on it.
3. **Commands** follow [command execution](command-execution.md).
4. **Blocking work** (Proxmox, SSH, files, programs) belongs in a plain `def` route or in `asyncio.to_thread`, with a
   timeout. In an `async def` it stops every other request.
5. **Files** from users or the internet: `disk_image` and `downloads`. Work in a private directory, write to a temporary
   name, replace at the end, clean up on failure. Never follow links or overwrite silently.
6. **Outgoing requests** need a timeout. If a user chose the address, use `downloads.check_url` or an administrator-only
   setting. Do not block private networks: Depl0y manages them.
7. **Database** access uses the ORM or bound parameters. Never format values into SQL.
8. **Secrets**: see [credential management](credential-management.md).
9. **Errors**: raise `PublicError` with a text for the user, or `api_error` for the unexpected. No `str(e)`, command
   output or path in a response. Use `log_safe` for outside text in logs.
10. **Frontend**: Vue escapes text by itself. `v-html` only for constants or sanitized text, and only in the views listed
    in the architecture test. No tokens in web storage or URLs.
11. **Destroying things**: check that Depl0y created the object. A free-looking VMID may belong to someone else.
12. **Tests**: a security fix has a test that fails on the old code. A new control has tests for refusal and for normal use.

## Exceptions

If a rule cannot be followed, add an entry to the table in [TESTING.md](../TESTING.md#exceptions) with the reason, the
exact place, what protects it instead, who maintains it and a review date, and adjust the test. Never exempt a whole
folder.

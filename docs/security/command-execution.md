# Command execution

Programs start only in `app/services/execution.py`.

| Need | Use |
|---|---|
| A program on the Depl0y server | `run_local([program, arg, ...], timeout=...)` |
| A command on a Proxmox node, as root with Depl0y's key | `run_ssh(ssh_address(host), command, timeout=...)` |
| The same on another node of the cluster | `run_on_cluster_node(ssh_address(host), node, command, timeout=...)` |
| A command on an open paramiko connection (guests, PBS) | `exec_on(client, command, timeout=...)` |
| An interactive console | `app/api/console.py`: a WebSocket to Proxmox, no local shell |

Text for a remote shell is made with `shell()` or `join()`:

```python
run_ssh(address, shell("qm set {vmid} --ide2 {drive}", vmid=vmid, drive=f"{storage}:cloudinit"), timeout=60)
```

- The template is a constant. Values are quoted for you and must not stand inside quotes in the template.
- For a second hop or `bash -c`, pass the inner command as a value; it is quoted again as a whole.
- `run_ssh` and `exec_on` refuse plain strings.
- Quoting prevents injection but does not make a value sensible. Validate first. Put `--` before a value that could start
  with a dash.
- Passwords go through `stdin` or the environment (`password=` in `run_ssh`), never into arguments.
- Every call has a timeout. Output is cut at 2 MB per stream.
- SSH always checks the host key against Depl0y's store, and a changed key stops the command.
- `CommandFailed` contains command output. Log it; do not return it.

The Proxmox API is better than a command whenever it can do the job.

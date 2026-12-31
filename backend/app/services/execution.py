"""The one place where Depl0y starts programs and sends commands to other machines.

Remote commands are always read by a shell, so they are never plain strings here:

    command = shell("qm unlock {vmid}", vmid=vmid)
    run_ssh(ssh_address(host), command, timeout=10)

`shell()` takes a constant template and quotes every value, so a value can never become
syntax. A command that runs inside another one (over a second SSH hop, or under `bash -c`)
is passed as a value and quoted again as a whole. `run_ssh()` and `exec_on()` accept only
what `shell()` returns. tests/test_secure_architecture.py checks that templates are
constants and that no other module starts programs, apart from listed exceptions.

Quoting stops injection; it does not make a value sensible. Validate first with
app.core.identifiers and check it against Proxmox where it names something there.

Local programs get an argument list, a minimal environment, a timeout and no stdin.
"""
import os
import re
import shlex
import subprocess  # nosec B404 - the reviewed entry point for running programs
from dataclasses import dataclass
from typing import Dict, Optional, Sequence, Union

from app.core.identifiers import check_address, check_node_name

MAX_OUTPUT = 2_000_000          # characters kept of each stream
SSH_CONNECT_TIMEOUT = 10
_KEEP_ENV = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TZ", "SSH_AUTH_SOCK")
_FIELD = re.compile(r"(?<!\$)\{([a-z_][a-z0-9_]*)\}")      # not ${shell_variable}


class ShellCommand(str):
    """Text that is safe to hand to a POSIX shell. Only shell() and join() create it."""
    __slots__ = ()


@dataclass(frozen=True)
class Result:
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


class CommandFailed(RuntimeError):
    """A command exited with an error. The text is for the log, not for responses."""

    def __init__(self, what: str, result: Result):
        self.result = result
        super().__init__(f"{what} failed (exit {result.returncode}): {(result.stderr or result.stdout).strip()[-500:]}")


def shell(template: str, **values) -> ShellCommand:
    """Fill the `{name}` fields of a constant template, each value quoted as one word.

    Only `{lowercase_name}` is a field, so awk and shell braces need no escaping. Fields must
    stand on their own, not inside quotes: the quotes of the template would undo ours.
    """
    used = set()
    quoted = _quoted_positions(template)

    def fill(match):
        name = match.group(1)
        if name not in values:
            raise KeyError(f"no value for {{{name}}}")
        if match.start() in quoted:
            raise ValueError(f"{{{name}}} is inside quotes in the template")
        used.add(name)
        value = str(values[name])
        if "\0" in value:
            raise ValueError(f"{{{name}}} contains a null character")
        return shlex.quote(value)
    text = _FIELD.sub(fill, template)
    if used != set(values):
        raise KeyError(f"unused values: {sorted(set(values) - used)}")
    return ShellCommand(text)


def _quoted_positions(template: str) -> set:
    """Indexes of the characters inside '...' or "..." in a shell template."""
    inside, quote, escaped = set(), None, False
    for i, char in enumerate(template):
        if escaped:
            escaped = False
        elif char == "\\" and quote != "'":
            escaped = True
        elif quote:
            if char == quote:
                quote = None
        elif char in "'\"":
            quote = char
        if quote:
            inside.add(i)
    return inside


def join(argv: Sequence[str]) -> ShellCommand:
    """One program and its arguments, each quoted."""
    if any("\0" in str(a) for a in argv):
        raise ValueError("argument contains a null character")
    return ShellCommand(shlex.join(str(a) for a in argv))


def on_node(node_name: str, node_ip: str, command: ShellCommand) -> ShellCommand:
    """Run `command` on another cluster node, from the node that serves the API. The cluster's
    own record of the target's host key is checked."""
    from app.services.ssh_trust import pve_hop_options
    _require_shell_command(command)
    options = pve_hop_options(check_node_name(node_name))     # already quoted for a shell
    return ShellCommand(f"ssh {options} {shell('{target} {command}', target='root@' + check_address(node_ip), command=command)}")


def _require_shell_command(command) -> None:
    if not isinstance(command, ShellCommand):
        raise TypeError("remote commands must be built with execution.shell() or execution.join()")


def _environment(extra: Optional[Dict[str, str]]) -> Dict[str, str]:
    env = {k: os.environ[k] for k in _KEEP_ENV if k in os.environ}
    env.setdefault("PATH", "/usr/sbin:/usr/bin:/sbin:/bin")
    return {**env, **(extra or {})}


def _text(value: Union[str, bytes, None]) -> str:
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    value = value or ""
    return value if len(value) <= MAX_OUTPUT else value[:MAX_OUTPUT] + "\n[truncated]"


def run_local(argv: Sequence[str], *, timeout: float, stdin: Union[str, bytes, None] = None, stdin_file=None,
              env: Optional[Dict[str, str]] = None, cwd: Optional[str] = None, check: bool = False) -> Result:
    """Run a program from an argument list, never through a shell.

    Secrets belong in `env` or `stdin`, not in `argv`: every user on the machine can read
    command lines. Raises subprocess.TimeoutExpired (the program is killed first).
    """
    argv = [str(a) for a in argv]
    source = {"input": stdin if isinstance(stdin, bytes) else stdin.encode()} if stdin is not None else {
        "stdin": stdin_file or subprocess.DEVNULL}
    # Reviewed (B603): argument list without a shell; callers are covered by the architecture test
    p = subprocess.run(argv, capture_output=True, timeout=timeout, env=_environment(env),  # noqa: S603  # nosec B603
                       cwd=cwd, check=False, **source)
    result = Result(p.returncode, _text(p.stdout), _text(p.stderr))
    if check and not result.ok:
        raise CommandFailed(os.path.basename(argv[0]), result)
    return result


def ssh_argv(address: str, *, connect_timeout: int = SSH_CONNECT_TIMEOUT, batch: bool = True,
             options: Sequence[str] = ()) -> list:
    """`ssh ... root@address` with the host key verified and no prompts."""
    from app.services.ssh_trust import openssh_options
    address = check_address(address)
    return ["ssh", *openssh_options(address), "-o", f"BatchMode={'yes' if batch else 'no'}",
            "-o", f"ConnectTimeout={connect_timeout}", *options, f"root@{address}"]


def run_ssh(address: str, command: ShellCommand, *, timeout: float, stdin: Union[str, bytes, None] = None,
            stdin_file=None, password: Optional[str] = None, check: bool = False) -> Result:
    """Run `command` as root on `address` with Depl0y's key, or with `password` (for the first
    key installation), which reaches sshpass through its environment."""
    _require_shell_command(command)
    argv = [*ssh_argv(address, batch=password is None), command]
    env = None
    if password is not None:
        argv, env = ["sshpass", "-e", *argv], {"SSHPASS": password}
    return run_local(argv, timeout=timeout, stdin=stdin, stdin_file=stdin_file, env=env, check=check)


def exec_on(client, command: ShellCommand, *, timeout: float, stdin: Optional[str] = None) -> Result:
    """Run `command` on an open paramiko connection and wait for it."""
    _require_shell_command(command)
    # Reviewed (B601): only shell() and join() create a ShellCommand
    channel_in, out, err = client.exec_command(command, timeout=timeout)  # nosec B601
    if stdin is not None:
        channel_in.write(stdin.encode())
        channel_in.flush()
        channel_in.channel.shutdown_write()
    stdout, stderr = _text(out.read()), _text(err.read())
    return Result(out.channel.recv_exit_status(), stdout, stderr)


_NODE_LOOKUP = """if [ ! -f /etc/pve/corosync.conf ]; then echo standalone; exit; fi
awk -v node={node} '$1 == "name:" {hit = ($2 == node)} hit && $1 == "ring0_addr:" {print $2; exit}' /etc/pve/corosync.conf"""


def cluster_node_ip(api_node_address: str, node_name: str) -> Optional[str]:
    """A cluster node's address from corosync.conf; None if the server is not in a cluster.
    Raises CommandFailed or LookupError if it cannot be determined."""
    result = run_ssh(api_node_address, shell(_NODE_LOOKUP, node=check_node_name(node_name)), timeout=15, check=True)
    answer = result.stdout.strip()
    if answer == "standalone":
        return None
    try:
        return check_address(answer)
    except ValueError:
        raise LookupError(f"no usable address for node {node_name} in corosync.conf") from None


def run_on_cluster_node(api_node_address: str, node_name: str, command: ShellCommand, **kwargs) -> Result:
    """run_ssh() on a named cluster node, reached through the node that serves the API."""
    ip = cluster_node_ip(api_node_address, node_name)
    return run_ssh(api_node_address, on_node(node_name, ip, command) if ip else command, **kwargs)

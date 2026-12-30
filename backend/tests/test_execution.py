"""app.services.execution and app.core.identifiers: the shared controls every command goes through."""
import json
import os
import shlex
import subprocess
import sys

import pytest

from app.core import identifiers as ids
from app.services import execution as ex

AWKWARD = ["plain", "", "two words", "x;touch pwned", "$(touch pwned)", "`touch pwned`", "a'b", 'a"b', "a\nb", "-rf",
           "a\\b", "*", "~", "$HOME", "#x", "é", "a|b&c>d<e", "{vmid}", "%s"]
SHOW = [sys.executable, "-c", "import json,sys; print(json.dumps(sys.argv[1:]))"]


def sh(command, cwd):
    return subprocess.run(["/bin/sh", "-c", command], capture_output=True, text=True, check=True, cwd=cwd).stdout


@pytest.mark.parametrize("value", AWKWARD)
def test_values_stay_single_words_through_nested_shells(tmp_path, value):
    show = ex.join([*SHOW, value, "end"])
    assert json.loads(sh(show, tmp_path)) == [value, "end"]
    twice = ex.shell("sh -c {inner}", inner=ex.shell("sh -c {inner}", inner=show))
    assert json.loads(sh(twice, tmp_path)) == [value, "end"]
    templated = ex.shell("echo {value} | cat", value=value)
    assert shlex.split(templated)[1] == value
    assert os.listdir(tmp_path) == []


def test_template_rules():
    assert ex.shell("awk '{print $2}' {f}", f="a b") == "awk '{print $2}' 'a b'"
    assert ex.shell("a={x}; echo \"${a}\"", x="1 2") == "a='1 2'; echo \"${a}\""
    for template, values in (("echo {x}", {}), ("echo", {"x": 1}), ("echo '{x}'", {"x": 1}), ('echo "{x}"', {"x": 1}),
                             ("echo {x}", {"x": "a\0b"})):
        with pytest.raises((KeyError, ValueError)):
            ex.shell(template, **values)
    with pytest.raises(ValueError):
        ex.join(["a", "b\0"])


@pytest.fixture
def trusted(monkeypatch):
    from app.services import ssh_trust
    monkeypatch.setattr(ssh_trust, "ensure_host_key", lambda *a, **kw: None)
    monkeypatch.setattr(ssh_trust, "write_known_hosts", lambda: "/known_hosts")


@pytest.fixture
def ran(monkeypatch, trusted):
    calls = []

    def run(argv, **kw):
        calls.append((argv, kw))
        return subprocess.CompletedProcess(argv, calls.rc, b"out", b"secret detail")
    calls = type("Calls", (list,), {"rc": 0})()
    monkeypatch.setattr(ex.subprocess, "run", run)
    return calls


@pytest.mark.parametrize("command", ["qm list", f"qm unlock {100}", b"x", None])
def test_plain_strings_are_not_commands(ran, command):
    for call in (lambda: ex.run_ssh("192.0.2.1", command, timeout=1), lambda: ex.exec_on(None, command, timeout=1),
                 lambda: ex.on_node("pve1", "192.0.2.1", command)):
        with pytest.raises(TypeError):
            call()
    assert ran == []


def test_changing_a_command_makes_it_a_plain_string():
    command = ex.shell("qm list")
    for changed in (command + "; x", f"{command} x", command.replace("qm", "x"), "%s" % command):
        assert not isinstance(changed, ex.ShellCommand)


def test_run_ssh(ran):
    result = ex.run_ssh("192.0.2.1", ex.shell("qm unlock {v}", v=100), timeout=7)
    (argv, kw), = ran
    assert argv[0] == "ssh" and argv[-2:] == ["root@192.0.2.1", "qm unlock 100"]
    assert "StrictHostKeyChecking=yes" in argv and "BatchMode=yes" in argv
    assert kw["timeout"] == 7 and kw["stdin"] is subprocess.DEVNULL and "shell" not in kw
    assert result.ok and result.stdout == "out"


def test_password_is_not_on_the_command_line(ran, monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "app-secret")
    ex.run_ssh("192.0.2.1", ex.shell("true"), timeout=1, password="pw-1")
    (argv, kw), = ran
    assert argv[:2] == ["sshpass", "-e"] and "pw-1" not in " ".join(argv)
    assert kw["env"]["SSHPASS"] == "pw-1" and "SECRET_KEY" not in kw["env"]


@pytest.mark.parametrize("address", ["-oProxyCommand=x", "a b", "a;b", "", "a\n", "../x", "root@x"])
def test_bad_addresses_never_run(ran, address):
    with pytest.raises(ValueError):
        ex.run_ssh(address, ex.shell("true"), timeout=1)
    assert ran == []


def test_failure_and_limits(ran, monkeypatch):
    ran.rc = 3
    assert not ex.run_local(["x"], timeout=1).ok
    with pytest.raises(ex.CommandFailed) as caught:
        ex.run_local(["/usr/bin/x"], timeout=1, check=True)
    assert caught.value.result.returncode == 3
    monkeypatch.setattr(ex, "MAX_OUTPUT", 2)
    assert ex.run_local(["x"], timeout=1).stdout == "ou\n[truncated]"


def test_real_program_environment_stdin_and_timeout(monkeypatch):
    monkeypatch.setenv("ENCRYPTION_KEY", "k")
    env = ex.run_local(["/usr/bin/env"], timeout=10, env={"ONLY_THIS": "1"}).stdout
    assert "ONLY_THIS=1" in env and "ENCRYPTION_KEY" not in env
    assert ex.run_local(["cat"], timeout=10, stdin="hi").stdout == "hi"
    assert ex.run_local(["cat"], timeout=10).stdout == ""
    with pytest.raises(subprocess.TimeoutExpired):
        ex.run_local(["sleep", "10"], timeout=0.2)


def test_second_hop_is_quoted_and_verified():
    inner = ex.shell("qm importdisk {v} {p}", v=100, p="/a b/$(x)")
    argv = shlex.split(ex.on_node("pve2", "192.0.2.2", inner))
    assert argv[0] == "ssh" and argv[-2:] == ["root@192.0.2.2", inner]
    assert "StrictHostKeyChecking=yes" in argv and "HostKeyAlias=pve2" in argv
    for node, ip in (("pve2;x", "192.0.2.2"), ("pve2", "192.0.2.2 x"), ("pve2\n", "192.0.2.2")):
        with pytest.raises(ValueError):
            ex.on_node(node, ip, inner)


COROSYNC = """nodelist {
  node {
    name: pve10
    nodeid: 1
    quorum_votes: 1
    ring0_addr: 192.0.2.10
  }
  node {
    name: pve1
    nodeid: 2
    quorum_votes: 1
    ring0_addr: 192.0.2.1
  }
}
"""


@pytest.mark.parametrize("node,conf,expected", [("pve1", COROSYNC, "192.0.2.1"), ("pve10", COROSYNC, "192.0.2.10"),
                                                ("pve2", COROSYNC, LookupError), ("pve1", None, None)])
def test_cluster_node_ip_reads_corosync_conf(monkeypatch, tmp_path, node, conf, expected):
    path = tmp_path / "corosync.conf"
    if conf:
        path.write_text(conf)

    def run_ssh(address, command, **kw):
        out = sh(command.replace("/etc/pve/corosync.conf", str(path)), tmp_path)
        return ex.Result(0, out, "")
    monkeypatch.setattr(ex, "run_ssh", run_ssh)
    if expected is LookupError:
        with pytest.raises(LookupError):
            ex.cluster_node_ip("192.0.2.1", node)
    else:
        assert ex.cluster_node_ip("192.0.2.1", node) == expected


@pytest.mark.parametrize("ip,hops", [(None, 0), ("192.0.2.2", 1)])
def test_run_on_cluster_node(ran, monkeypatch, ip, hops):
    monkeypatch.setattr(ex, "cluster_node_ip", lambda *a: ip)
    ex.run_on_cluster_node("192.0.2.1", "pve2", ex.shell("qm unlock {v}", v=100), timeout=5)
    (argv, _), = ran
    assert argv[-2] == "root@192.0.2.1"
    assert argv[-1] == "qm unlock 100" if not hops else shlex.split(argv[-1])[-1] == "qm unlock 100"


GOOD = {"storage_id": ["local", "local-lvm", "nfs_1.a"], "node_name": ["pve", "pve-01", "1"],
        "file_name": ["a.iso", "Win_10-x64.qcow2"], "volume_name": ["", "local:import/a.vmdk", "local-lvm:vm-1-disk-0"],
        "address": ["192.0.2.1", "pve.example.net", "fd00::1"]}


@pytest.mark.parametrize("kind", sorted(GOOD))
def test_identifiers(kind):
    check = getattr(ids, "check_" + kind)
    for value in GOOD[kind]:
        assert check(value) == value
        if value:
            for bad in (value + "\n", value + " ", "-" + value, value + ";x", value + "$(x)", value + ",x=y", "../" + value,
                        value + "\0"):
                with pytest.raises(ValueError):
                    check(bad)


@pytest.mark.parametrize("value", [99, 0, -1, 10**9, True, "100", 100.0, None])
def test_vmid(value):
    assert ids.check_vmid(100) == 100
    with pytest.raises(ValueError):
        ids.check_vmid(value)

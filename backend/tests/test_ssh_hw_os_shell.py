"""ssh_hw.get_hardware_info: only a Linux shell counts as hardware data.

A BMC's own SSH (iDRAC/iLO CLI) accepts the login but answers every Linux command
with an error or nothing. The BMC poller treated that as success and recorded the
server as powered on and healthy whenever Redfish failed, which could make a dead
server look fine. get_hardware_info now raises NotAnOSShell instead.
"""
import io
from unittest.mock import patch

import pytest

from app.services import ssh_hw


class FakeClient:
    def __init__(self, answer):
        self.answer = answer
        self.closed = False
        self.commands = []

    def exec_command(self, cmd, timeout=None):
        self.commands.append(cmd)
        out = io.BytesIO(self.answer(cmd).encode())
        return None, out, io.BytesIO()

    def close(self):
        self.closed = True


def idrac_cli(cmd):
    return "ERROR: Invalid subcommand specified.\n"


def linux(cmd):
    if cmd.startswith("uname -r"):
        return "6.8.12-4-pve\n"
    if cmd.startswith("cat /etc/os-release"):
        return "Debian GNU/Linux 12 (bookworm)\n"
    return ""


def run(answer):
    client = FakeClient(answer)
    with patch.object(ssh_hw, "get_ssh_client", lambda *a, **k: client):
        try:
            return ssh_hw.get_hardware_info("bmc.example.net", "root", "pw"), client
        except Exception as e:
            return e, client


@pytest.mark.parametrize("answer", [idrac_cli, lambda cmd: ""])
def test_a_bmc_cli_is_not_hardware_data(answer):
    result, client = run(answer)
    assert isinstance(result, ssh_hw.NotAnOSShell)
    assert client.closed
    # Stops after the first batch: no telemetry commands against a BMC.
    assert not any(c.startswith("sensors") for c in client.commands)


def test_a_linux_shell_still_returns_hardware_data():
    result, client = run(linux)
    assert isinstance(result, dict), result
    assert result["system"]["kernel"] == "6.8.12-4-pve"
    assert result["system"]["os"] == "Debian GNU/Linux 12 (bookworm)"
    assert client.closed

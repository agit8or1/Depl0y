"""Rules that keep the security design in place (docs/security/secure-development.md).

A failure here usually means new code bypasses a shared control. Use the control; if that is
really impossible, add an exception with its reason to the exceptions table of docs/TESTING.md and here.
"""
import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "backend" / "app"
FILES = sorted(APP.rglob("*.py"))
TREES = {str(p.relative_to(APP)): ast.parse(p.read_text()) for p in FILES}

# Files that may start programs. Everything else uses app.services.execution.
STARTS_PROGRAMS = {
    "services/execution.py",                # the shared runner
    "services/disk_convert.py",             # streams a conversion's progress; Popen with an argument list
    "services/disk_convert_remote.py",      # the script that runs on the node; standard library only
}
# Files that may call paramiko's exec_command, with the number of calls. The commands are
# constants, or built with shell() where a value is involved.
EXEC_COMMAND = {
    "services/execution.py": 1,
    "services/ssh_hw.py": 6,
    "services/time_sync.py": 2,
    "services/updates.py": 3,
    "services/host_upgrade.py": 1,
    "api/llm.py": 3,
}
# Built with f-strings from validated, quoted values; run through hazfs.run_on_node
NOT_SHELL_COMMANDS = {"services/hazfs.py", "services/ceph.py", "services/time_sync.py", "services/host_upgrade.py"}


def calls(tree):
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call)]


def dotted(node) -> str:
    try:
        return ast.unparse(node)
    except Exception:
        return ""


def places(match):
    return sorted(f"{name}:{call.lineno}" for name, tree in TREES.items() for call in calls(tree) if match(name, call))


def test_programs_start_only_in_the_shared_runner():
    starts = re.compile(r"(^|\.)(subprocess|_?subprocess\w*)\.(run|Popen|call|check_call|check_output|getoutput|getstatusoutput)$"
                        r"|^os\.(system|popen|exec\w*|spawn\w*|posix_spawn\w*)$|create_subprocess_(exec|shell)$|^pty\.spawn$")
    assert places(lambda f, c: f not in STARTS_PROGRAMS and starts.search(dotted(c.func))) == []


def test_no_program_starts_through_a_shell():
    assert places(lambda f, c: any(k.arg == "shell" and not (isinstance(k.value, ast.Constant) and k.value.value is False)
                                   for k in c.keywords)) == []


def test_functions_are_not_imported_from_subprocess():
    found = [f"{name}:{n.lineno}" for name, tree in TREES.items() for n in ast.walk(tree)
             if isinstance(n, ast.ImportFrom) and n.module == "subprocess"]
    assert found == []


def test_exec_command_is_used_only_where_reviewed():
    count = {}
    for name, tree in TREES.items():
        n = sum(isinstance(c.func, ast.Attribute) and c.func.attr == "exec_command" for c in calls(tree))
        if n:
            count[name] = n
    assert count == EXEC_COMMAND


def _constant(node, tree) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _constant(node.left, tree) and _constant(node.right, tree)
    if isinstance(node, ast.IfExp):
        return _constant(node.body, tree) and _constant(node.orelse, tree)
    if isinstance(node, ast.Name):          # a module-level or local constant, assigned once
        values = [n.value for n in ast.walk(tree) if isinstance(n, ast.Assign)
                  and any(isinstance(t, ast.Name) and t.id == node.id for t in n.targets)]
        return len(values) == 1 and _constant(values[0], tree)
    return False


def test_shell_templates_are_constants():
    """shell(f"... {value}") would skip the quoting that shell() exists for."""
    bad = []
    for name, tree in TREES.items():
        for call in calls(tree):
            if dotted(call.func) in ("shell", "execution.shell", "ex.shell") and not (call.args and _constant(call.args[0], tree)):
                bad.append(f"{name}:{call.lineno}")
    assert bad == []


def test_only_the_runner_creates_shell_commands():
    assert places(lambda f, c: f != "services/execution.py" and dotted(c.func).endswith("ShellCommand")) == []


def test_run_on_node_is_used_only_where_reviewed():
    found = {name for name, tree in TREES.items() for c in calls(tree) if dotted(c.func).endswith("run_on_node")}
    assert found <= NOT_SHELL_COMMANDS | {"services/ssh_trust.py", "api/ceph.py", "api/node.py"}


def test_ssh_never_skips_the_host_key_check():
    text = "\n".join(p.read_text() for p in FILES if p.name != "ssh_trust.py")
    assert "StrictHostKeyChecking=no" not in text and "StrictHostKeyChecking=accept-new" not in text
    assert "AutoAddPolicy" not in text and "WarningPolicy" not in text


def test_passwords_never_reach_sshpass_on_the_command_line():
    assert places(lambda f, c: any(isinstance(a, ast.List) and [dotted(e) for e in a.elts[:2]] == ["'sshpass'", "'-p'"]
                                   for a in c.args)) == []


def test_tls_checks_are_not_switched_off():
    allowed = {"services/tls_trust.py"}
    assert places(lambda f, c: f not in allowed and any(
        k.arg in ("verify", "verify_ssl") and isinstance(k.value, ast.Constant) and k.value.value is False for k in c.keywords)) == []


def test_unsafe_functions_are_not_used():
    unsafe = {"eval", "exec", "pickle.loads", "pickle.load", "marshal.loads", "yaml.load", "yaml.unsafe_load", "tempfile.mktemp"}
    assert places(lambda f, c: dotted(c.func) in unsafe) == []


def test_archives_are_extracted_only_with_limits():
    assert places(lambda f, c: f != "services/disk_image.py" and isinstance(c.func, ast.Attribute) and c.func.attr == "extractall") == []


PUBLIC_ROUTES = {
    ("GET", ""),                            # name, version and "running"
    # sign-in and what it needs
    ("POST", "/auth/login"), ("POST", "/auth/2fa/login"), ("POST", "/auth/refresh"), ("POST", "/auth/logout"),
    ("GET", "/auth/oidc/config"), ("GET", "/auth/oidc/login"), ("GET", "/auth/oidc/callback"),
    # called by machines, with their own token; the install script holds no secret
    ("POST", "/vm-agent/register"), ("POST", "/vm-agent/report"), ("GET", "/vm-agent/actions/pending"),
    ("POST", "/vm-agent/actions/result"), ("GET", "/vm-agent/install.sh"),
    # the published release, for other installations
    ("GET", "/system-updates/version"), ("GET", "/system-updates/download"),
}


def test_every_route_requires_a_user_or_is_listed():
    """New routes are closed by default: a route without authentication must be listed here."""
    from tests.test_role_requirements import _min_role, _routes
    assert {key for key, route in _routes().items() if _min_role(route) == "none"} == PUBLIC_ROUTES


# ── frontend ────────────────────────────────────────────────────────────────

FRONTEND = [p for p in (ROOT / "frontend" / "src").rglob("*") if p.suffix in (".vue", ".js") and "tests" not in p.parts]


@pytest.mark.skipif(not FRONTEND, reason="frontend sources are not in this checkout")
def test_html_is_inserted_only_where_reviewed():
    """The number of v-html uses per view. Each one gets a constant, or text that was escaped or
    sanitized first (utils/markdown.js, sanitizeReportHtml.js, searchSnippet.js, escHtml)."""
    reviewed = {"GlobalTaskBar.vue": 1, "GlobalSearch.vue": 1, "StorageBrowser.vue": 1, "AIReportDetail.vue": 1, "ApiExplorer.vue": 1,
                "Documentation.vue": 3, "VMSearch.vue": 2, "About.vue": 1, "NetworkManagement.vue": 1, "Support.vue": 3, "Tasks.vue": 1,
                "VMDetail.vue": 1}
    found = {p.name: n for p in FRONTEND if (n := len(re.findall(r"\sv-html=", p.read_text())))}
    assert found == reviewed
    assert [p.name for p in FRONTEND if re.search(r"\.innerHTML\s*=|insertAdjacentHTML|document\.write\(", p.read_text())] == []


@pytest.mark.skipif(not FRONTEND, reason="frontend sources are not in this checkout")
def test_tokens_are_not_kept_in_web_storage():
    bad = [p.name for p in FRONTEND
           if re.search(r"(localStorage|sessionStorage)\.setItem\(\s*['\"][^'\"]*(token|password|secret)", p.read_text(), re.I)]
    assert bad == []

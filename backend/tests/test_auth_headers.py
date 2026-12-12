"""Test auth headers must not expire during a long test run.

Access tokens live 30 minutes. A token minted at import (collection) time is
stale for any test that runs more than 30 minutes later, which made late
test files (test_sdn, test_storage_browser, test_vm_agent_remediation) fail with
401 in slow full runs. tests/auth_headers.BearerHeaders mints on use instead.
"""
import ast
import pathlib

import jwt

from app.core.config import settings
from tests import auth_headers
from tests.auth_headers import BearerHeaders

TESTS = pathlib.Path(__file__).resolve().parent


def _claims(headers):
    token = headers["Authorization"].removeprefix("Bearer ")
    return jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])


def test_bearer_headers_behave_like_a_header_dict():
    h = BearerHeaders("admin")
    assert list(h) == ["Authorization"] and len(h) == 1
    merged = {**h, "X-Extra": "1"}
    assert merged["Authorization"].startswith("Bearer ") and merged["X-Extra"] == "1"
    assert _claims(h)["sub"] == "admin" and _claims(h)["type"] == "access"


def test_bearer_headers_remint_before_the_token_expires(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(auth_headers.time, "monotonic", lambda: now[0])
    h = BearerHeaders("viewer")
    first = h["Authorization"]
    now[0] += 60
    assert h["Authorization"] == first  # reused while fresh
    now[0] += 40 * 60  # well past the 30-minute token lifetime
    assert h["Authorization"] != first


def _minting_functions(tree):
    return {f.name for f in ast.walk(tree)
            if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
            and "create_access_token" in ast.unparse(f)} | {"create_access_token"}


def _import_time_calls(node, names, inside=False):
    """Calls to `names` evaluated at import: outside function bodies, or in decorators."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            if not inside and not isinstance(child, ast.Lambda):
                for dec in child.decorator_list:
                    yield from (c for c in ast.walk(dec) if isinstance(c, ast.Call)
                                and getattr(c.func, "id", getattr(c.func, "attr", "")) in names)
            yield from _import_time_calls(child, names, True)
            continue
        if not inside and isinstance(child, ast.Call) \
                and getattr(child.func, "id", getattr(child.func, "attr", "")) in names:
            yield child
        yield from _import_time_calls(child, names, inside)


def test_no_test_module_mints_an_access_token_at_import_time():
    offenders = []
    for path in sorted(TESTS.glob("*.py")):
        tree = ast.parse(path.read_text())
        names = _minting_functions(tree)
        if "pve_route_harness" in path.read_text():
            names.add("auth")
        offenders += [f"{path.name}:{c.lineno}: {ast.unparse(c)[:60]}"
                      for c in _import_time_calls(tree, names)]
    assert not offenders, ("tokens minted at import expire in long runs; use "
                           "tests.auth_headers.BearerHeaders instead:\n" + "\n".join(offenders))

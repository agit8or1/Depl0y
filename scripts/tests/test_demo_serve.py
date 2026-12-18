"""The screenshot demo proxy (scripts/screenshots/demo/serve.py) forwards only /api/v1 paths.

CodeQL alert py/partial-ssrf: the request target went into the backend URL after a
prefix check only, so a percent-encoded "..", such as /api/v1/%2e%2e/%2e%2e/x, reached
paths outside /api/v1. These tests check the allow-list directly and through a real
proxy in front of a stub backend that records what it receives.
"""
import http.client
import importlib.util
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SERVE = os.path.join(ROOT, "scripts", "screenshots", "demo", "serve.py")


def load_serve():
    spec = importlib.util.spec_from_file_location("demo_serve", SERVE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


serve = load_serve()
BACKEND = "http://127.0.0.1:8010"

ALLOWED = [
    "/api/v1",
    "/api/v1/",
    "/api/v1/vms",
    "/api/v1/vms/",
    "/api/v1/vms?node=pve1&limit=50",
    "/api/v1/logs?since=2026-12-18T10:00:00Z&q=a%20b",
    "/api/v1/proxmox/nodes/3/idrac",
    "/api/v1/llm/models/llama3.2:1b",
    "/api/v1/lxc/templates/local%3Avztmpl%2Fdebian-13.tar.zst",
    "/api/v1/pbs/tasks/UPID:pbs1:0000:0001:task::root@pam:",
    "/api/v1/search?q=../etc",  # only the path is a route; the query is data
]

REFUSED = [
    "",
    "/",
    "/index.html",
    "/api",
    "/api/",
    "/api/v2/vms",
    "/api/v1x",
    "/api/v1@evil.example.net/",
    "/api/v1/../admin",
    "/api/v1/vms/../../health",
    "/api/v1/./vms",
    "/api/v1/%2e%2e/%2e%2e/health",
    "/api/v1/%2E%2E/health",
    "/api/v1/.%2e/health",
    "/api/v1/%2e/vms",
    "/api/v1/vms\\..\\..\\health",
    "/api/v1/vms#frag",
    "/api/v1/a b",
    "/api/v1/vms\r\nHost: evil.example.net",
    "//evil.example.net/api/v1/vms",
    "http://evil.example.net/api/v1/vms",
    "/api/v1//",
]


class UpstreamUrl(unittest.TestCase):
    def test_api_v1_targets_go_to_the_backend(self):
        for target in ALLOWED:
            with self.subTest(target=target):
                self.assertEqual(serve.upstream_url(BACKEND, target), BACKEND + target)

    def test_everything_else_is_refused(self):
        for target in REFUSED:
            with self.subTest(target=target):
                self.assertIsNone(serve.upstream_url(BACKEND, target))

    def test_non_string_is_refused(self):
        self.assertIsNone(serve.upstream_url(BACKEND, None))
        self.assertIsNone(serve.upstream_url(BACKEND, b"/api/v1/vms"))

    def test_importing_does_not_start_a_server(self):
        # The module used to read sys.argv and serve at import time.
        self.assertTrue(callable(serve.main))


class _Recorder(BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *a):
        pass

    def _reply(self):
        type(self).seen.append((self.command, self.path))
        body = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_DELETE = _reply


def _start(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return thread


class ProxyEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.backend = HTTPServer(("127.0.0.1", 0), _Recorder)
        _start(cls.backend)
        serve.BACKEND = f"http://127.0.0.1:{cls.backend.server_port}"
        serve.DIST = ROOT  # any directory; static files are not under test
        cls.proxy = serve.Server(("127.0.0.1", 0), serve.Handler)
        _start(cls.proxy)

    @classmethod
    def tearDownClass(cls):
        for server in (cls.proxy, cls.backend):
            server.shutdown()
            server.server_close()

    def setUp(self):
        _Recorder.seen.clear()

    def request(self, method, target):
        """Send `target` verbatim as the request target (http.client does not normalise it)."""
        conn = http.client.HTTPConnection("127.0.0.1", self.proxy.server_port, timeout=10)
        try:
            conn.putrequest(method, target, skip_accept_encoding=True)
            conn.putheader("Content-Length", "0")
            conn.endheaders()
            resp = conn.getresponse()
            resp.read()
            return resp.status
        finally:
            conn.close()

    def test_api_requests_are_forwarded_unchanged(self):
        for method, target in [
            ("GET", "/api/v1/vms?node=pve1"),
            ("POST", "/api/v1/auth/login"),
            ("DELETE", "/api/v1/lxc/templates/local%3Avztmpl%2Fdebian-13.tar.zst"),
        ]:
            with self.subTest(target=target):
                _Recorder.seen.clear()
                self.assertEqual(self.request(method, target), 200)
                self.assertEqual(_Recorder.seen, [(method, target)])

    def test_encoded_dot_segments_never_reach_the_backend(self):
        for method in ("GET", "POST", "DELETE"):
            for target in ("/api/v1/%2e%2e/%2e%2e/health", "/api/v1/.%2e/health", "/api/v2/vms"):
                with self.subTest(method=method, target=target):
                    self.assertEqual(self.request(method, target), 404)
        self.assertEqual(_Recorder.seen, [])


if __name__ == "__main__":
    unittest.main()

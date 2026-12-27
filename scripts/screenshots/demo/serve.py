"""Serve the built Depl0y SPA and proxy /api/v1 to the demo backend.

    serve.py <frontend/dist> <backend base URL, e.g. http://127.0.0.1:8010> <port>
"""
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from http.server import HTTPServer, SimpleHTTPRequestHandler
from socketserver import ThreadingMixIn

DIST = ""
BACKEND = ""
HOP = {"connection", "keep-alive", "transfer-encoding", "content-encoding", "content-length"}

# The only request targets forwarded to the backend: /api/v1, then path segments and an
# optional query made of RFC 3986 characters (pchar, plus "/" and "?" in the query). No
# scheme, authority, fragment, backslash, whitespace or control character can match, so
# the target can only ever be a path on BACKEND.
_SEGMENT = r"[A-Za-z0-9._~!$&'()*+,;=:@%-]+"
API_TARGET = re.compile(rf"/api/v1(?:/{_SEGMENT})*/?(?:\?[A-Za-z0-9._~!$&'()*+,;=:@%/?-]*)?")


def upstream_url(backend, target):
    """The backend URL for a request target, or None if it must not be proxied.

    Besides the allow-list, any "." or ".." segment, literal or percent-encoded, is
    refused, so the path cannot climb out of /api/v1.
    """
    if not isinstance(target, str) or not API_TARGET.fullmatch(target):
        return None
    path = target.partition("?")[0]
    if any(urllib.parse.unquote(seg) in (".", "..") for seg in path.split("/")):
        return None
    return backend + target


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=DIST, **kw)

    def log_message(self, *a):
        pass

    def _proxy(self, method):
        # Only the API is proxied, for every method; the path stays relative to BACKEND.
        url = upstream_url(BACKEND, self.path)
        if url is None:
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
        req = urllib.request.Request(url, data=body,
                                     headers=headers, method=method)
        try:
            # Reviewed (B310): proxies /api/ to the local BACKEND only
            with urllib.request.urlopen(req, timeout=180) as r:  # nosec B310
                payload, code, hdrs = r.read(), r.status, r.headers
        except urllib.error.HTTPError as e:
            payload, code, hdrs = e.read(), e.code, e.headers
        except Exception as e:
            payload, code, hdrs = str(e).encode(), 502, {}
        self.send_response(code)
        for k, v in (hdrs.items() if hdrs else []):
            if k.lower() not in HOP:
                self.send_header(k, v)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path.startswith("/api/"):
            return self._proxy("GET")
        path = self.path.split("?")[0]
        # Confine the existence check to DIST; anything outside it gets the SPA page.
        candidate = os.path.realpath(os.path.join(DIST, path.lstrip("/")))
        inside = os.path.commonpath([DIST, candidate]) == DIST
        if path != "/" and (not inside or not os.path.exists(candidate)):
            self.path = "/index.html"      # SPA fallback
        return super().do_GET()

    def do_POST(self):
        return self._proxy("POST")

    def do_PUT(self):
        return self._proxy("PUT")

    def do_PATCH(self):
        return self._proxy("PATCH")

    def do_DELETE(self):
        return self._proxy("DELETE")


class Server(ThreadingMixIn, HTTPServer):
    daemon_threads = True


def main(argv):
    global DIST, BACKEND
    DIST = os.path.realpath(argv[1])
    BACKEND = argv[2].rstrip("/")
    Server(("127.0.0.1", int(argv[3])), Handler).serve_forever()


if __name__ == "__main__":
    main(sys.argv)

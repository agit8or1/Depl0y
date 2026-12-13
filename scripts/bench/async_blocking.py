#!/usr/bin/env python3
"""Benchmark: does a slow endpoint block the event loop for everyone else?

    cd backend && ../scripts/bench/async_blocking.py [--n 20] [--delay 0.2]

Runs the real FastAPI app in-process (httpx.AsyncClient + ASGITransport) against a
throwaway SQLite database. Outbound HTTP from the endpoints (RAG service on the VM,
ip-api.com) goes through HTTP_PROXY to a local fake proxy that answers every request
after --delay seconds, so the old (urllib) and new (httpx) code are stubbed the same way
and nothing leaves the machine. Fires --n concurrent requests per scenario while a ticker
calls /health every 20 ms, and reports:

    wall      total time for the burst
    p50/p95   latency of the slow requests
    health    p50/p95/max latency of /health during the burst (the key number: if the
              event loop is blocked, /health waits for the slow requests)

Developer tool; not run in CI.
"""
import argparse
import asyncio
import json
import os
import statistics
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ap = argparse.ArgumentParser()
ap.add_argument("--n", type=int, default=20)
ap.add_argument("--delay", type=float, default=0.2)
args = ap.parse_args()


class _Proxy(BaseHTTPRequestHandler):
    def _reply(self):
        time.sleep(args.delay)
        body = json.dumps({"status": "success", "country": "X", "countryCode": "XX",
                           "results": [], "documents": []}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_DELETE = _reply

    def log_message(self, *a):
        pass


proxy = ThreadingHTTPServer(("127.0.0.1", 0), _Proxy)
threading.Thread(target=proxy.serve_forever, daemon=True).start()
os.environ["HTTP_PROXY"] = os.environ["http_proxy"] = f"http://127.0.0.1:{proxy.server_port}"
os.environ["NO_PROXY"] = os.environ["no_proxy"] = ""

tmp = tempfile.mkdtemp(prefix="depl0y-bench-")
os.environ["DATABASE_URL"] = f"sqlite:///{tmp}/bench.db"
os.environ["LOG_FILE"] = f"{tmp}/app.log"
os.environ["DEPL0Y_KEY_DIR"] = f"{tmp}/keys"
os.environ["DEPL0Y_SSH_KNOWN_HOSTS"] = f"{tmp}/known_hosts"
sys.path.insert(0, os.getcwd())

import logging  # noqa: E402
import httpx  # noqa: E402
logging.getLogger("httpx").setLevel(logging.WARNING)
from app.core.config import settings  # noqa: E402
from app.core.database import SessionLocal, engine  # noqa: E402
from app.core.security import create_access_token, get_password_hash  # noqa: E402
from app.models.database import Base, User, UserRole  # noqa: E402

settings.RATE_LIMIT_ENABLED = False
Base.metadata.create_all(bind=engine)
s = SessionLocal()
s.add(User(id=1, username="admin", email="a@example.com", role=UserRole.ADMIN,
           hashed_password=get_password_hash("bench-password-1")))
s.commit()
s.close()

from app.main import app  # noqa: E402
from app.api import llm as llm_api  # noqa: E402

# RAG endpoints resolve the VM's address from the DB; point them at a fake host
# that the proxy answers for.
llm_api._get_vm_creds = lambda vm_id, db: (None, "rag.bench.invalid", "u", "p")
AUTH = {"Authorization": "Bearer " + create_access_token({"sub": "admin", "tv": 0})}

SCENARIOS = {
    "login (bcrypt + delay)": ("POST", "/api/v1/auth/login",
                               {"json": {"username": "admin", "password": "bench-password-1"}}),
    "rag query (outbound HTTP)": ("POST", "/api/v1/llm/ai-tune/1/rag/query",
                                  {"json": {"query": "q"}, "headers": AUTH}),
    "geoip lookup (outbound HTTP)": ("GET", "/api/v1/security/lookup-ip/8.8.8.8", {"headers": AUTH}),
}


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


async def run(name, method, path, kw):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://bench") as c:
        await c.request(method, path, **kw)          # warm-up
        health, stop = [], asyncio.Event()

        async def ticker():
            while not stop.is_set():
                t = time.perf_counter()
                await c.get("/health")
                health.append(time.perf_counter() - t)
                await asyncio.sleep(0.02)

        async def one():
            t = time.perf_counter()
            r = await c.request(method, path, **kw)
            return time.perf_counter() - t, r.status_code

        tick = asyncio.create_task(ticker())
        t0 = time.perf_counter()
        res = await asyncio.gather(*(one() for _ in range(args.n)))
        wall = time.perf_counter() - t0
        stop.set()
        await tick
    lat = [r[0] for r in res]
    codes = sorted({r[1] for r in res})
    print(f"| {name} | {args.n} | {wall:6.2f}s | {pct(lat,50)*1000:6.0f} | {pct(lat,95)*1000:6.0f} | "
          f"{pct(health,50)*1000:6.0f} | {pct(health,95)*1000:6.0f} | {max(health)*1000:6.0f} | {codes} |")


async def main():
    print(f"delay={args.delay}s per outbound call, n={args.n} concurrent\n")
    print("| scenario | n | wall | p50 ms | p95 ms | /health p50 | /health p95 | /health max | status |")
    print("|---|---|---|---|---|---|---|---|---|")
    for name, (m, p, kw) in SCENARIOS.items():
        await run(name, m, p, kw)

asyncio.run(main())

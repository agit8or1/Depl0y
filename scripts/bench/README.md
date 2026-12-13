# Benchmarks

Developer tools, not run in CI. Run from `backend/` with the backend virtualenv.

## async_blocking.py

Checks whether slow endpoints block the event loop for everyone else:

```bash
cd backend && ../scripts/bench/async_blocking.py --n 20 --delay 0.2
```

It runs the real app in-process against a throwaway SQLite database. Outbound HTTP goes
through `HTTP_PROXY` to a local fake proxy that answers after `--delay` seconds, so
nothing leaves the machine. The key column is `/health max`: if the event loop is
blocked, a cheap request waits behind the slow ones.

Measured on 2026-12-13 (same machine and method, 20 concurrent requests, 200 ms upstream delay):

| scenario | wall before | wall after | `/health` p95 before | `/health` p95 after | `/health` max before | `/health` max after |
|---|---|---|---|---|---|---|
| login (bcrypt + delay) | 10.35 s | 1.68 s | 10 312 ms | 360 ms | 10 312 ms | 524 ms |
| RAG query | 4.76 s | 1.70 s | 309 ms | 76 ms | 309 ms | 248 ms |
| GeoIP lookup | 4.37 s | 1.59 s | 4 354 ms | 70 ms | 4 354 ms | 349 ms |

A single request takes about 0.25 s with the 200 ms delay. Even with zero delay, 20
concurrent RAG or GeoIP requests take about 1.4 s. Profiling shows the event loop is
idle in `epoll` for most of that time, waiting on the threadpool (authentication
dependencies, SQLite) and the fake proxy, so it is not event-loop blocking.

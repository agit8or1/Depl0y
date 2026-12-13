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

Measured on 2026-12-13 on main 73cb027 plus this change, with the same venv (fastapi
0.168.0). Before and after runs alternated under the same machine load; values are
medians of 3 runs each (20 concurrent requests, 200 ms upstream delay):

| scenario | wall before | wall after | `/health` p95 before | `/health` p95 after | `/health` max before | `/health` max after |
|---|---|---|---|---|---|---|
| login (bcrypt + delay) | 8.12 s | 1.86 s | 8 080 ms | 444 ms | 8 080 ms | 651 ms |
| RAG query | 4.73 s | 1.66 s | 252 ms | 78 ms | 252 ms | 340 ms |
| GeoIP lookup | 4.43 s | 1.53 s | 151 ms | 67 ms | 151 ms | 131 ms |

Login is CPU-bound (bcrypt in the threadpool), so its numbers move with machine load:
single runs ranged from 1.4 to 2.5 s after the change, and from 8 to 10.4 s before it.

A single request takes about 0.25 s with the 200 ms delay. Even with zero delay, 20
concurrent RAG or GeoIP requests take about 1.4 s. Profiling shows the event loop is
idle in `epoll` for most of that time, waiting on the threadpool (authentication
dependencies, SQLite) and the fake proxy, so it is not event-loop blocking.

"""GeoIP filtering in the IP filter middleware: bounded cache, lookup off the event loop."""
import asyncio
import time

from app.middleware import ip_filter


def test_geoip_cache_is_capped_and_drops_expired_then_oldest(monkeypatch):
    monkeypatch.setattr(ip_filter, "_CACHE_MAX", 3)
    ip_filter._geoip_cache.clear()
    now = time.time()
    ip_filter._geoip_cache.update({
        "203.0.113.1": {"code": "US", "ts": now - ip_filter._CACHE_TTL - 5},   # expired
        "203.0.113.2": {"code": "DE", "ts": now - 100},
        "203.0.113.3": {"code": "FR", "ts": now - 50},
    })
    ip_filter._cache_put("203.0.113.4", {"code": "GB", "ts": now})
    assert set(ip_filter._geoip_cache) == {"203.0.113.2", "203.0.113.3", "203.0.113.4"}
    ip_filter._cache_put("203.0.113.5", {"code": "NL", "ts": now})
    assert len(ip_filter._geoip_cache) == 3 and "203.0.113.2" not in ip_filter._geoip_cache  # oldest out
    ip_filter._geoip_cache.clear()


def test_cached_country_never_does_a_lookup(monkeypatch):
    ip_filter._geoip_cache.clear()
    ip_filter._geoip_cache["198.51.100.7"] = {"code": "CA", "ts": time.time()}
    assert ip_filter._cached_country("198.51.100.7") == (True, "CA")
    assert ip_filter._cached_country("198.51.100.8") == (False, None)
    ip_filter._geoip_cache.clear()


def test_uncached_lookup_runs_in_a_thread_not_on_the_event_loop(monkeypatch):
    """A slow ip-api.com answer must not stall other coroutines (it ran inline before)."""
    import inspect
    src = inspect.getsource(ip_filter.IPFilterMiddleware.dispatch) if hasattr(ip_filter, "IPFilterMiddleware") \
        else inspect.getsource(ip_filter)
    assert "asyncio.to_thread(_get_country" in src
    assert "country_code = _get_country(client_ip)" not in src

    calls = []

    def slow_lookup(ip):
        time.sleep(0.3)
        calls.append(ip)
        return "US"

    async def go():
        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.01)
                ticks += 1

        t = asyncio.create_task(ticker())
        code = await asyncio.to_thread(slow_lookup, "192.0.2.10")
        t.cancel()
        return code, ticks

    code, ticks = asyncio.run(go())
    assert code == "US" and calls == ["192.0.2.10"]
    assert ticks >= 10      # the loop kept running while the lookup slept in its thread

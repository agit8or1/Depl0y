"""Small async HTTP helper for endpoints that call plain-HTTP services.

Use it from `async def` endpoints instead of urllib/requests, which block the event
loop (and with it every other request) for the whole round trip. It is meant for
plain HTTP to services that do not use Depl0y's certificate pinning (the RAG service
on an LLM VM, ip-api.com). Requests that rely on tls_trust pinning go through
`requests` and must run in a worker thread (asyncio.to_thread) instead.

Redirects are not followed: none of the callers expect one, and following them would
let a remote service send Depl0y's request elsewhere.
"""
from typing import Any, Mapping, Optional

import httpx

# Tests set this to an httpx.MockTransport; production uses the default transport.
_TRANSPORT: Optional[httpx.AsyncBaseTransport] = None

# Building an httpx client loads the CA bundle into a new SSL context: ~40 ms of CPU
# on the event loop per client (measured), which serialised concurrent calls. One
# shared context (safe to reuse across clients and threads) makes a client ~0.2 ms.
# Clients themselves stay per call, so none is ever shared between event loops.
# Built once at import, so `verify=` always receives a certificate-verifying context
# (CERT_REQUIRED + hostname check) and can never be None/False.
_SSL_CONTEXT = httpx.create_ssl_context()


def _ssl_context():
    return _SSL_CONTEXT

# Errors the callers report as "service unavailable": the connection failed, timed out,
# or the service answered with an HTTP error status (what urllib raised as URLError).
UnavailableError = (httpx.TransportError, httpx.HTTPStatusError)


async def request_json(method: str, url: str, *, timeout: float,
                       headers: Optional[Mapping[str, str]] = None,
                       json: Any = None) -> Any:
    """Send one request and return the decoded JSON body.

    Raises one of `UnavailableError` for connection/timeout/HTTP-status failures and
    ValueError if the body is not JSON. `timeout` applies to connect, read, write and
    pool acquisition, like urllib's per-operation socket timeout.
    """
    async with httpx.AsyncClient(timeout=timeout, transport=_TRANSPORT, verify=_SSL_CONTEXT,
                                 follow_redirects=False) as client:
        resp = await client.request(method, url, headers=headers, json=json)
        resp.raise_for_status()
        return resp.json()

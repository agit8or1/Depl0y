"""Downloading files from addresses that users enter (ISO and cloud images).

Local mirrors are normal here, so private addresses are allowed. Addresses that only make sense
from the Depl0y server itself are not: loopback and link-local (cloud metadata services).
Every redirect is checked again. Files appear under their final name only when they are complete.
"""
import bz2
import hashlib
import hmac
import ipaddress
import logging
import os
import socket
import tempfile
import zlib
from dataclasses import dataclass
from typing import Callable, Optional
from urllib.parse import urljoin, urlsplit

import requests
from urllib3 import HTTPConnectionPool, HTTPSConnectionPool

from app.core.errors import PublicError
from app.core.logsafe import log_safe
from app.services.disk_image import check_space
from app.services.tls_trust import PinningAdapter

logger = logging.getLogger(__name__)

CHUNK = 1 << 20
TIMEOUT = (15, 120)             # connect, and between two pieces of data
MAX_REDIRECTS = 5


@dataclass(frozen=True)
class Downloaded:
    size: int
    sha256: str


def _allowed(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return not (ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified)


def check_url(url: str) -> str:
    """The URL, if Depl0y may fetch it; PublicError otherwise."""
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise PublicError("The download address is not valid") from None
    if parts.scheme not in ("http", "https") or not host:
        raise PublicError("The download address must start with http:// or https://")
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError):
        raise PublicError("The server of the download address was not found") from None
    if not all(_allowed(a) for a in addresses):
        raise PublicError("This download address is not allowed: it points to the Depl0y server itself or a link-local address")
    return url


def _checked(connection_class):
    """The class with a check of the address it really connected to, before a request is sent:
    the name could resolve differently now than it did for check_url()."""
    class Connection(connection_class):
        def _new_conn(self):
            sock = super()._new_conn()
            if not _allowed(sock.getpeername()[0]):
                sock.close()
                raise PublicError("This download address is not allowed")
            return sock
    return Connection


class _HTTPPool(HTTPConnectionPool):
    ConnectionCls = _checked(HTTPConnectionPool.ConnectionCls)


class _HTTPSPool(HTTPSConnectionPool):
    ConnectionCls = _checked(HTTPSConnectionPool.ConnectionCls)


class _Adapter(PinningAdapter):
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": _HTTPPool, "https": _HTTPSPool}


def _open(session: requests.Session, url: str) -> requests.Response:
    for _ in range(MAX_REDIRECTS + 1):
        response = session.get(check_url(url), stream=True, timeout=TIMEOUT, allow_redirects=False,
                                headers={"Accept-Encoding": "identity"})
        try:
            if not response.is_redirect:
                response.raise_for_status()
                return response
            url = urljoin(url, response.headers["location"])
        except BaseException:
            response.close()
            raise
        response.close()
    raise PublicError("The download address redirects too often")


def _decompressor(compression: Optional[str]):
    if compression == "gzip":
        return zlib.decompressobj(wbits=31)
    return bz2.BZ2Decompressor() if compression == "bz2" else None


def _expand(decoder, data: bytes):
    """Decompressed pieces of at most CHUNK bytes, so a small input cannot fill the memory."""
    if decoder is None:
        yield data
        return
    if decoder.eof:
        raise PublicError("The compressed file has unexpected data at its end")
    while True:
        out = decoder.decompress(data, CHUNK)
        data = getattr(decoder, "unconsumed_tail", b"")
        if out:
            yield out
        if decoder.eof or (not data and len(out) < CHUNK):
            return


def fetch(url: str, target: str, *, max_bytes: int, sha256: Optional[str] = None, compression: Optional[str] = None,
          progress: Optional[Callable[[int], None]] = None) -> Downloaded:
    """Download `url` to `target` (blocking). `sha256` is the expected checksum of the stored
    file. Raises PublicError or requests.RequestException; nothing is left behind then."""
    directory = os.path.dirname(target)
    handle, partial = tempfile.mkstemp(prefix=".download-", dir=directory)
    try:
        with os.fdopen(handle, "wb") as out, requests.Session() as session:
            session.mount("http://", _Adapter())
            session.mount("https://", _Adapter())
            response = _open(session, url)
            total = int(response.headers.get("content-length") or 0)
            if total > max_bytes:
                raise PublicError(f"The file is larger than the limit of {max_bytes >> 30} GB", 413)
            check_space(directory, total)
            decoder, digest, size, received = _decompressor(compression), hashlib.sha256(), 0, 0
            for data in response.iter_content(CHUNK):
                received += len(data)
                for piece in _expand(decoder, data):
                    size += len(piece)
                    if size > max_bytes:
                        raise PublicError(f"The file is larger than the limit of {max_bytes >> 30} GB", 413)
                    digest.update(piece)
                    out.write(piece)
                check_space(directory, 0)
                if progress and total:
                    progress(min(100, received * 100 // total))
            if (total and received != total) or (decoder and not decoder.eof) or not size:
                raise PublicError("The download is incomplete")
        if sha256 and not hmac.compare_digest(digest.hexdigest(), sha256.lower()):
            raise PublicError("The downloaded file does not match its checksum")
        os.chmod(partial, 0o640)
        os.replace(partial, target)
        logger.info("Downloaded %s (%d bytes)", log_safe(os.path.basename(target)), size)
        return Downloaded(size, digest.hexdigest())
    finally:
        if os.path.exists(partial):
            os.unlink(partial)

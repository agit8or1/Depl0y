"""
WebSocket proxy endpoints for Proxmox VNC (noVNC) and xterm.js terminal access.

Provides:
  GET  /ticket/{host_id}/{node}/{vmid}      — VNC ticket for QEMU VMs
  GET  /lxc-ticket/{host_id}/{node}/{ctid}  — terminal ticket for LXC containers
  POST /ws-ticket                           — single-use ticket for the sockets below
  WS   /ws/vm/{host_id}/{node}/{vmid}       — VNC proxy for QEMU VMs
  WS   /ws/lxc/{host_id}/{node}/{vmid}      — terminal proxy for LXC containers
  WS   /ws/node/{host_id}/{node}            — terminal proxy for node shell

The sockets authenticate with ?ws_ticket=<ticket> from POST /ws-ticket (see
services/ws_tickets.py), never with the access token itself.
"""
import asyncio
import logging
import ssl
import urllib.parse
from typing import Literal, Optional, Tuple

import websockets
import websockets.exceptions
from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import PlainTextResponse, Response
from sqlalchemy.orm import Session

from app.core.database import SessionLocal, get_db
from app.core.logsafe import log_safe
from app.core.errors import api_error
from app.core.security import decrypt_data
from app.models import ProxmoxHost, User, UserRole
from app.services.proxmox import ProxmoxService
from pydantic import BaseModel, Field, model_validator

from app.services import tls_trust, ws_tickets
from app.api.auth import (
    ensure_host_access, get_current_user, require_operator, totp_enrollment_pending,
    user_has_host_access,
)

logger = logging.getLogger(__name__)

router = APIRouter()

# ---------------------------------------------------------------------------
# SPICE .vv file format template
# ---------------------------------------------------------------------------

_SPICE_VV_TEMPLATE = """\
[virt-viewer]
type=spice
host={host}
port={port}
password={password}
tls-port={tls_port}
fullscreen=0
title={title}
enable-smartcard=0
enable-usb-autoshare=1
delete-this-file=1
usb-filter=-1,-1,-1,-1,0
toggle-fullscreen=shift+f11
release-cursor=shift+f12
"""

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_ssl_context(host: ProxmoxHost) -> ssl.SSLContext:
    """SSL context for the outbound Proxmox WebSocket.

    verify_ssl hosts get normal CA verification. Otherwise the host's approved
    certificate (see services/tls_trust.py) is the only one accepted, the same
    check the REST client applies — so the API-token header is never sent to
    a server presenting some other certificate.
    """
    if getattr(host, "verify_ssl", False):
        return ssl.create_default_context()
    return tls_trust.websocket_ssl_context(host.hostname, host.port)


def _note_tls_failure(host: ProxmoxHost, exc: Exception) -> Optional[str]:
    """If *exc* is a certificate failure, record it and return a close reason."""
    if isinstance(exc, tls_trust.CertificateNotTrustedError):
        logger.error("Console proxy refused: %s", exc)
        return "Proxmox TLS certificate not trusted"
    if not isinstance(exc, ssl.SSLCertVerificationError) or getattr(host, "verify_ssl", False):
        return None
    try:
        if tls_trust.recheck_after_failure(host.hostname, host.port):
            return "Proxmox certificate was renewed; please reconnect"
    except tls_trust.CertificateChangedError as changed:
        logger.error("Console proxy refused: %s", changed)
        return "Proxmox TLS certificate changed; approve it under Settings"
    except Exception as other:
        logger.warning("TLS recheck failed for %s: %s", host.hostname, other)
    return None


def _get_db() -> Session:
    return SessionLocal()


_ROLE_RANK = {UserRole.VIEWER: 0, UserRole.OPERATOR: 1, UserRole.ADMIN: 2}


_KIND_MIN_ROLE = {"vm": UserRole.OPERATOR, "lxc": UserRole.OPERATOR, "node": UserRole.ADMIN}


def _role_ok(user: User, min_role: UserRole) -> bool:
    return _ROLE_RANK.get(user.role, -1) >= _ROLE_RANK[min_role]


async def _authenticate(ticket: Optional[str], db: Session,
                        target: ws_tickets.Target) -> Tuple[Optional[User], int, str, Optional[Tuple[str, int]]]:
    """Redeem a single-use WebSocket ticket for *target*.

    Returns (user, 0, "", vnc) on success, or (None, close_code, reason, None). The user
    is re-checked at connect time: still active, session not revoked
    (token_version), role still sufficient, the mandatory-2FA policy, and
    access to the target's Proxmox host.
    """
    redeemed = ws_tickets.consume(ticket, target)
    if redeemed is None:
        return None, 4401, "Unauthorized", None
    user = db.query(User).filter(User.id == redeemed.user_id).first()
    if user is None or not user.is_active:
        return None, 4401, "Unauthorized", None
    if redeemed.token_version < (getattr(user, "token_version", 0) or 0):
        return None, 4401, "Unauthorized", None
    if not _role_ok(user, _KIND_MIN_ROLE[target[0]]):
        return None, 4401, "Unauthorized", None
    if totp_enrollment_pending(user, db):
        return None, 4403, "totp_enrollment_required", None
    if not user_has_host_access(user, target[1], db):
        return None, 4403, "No access to this Proxmox host", None
    return user, 0, "", redeemed.vnc


class WsTicketRequest(BaseModel):
    kind: Literal["vm", "lxc", "node"]
    host_id: int
    node: str = Field(min_length=1, max_length=255)
    vmid: Optional[int] = None
    # The VNC session the page already opened (kind "vm"): kept here with the ticket, because
    # the VNC ticket is also the console password and must not appear in a URL.
    vnc_ticket: Optional[str] = Field(default=None, min_length=1, max_length=2048)
    vnc_port: Optional[int] = Field(default=None, ge=1, le=65535)

    @model_validator(mode="after")
    def _vmid_matches_kind(self):
        if (self.kind == "node") != (self.vmid is None):
            raise ValueError("vmid is required for vm/lxc and not allowed for node")
        if (self.vnc_ticket is None) != (self.vnc_port is None) or (self.vnc_ticket and self.kind != "vm"):
            raise ValueError("vnc_ticket and vnc_port belong together and to kind vm")
        return self


@router.post("/ws-ticket")
async def issue_ws_ticket(
    body: WsTicketRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Issue a single-use, short-lived ticket for one console WebSocket.

    get_current_user already applies the mandatory-2FA policy. Console
    sockets are for interactive sessions, so API keys cannot mint tickets.
    """
    if (request.headers.get("X-API-Key") or "").startswith("dk_"):
        raise HTTPException(status_code=403, detail="Console sessions require an interactive login")
    if not _role_ok(current_user, _KIND_MIN_ROLE[body.kind]):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    ensure_host_access(current_user, body.host_id, db)
    ticket = ws_tickets.issue(
        current_user.id, getattr(current_user, "token_version", 0) or 0,
        (body.kind, body.host_id, body.node, body.vmid),
        vnc=(body.vnc_ticket, body.vnc_port) if body.vnc_ticket else None,
    )
    return {"ticket": ticket, "expires_in": int(ws_tickets.TICKET_TTL)}


def _get_host_or_none(db: Session, host_id: int) -> Optional[ProxmoxHost]:
    return db.query(ProxmoxHost).filter(ProxmoxHost.id == host_id).first()


def _get_node_ip(svc, node: str, fallback_host: str) -> str:
    """
    Return the direct IP address for a Proxmox node so that VNC WebSocket
    connections go straight to the node rather than through the cluster VIP.
    The cluster VIP cannot proxy WebSocket streams cross-node (returns HTTP 500).
    """
    try:
        cluster_status = svc.proxmox.cluster.status.get()
        for entry in cluster_status:
            if entry.get("type") == "node" and entry.get("name") == node:
                ip = entry.get("ip")
                logger.debug("cluster_status node=%s entry=%s ip=%s", node, entry, ip)
                if ip:
                    return ip
        # Log all node entries to diagnose missing IP
        node_entries = [e for e in cluster_status if e.get("type") == "node"]
        logger.warning("_get_node_ip: node=%s not found with ip. nodes in cluster: %s", node, node_entries)
    except Exception as exc:
        logger.warning("_get_node_ip failed: %s", exc)
    return fallback_host


def _build_auth_header(host: ProxmoxHost) -> dict:
    """Build the Authorization header for the outbound Proxmox WebSocket."""
    if host.api_token_id and host.api_token_secret:
        try:
            secret = decrypt_data(host.api_token_secret)
        except Exception:
            secret = host.api_token_secret
        return {"Authorization": f"PVEAPIToken={host.api_token_id}={secret}"}
    # Fallback: no token configured — caller should handle
    return {}


async def _relay(ws_client: WebSocket, ws_proxmox):
    """
    Bidirectionally relay bytes/text between the browser WebSocket and
    the outbound Proxmox WebSocket until either side closes.
    """
    frames_to_client = 0
    frames_to_proxmox = 0

    async def client_to_proxmox():
        nonlocal frames_to_proxmox
        try:
            while True:
                # Use receive() to handle both binary and text frames without crashing
                msg = await ws_client.receive()
                logger.debug("client→proxmox msg type=%s bytes=%s text=%s",
                             msg.get("type"), len(msg.get("bytes") or b""), bool(msg.get("text")))
                if msg["type"] == "websocket.disconnect":
                    logger.info("client→proxmox: browser disconnected (code=%s)", msg.get("code"))
                    break
                if "bytes" in msg and msg["bytes"] is not None:
                    await ws_proxmox.send(msg["bytes"])
                    frames_to_proxmox += 1
                elif "text" in msg and msg["text"] is not None:
                    await ws_proxmox.send(msg["text"])
                    frames_to_proxmox += 1
        except (WebSocketDisconnect, websockets.exceptions.ConnectionClosed) as exc:
            logger.info("client→proxmox: connection closed: %s", exc)
        except Exception as exc:
            logger.info("client→proxmox relay error: %s", exc)

    async def proxmox_to_client():
        nonlocal frames_to_client
        try:
            async for message in ws_proxmox:
                frames_to_client += 1
                if frames_to_client == 1:
                    preview = message[:20] if isinstance(message, bytes) else message[:20].encode()
                    logger.info("proxmox→client first frame: %d bytes, preview=%r", len(message), preview)
                if isinstance(message, bytes):
                    await ws_client.send_bytes(message)
                else:
                    await ws_client.send_text(message)
        except (WebSocketDisconnect, websockets.exceptions.ConnectionClosed) as exc:
            logger.info("proxmox→client: connection closed: %s", exc)
        except Exception as exc:
            logger.info("proxmox→client relay error: %s", exc)

    task1 = asyncio.create_task(client_to_proxmox())
    task2 = asyncio.create_task(proxmox_to_client())
    done, pending = await asyncio.wait(
        [task1, task2], return_when=asyncio.FIRST_COMPLETED
    )
    logger.info("relay done: frames_to_client=%d frames_to_proxmox=%d done_tasks=%d",
                frames_to_client, frames_to_proxmox, len(done))
    for task in pending:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


# ---------------------------------------------------------------------------
# Ticket endpoints (REST)
# ---------------------------------------------------------------------------

@router.get("/ticket/{host_id}/{node}/{vmid}")
def get_vm_vnc_ticket(
    host_id: int,
    node: str,
    vmid: int,
    current_user: User = Depends(require_operator),
    db: Session = Depends(get_db),
):
    """
    Request a VNC ticket for a QEMU VM from Proxmox and return it so the
    frontend can display metadata (port, ticket) before opening the WebSocket.
    """
    ensure_host_access(current_user, host_id, db)
    host = _get_host_or_none(db, host_id)
    if host is None or not host.is_active:
        raise HTTPException(status_code=404, detail="Proxmox host not found")
    try:
        svc = ProxmoxService(host)
        result = svc.proxmox.nodes(node).qemu(vmid).vncproxy.post(websocket=1)
        return {
            "ticket": result.get("ticket"),
            "port": result.get("port"),
            "host": host.hostname,
        }
    except Exception as exc:
        logger.error('Failed to get VNC ticket for VM %s/%s/%s: %s', log_safe(host_id), log_safe(node), log_safe(vmid), log_safe(exc))
        raise api_error(502, 'Failed to obtain VNC ticket', exc)


@router.get("/lxc-ticket/{host_id}/{node}/{ctid}")
def get_lxc_ticket(
    host_id: int,
    node: str,
    ctid: int,
    current_user: User = Depends(require_operator),
    db: Session = Depends(get_db),
):
    """
    Request a terminal ticket for an LXC container from Proxmox.
    """
    ensure_host_access(current_user, host_id, db)
    host = _get_host_or_none(db, host_id)
    if host is None or not host.is_active:
        raise HTTPException(status_code=404, detail="Proxmox host not found")
    try:
        svc = ProxmoxService(host)
        result = svc.proxmox.nodes(node).lxc(ctid).termproxy.post()
        return {
            "ticket": result.get("ticket"),
            "port": result.get("port"),
            "host": host.hostname,
        }
    except Exception as exc:
        logger.error('Failed to get terminal ticket for LXC %s/%s/%s: %s', log_safe(host_id), log_safe(node), log_safe(ctid), log_safe(exc))
        raise api_error(502, 'Failed to obtain terminal ticket', exc)


# ---------------------------------------------------------------------------
# SPICE proxy endpoint (REST — returns .vv file)
# ---------------------------------------------------------------------------

@router.get("/spice/{host_id}/{node}/{vmid}", response_class=PlainTextResponse)
def get_vm_spice(
    host_id: int,
    node: str,
    vmid: int,
    current_user: User = Depends(require_operator),
    db: Session = Depends(get_db),
):
    """
    Request a SPICE connection file (.vv format) for a QEMU VM.

    Calls Proxmox spiceproxy, formats the returned parameters as a
    virt-viewer compatible .vv file, and returns it as plain text
    (the frontend downloads it directly).
    """
    ensure_host_access(current_user, host_id, db)
    host = _get_host_or_none(db, host_id)
    if host is None or not host.is_active:
        raise HTTPException(status_code=404, detail="Proxmox host not found")
    try:
        svc = ProxmoxService(host)
        # The Proxmox spiceproxy API requires a 'proxy' parameter — the address
        # the SPICE client should connect to.  We use the Proxmox host's own
        # hostname/IP as the proxy since Proxmox will redirect SPICE there.
        proxy_host = host.hostname or host.host or "localhost"
        result = svc.proxmox.nodes(node).qemu(vmid).spiceproxy.post(proxy=proxy_host)

        spice_host = result.get("host", proxy_host)
        port = result.get("port", "-1")
        tls_port = result.get("tls-port", "-1")
        password = result.get("password", "")
        title = f"VM {vmid} on {node}"

        vv_content = _SPICE_VV_TEMPLATE.format(
            host=spice_host,
            port=port,
            password=password,
            tls_port=tls_port,
            title=title,
        )

        return Response(
            content=vv_content,
            media_type="application/x-virt-viewer",
            headers={
                "Content-Disposition": f'attachment; filename="vm-{vmid}-spice.vv"'
            },
        )
    except Exception as exc:
        logger.error('Failed to get SPICE proxy for VM %s/%s/%s: %s', log_safe(host_id), log_safe(node), log_safe(vmid), log_safe(exc))
        raise api_error(502, 'Failed to obtain SPICE connection', exc)


# ---------------------------------------------------------------------------
# Endpoint: QEMU VM VNC proxy
# ---------------------------------------------------------------------------

@router.websocket("/ws/vm/{host_id}/{node}/{vmid}")
async def vm_vnc_proxy(
    websocket: WebSocket,
    host_id: int,
    node: str,
    vmid: int,
    ws_ticket: Optional[str] = Query(default=None),
):
    """
    WebSocket endpoint that proxies VNC for a QEMU VM.

    The browser connects here; this handler authenticates the user, then opens
    a WebSocket to Proxmox and relays all traffic bidirectionally.

    If the ticket was issued with a VNC session (opened by the frontend), that session is
    used directly to avoid a second vncproxy call which would conflict
    with the first. Otherwise a fresh vncproxy call is made.
    """
    db = _get_db()
    try:
        user, code, reason, vnc = await _authenticate(ws_ticket, db, ("vm", host_id, node, vmid))
        if user is None:
            await websocket.close(code=code, reason=reason)
            return

        host = _get_host_or_none(db, host_id)
        if host is None or not host.is_active:
            await websocket.close(code=4404, reason="Proxmox host not found")
            return

        svc = ProxmoxService(host)

        if vnc:
            # Reuse the session the frontend already opened — avoids double vncproxy
            vnc_ticket, vnc_port = vnc
        else:
            # Fallback: request a fresh VNC ticket from Proxmox
            try:
                ticket_data = svc.proxmox.nodes(node).qemu(vmid).vncproxy.post(websocket=1)
                vnc_port = ticket_data["port"]
                vnc_ticket = ticket_data["ticket"]
            except Exception as exc:
                logger.error('Failed to get VNC ticket for VM %s/%s/%s: %s', log_safe(host_id), log_safe(node), log_safe(vmid), log_safe(exc))
                await websocket.close(code=4502, reason="Failed to obtain VNC ticket")
                return

        encoded_ticket = urllib.parse.quote(vnc_ticket, safe="")
        # Use cluster VIP (host.hostname) — direct node IPs return empty response
        # for vncwebsocket connections; the cluster VIP correctly routes to all nodes.
        proxmox_url = (
            f"wss://{host.hostname}:{host.port}/api2/json/nodes/{node}"
            f"/qemu/{vmid}/vncwebsocket?port={vnc_port}&vncticket={encoded_ticket}"
        )
        auth_headers = _build_auth_header(host)
        logger.info('VNC connecting: node=%s host=%s port=%s ticket_source=%s', log_safe(node), log_safe(host.hostname), log_safe(vnc_port), 'frontend' if vnc else 'fresh')
        try:
            ssl_ctx = _make_ssl_context(host)
        except Exception as exc:
            await websocket.close(code=4502, reason=_note_tls_failure(host, exc) or "Proxmox TLS check failed")
            return

        # Log browser WebSocket headers for diagnosing proxy chain issues
        ws_headers = dict(websocket.scope.get("headers", []))
        logger.info(
            "VNC browser headers: key=%s proto=%s origin=%s extensions=%s client=%s",
            ws_headers.get(b"sec-websocket-key", b"(none)").decode("latin-1", errors="replace"),
            ws_headers.get(b"sec-websocket-protocol", b"(none)").decode("latin-1", errors="replace"),
            ws_headers.get(b"origin", b"(none)").decode("latin-1", errors="replace"),
            ws_headers.get(b"sec-websocket-extensions", b"(none)").decode("latin-1", errors="replace"),
            websocket.scope.get("client"),
        )

        try:
            async with websockets.connect(
                proxmox_url,
                additional_headers=auth_headers,
                ssl=ssl_ctx,
                subprotocols=["binary"],
            ) as ws_proxmox:
                logger.info('VNC proxy opened: user=%s host=%s node=%s vmid=%s subprotocol=%s', log_safe(user.username), log_safe(host.name), log_safe(node), log_safe(vmid), log_safe(ws_proxmox.subprotocol))
                # Accept the browser WebSocket AFTER the Proxmox connection is ready so
                # the browser receives RFB data immediately after the WS handshake.
                # Strip Sec-WebSocket-Extensions from scope headers before accepting so
                # uvicorn does NOT negotiate permessage-deflate compression. uvicorn 0.24
                # auto-negotiates this extension; NPM then strips it from the 101 response
                # before forwarding to Chrome. Chrome receives RSV1=1 compressed frames
                # without knowing compression was negotiated → protocol error → code 1006.
                websocket.scope["headers"] = [
                    (k, v) for k, v in websocket.scope.get("headers", [])
                    if k.lower() != b"sec-websocket-extensions"
                ]
                await websocket.accept(subprotocol=("binary" if "binary" in (websocket.scope.get("subprotocols") or []) else None))
                await _relay(websocket, ws_proxmox)
            logger.info('VNC relay ended cleanly: user=%s vmid=%s', log_safe(user.username), log_safe(vmid))
            try:
                await websocket.close(code=1000, reason="Session ended")
            except Exception:
                pass
        except websockets.exceptions.InvalidHandshake as exc:
            logger.error("VNC proxy handshake failed (bad ticket/port?): %s", exc)
            try:
                await websocket.close(code=4502, reason="Proxmox VNC handshake failed")
            except Exception:
                pass
        except Exception as exc:
            logger.error("VNC proxy connection failed: %s", exc)
            try:
                await websocket.close(code=4502, reason=_note_tls_failure(host, exc) or "Proxmox VNC connection failed")
            except Exception:
                pass
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Endpoint: LXC container terminal proxy
# ---------------------------------------------------------------------------

@router.websocket("/ws/lxc/{host_id}/{node}/{vmid}")
async def lxc_terminal_proxy(
    websocket: WebSocket,
    host_id: int,
    node: str,
    vmid: int,
    ws_ticket: Optional[str] = Query(default=None),
):
    """
    WebSocket endpoint that proxies an xterm.js terminal for an LXC container.

    Uses Proxmox termproxy to obtain a ticket, then connects to the vncwebsocket
    endpoint and relays traffic.
    """
    db = _get_db()
    try:
        user, code, reason, _ = await _authenticate(ws_ticket, db, ("lxc", host_id, node, vmid))
        if user is None:
            await websocket.close(code=code, reason=reason)
            return

        host = _get_host_or_none(db, host_id)
        if host is None or not host.is_active:
            await websocket.close(code=4404, reason="Proxmox host not found")
            return

        try:
            svc = ProxmoxService(host)
            ticket_data = svc.proxmox.nodes(node).lxc(vmid).termproxy.post()
            port = ticket_data["port"]
            term_ticket = ticket_data["ticket"]
        except Exception as exc:
            logger.error('Failed to get term ticket for LXC %s/%s/%s: %s', log_safe(host_id), log_safe(node), log_safe(vmid), log_safe(exc))
            await websocket.close(code=4502, reason="Failed to obtain terminal ticket")
            return

        encoded_ticket = urllib.parse.quote(term_ticket, safe="")
        proxmox_url = (
            f"wss://{host.hostname}:{host.port}/api2/json/nodes/{node}"
            f"/lxc/{vmid}/vncwebsocket?port={port}&vncticket={encoded_ticket}"
        )
        auth_headers = _build_auth_header(host)
        try:
            ssl_ctx = _make_ssl_context(host)
        except Exception as exc:
            await websocket.close(code=4502, reason=_note_tls_failure(host, exc) or "Proxmox TLS check failed")
            return

        try:
            async with websockets.connect(
                proxmox_url,
                additional_headers=auth_headers,
                ssl=ssl_ctx,
                subprotocols=["binary"],
            ) as ws_proxmox:
                logger.info('LXC terminal proxy opened: user=%s host=%s node=%s vmid=%s', log_safe(user.username), log_safe(host.name), log_safe(node), log_safe(vmid))
                websocket.scope["headers"] = [
                    (k, v) for k, v in websocket.scope.get("headers", [])
                    if k.lower() != b"sec-websocket-extensions"
                ]
                await websocket.accept(subprotocol=("binary" if "binary" in (websocket.scope.get("subprotocols") or []) else None))
                await _relay(websocket, ws_proxmox)
        except Exception as exc:
            logger.error("LXC terminal proxy connection failed: %s", exc)
            try:
                await websocket.close(code=4502, reason=_note_tls_failure(host, exc) or "Proxmox terminal connection failed")
            except Exception:
                pass
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Endpoint: Node shell terminal proxy
# ---------------------------------------------------------------------------

@router.websocket("/ws/node/{host_id}/{node}")
async def node_terminal_proxy(
    websocket: WebSocket,
    host_id: int,
    node: str,
    ws_ticket: Optional[str] = Query(default=None),
):
    """
    WebSocket endpoint that proxies an xterm.js shell terminal for a Proxmox node.

    Uses Proxmox node termproxy to obtain a ticket, then connects to the node
    vncwebsocket endpoint and relays traffic.
    """
    db = _get_db()
    try:
        user, code, reason, _ = await _authenticate(ws_ticket, db, ("node", host_id, node, None))
        if user is None:
            await websocket.close(code=code, reason=reason)
            return

        host = _get_host_or_none(db, host_id)
        if host is None or not host.is_active:
            await websocket.close(code=4404, reason="Proxmox host not found")
            return

        try:
            svc = ProxmoxService(host)
            ticket_data = svc.proxmox.nodes(node).termproxy.post()
            port = ticket_data["port"]
            term_ticket = ticket_data["ticket"]
        except Exception as exc:
            logger.error('Failed to get term ticket for node %s/%s: %s', log_safe(host_id), log_safe(node), log_safe(exc))
            await websocket.close(code=4502, reason="Failed to obtain terminal ticket")
            return

        encoded_ticket = urllib.parse.quote(term_ticket, safe="")
        proxmox_url = (
            f"wss://{host.hostname}:{host.port}/api2/json/nodes/{node}"
            f"/vncwebsocket?port={port}&vncticket={encoded_ticket}"
        )
        auth_headers = _build_auth_header(host)
        try:
            ssl_ctx = _make_ssl_context(host)
        except Exception as exc:
            await websocket.close(code=4502, reason=_note_tls_failure(host, exc) or "Proxmox TLS check failed")
            return

        try:
            async with websockets.connect(
                proxmox_url,
                additional_headers=auth_headers,
                ssl=ssl_ctx,
                subprotocols=["binary"],
            ) as ws_proxmox:
                logger.info('Node terminal proxy opened: user=%s host=%s node=%s', log_safe(user.username), log_safe(host.name), log_safe(node))
                websocket.scope["headers"] = [
                    (k, v) for k, v in websocket.scope.get("headers", [])
                    if k.lower() != b"sec-websocket-extensions"
                ]
                await websocket.accept(subprotocol=("binary" if "binary" in (websocket.scope.get("subprotocols") or []) else None))
                await _relay(websocket, ws_proxmox)
        except Exception as exc:
            logger.error("Node terminal proxy connection failed: %s", exc)
            try:
                await websocket.close(code=4502, reason=_note_tls_failure(host, exc) or "Proxmox terminal connection failed")
            except Exception:
                pass
    finally:
        db.close()

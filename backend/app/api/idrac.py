"""iDRAC / iLO out-of-band management API routes."""
from fastapi import APIRouter, Depends, HTTPException, Path, Body
from sqlalchemy.orm import Session
from pydantic import BaseModel
from typing import Optional, Dict
from datetime import datetime

from app.core.database import get_db
from app.core.security import encrypt_data, decrypt_data
from app.api.auth import (
    accessible_host_ids, ensure_host_access, get_current_user, require_admin, require_operator,
)
from app.models.database import ProxmoxHost, StandaloneBMC, User, ProxmoxNode, SystemSettings
from app.services.idrac import BmcNotSupported, RedfishClient
import logging

logger = logging.getLogger(__name__)
router = APIRouter()

# ─────────────────────────────────────────────────────────────
# BMC status cache (updated by scheduler every 2 min)
# ─────────────────────────────────────────────────────────────
# Keys: "pve:{id}", "pbs:{id}", "standalone:{id}"
bmc_status_cache: dict = {}


# ─────────────────────────────────────────────────────────────
# Schemas
# ─────────────────────────────────────────────────────────────

class StandaloneBMCCreate(BaseModel):
    name: str
    description: Optional[str] = None
    idrac_hostname: str
    idrac_port: int = 443
    idrac_username: str
    idrac_password: str
    idrac_type: str = "idrac"
    idrac_use_ssh: bool = False


class StandaloneBMCUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    idrac_hostname: Optional[str] = None
    idrac_port: Optional[int] = None
    idrac_username: Optional[str] = None
    idrac_password: Optional[str] = None
    idrac_type: Optional[str] = None
    idrac_use_ssh: Optional[bool] = None
    is_active: Optional[bool] = None


class StandaloneBMCResponse(BaseModel):
    id: int
    name: str
    description: Optional[str] = None
    idrac_hostname: str
    idrac_port: int
    idrac_username: str
    idrac_type: str
    idrac_use_ssh: Optional[bool] = False
    is_active: bool
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


# ─────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────

def _get_host_or_404(db: Session, host_id: int) -> ProxmoxHost:
    host = db.query(ProxmoxHost).filter(ProxmoxHost.id == host_id).first()
    if not host:
        raise HTTPException(status_code=404, detail="Proxmox host not found")
    return host


def _build_client_from_obj(obj) -> RedfishClient:
    """Build a RedfishClient from any object with idrac_* fields."""
    if not getattr(obj, "idrac_hostname", None):
        raise HTTPException(status_code=400, detail="No iDRAC/iLO configured")
    if not obj.idrac_username or not obj.idrac_password:
        raise HTTPException(status_code=400, detail="iDRAC/iLO credentials not configured")
    try:
        password = decrypt_data(obj.idrac_password)
    except Exception:
        raise HTTPException(status_code=500, detail="Failed to decrypt iDRAC/iLO password")
    return RedfishClient(
        hostname=obj.idrac_hostname,
        username=obj.idrac_username,
        password=password,
        port=obj.idrac_port or 443,
        bmc_type=obj.idrac_type or "idrac",
    )


def _build_client(host: ProxmoxHost) -> RedfishClient:
    return _build_client_from_obj(host)


# ─────────────────────────────────────────────────────────────
# BMC status cache endpoint
# ─────────────────────────────────────────────────────────────

_UNSCOPED = object()


def _bmc_cache_for_user(user: User, db: Session) -> dict:
    """BMCs of Proxmox hosts/nodes follow per-host access. PBS and standalone
    BMCs are not tied to a Proxmox host and stay visible."""
    allowed = accessible_host_ids(user, db)
    if allowed is None:
        return bmc_status_cache
    node_host = {nid: hid for nid, hid in db.query(ProxmoxNode.id, ProxmoxNode.host_id)}
    out = {}
    for key, entry in list(bmc_status_cache.items()):
        owner = _bmc_key_host(key, node_host)
        if owner is _UNSCOPED or owner in allowed:
            out[key] = entry
    return out


def _bmc_key_host(key: str, node_host: dict):
    """Proxmox host id a BMC cache key belongs to, or _UNSCOPED (PBS/standalone)."""
    kind, _, raw = str(key).partition(":")
    try:
        obj_id = int(raw)
    except ValueError:
        return None
    if kind == "pve":
        return obj_id
    if kind == "pve_node":
        return node_host.get(obj_id)
    if kind in ("pbs", "standalone"):
        return _UNSCOPED
    return None


@router.get("/status")
def get_bmc_status(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Return cached BMC status for all servers (updated by scheduler)."""
    return _bmc_cache_for_user(current_user, db)


@router.get("/history/{cache_key:path}")
def get_bmc_history(
    cache_key: str,
    days: int = 1,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Power/temperature history for one BMC (up to 120 days), averaged into
    at most ~400 buckets so long ranges stay small."""
    from datetime import timedelta
    from app.models.database import BmcReading

    if accessible_host_ids(current_user, db) is not None:
        node_host = {nid: hid for nid, hid in db.query(ProxmoxNode.id, ProxmoxNode.host_id)}
        owner = _bmc_key_host(cache_key, node_host)
        if owner is not _UNSCOPED:
            ensure_host_access(current_user, owner, db)
    days = max(1, min(days, 120))
    since = datetime.utcnow() - timedelta(days=days)
    rows = (
        db.query(BmcReading)
        .filter(BmcReading.bmc_key == cache_key, BmcReading.captured_at >= since)
        .order_by(BmcReading.captured_at)
        .all()
    )
    bucket_s = max(120, days * 86400 // 400)
    points, cur = [], None
    for r in rows:
        b = int(r.captured_at.timestamp()) // bucket_s
        if cur is None or cur["b"] != b:
            if cur:
                points.append(cur)
            cur = {"b": b, "t": r.captured_at.isoformat(), "w": [], "c": [], "down": 0, "n": 0}
        cur["n"] += 1
        if not r.reachable:
            cur["down"] += 1
        if r.consumed_watts is not None:
            cur["w"].append(r.consumed_watts)
        if r.max_temp_c is not None:
            cur["c"].append(r.max_temp_c)
    if cur:
        points.append(cur)
    avg = lambda xs: round(sum(xs) / len(xs), 1) if xs else None
    return {
        "key": cache_key,
        "days": days,
        "points": [
            {"t": p["t"], "watts": avg(p["w"]), "max_temp_c": avg(p["c"]),
             "max_watts": max(p["w"]) if p["w"] else None,
             "reachable": p["down"] == 0}
            for p in points
        ],
    }


@router.post("/poll")
def trigger_bmc_poll(current_user: User = Depends(require_operator), db: Session = Depends(get_db)):
    """Trigger an immediate BMC poll in the background and return the current cache."""
    import threading
    from app.services.scheduler import run_bmc_poll
    threading.Thread(target=run_bmc_poll, daemon=True).start()
    return _bmc_cache_for_user(current_user, db)


@router.put("/model-override/{cache_key:path}")
def set_model_override(
    cache_key: str,
    body: Dict[str, str] = Body(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Set or clear the manual model override for a BMC cache entry.

    `cache_key` is the BMC cache key, e.g. `pve_node:1` or `pve:3`. Pass
    `{"model": "Dell PowerEdge R730xd"}` to set, or empty string / null to clear.
    iDRAC 7 doesn't expose Model via Redfish, so this is the only way to label
    those boxes correctly.
    """
    if ":" not in cache_key or cache_key.split(":", 1)[0] not in ("pve", "pve_node", "pbs", "standalone"):
        raise HTTPException(status_code=400, detail="Invalid cache key")
    new_model = (body.get("model") or "").strip() if isinstance(body, dict) else ""
    settings_key = f"model_override:{cache_key}"
    row = db.query(SystemSettings).filter(SystemSettings.key == settings_key).first()
    if not new_model:
        if row:
            db.delete(row)
            db.commit()
        # Reflect change in live cache so UI updates without waiting for next poll
        if cache_key in bmc_status_cache:
            entry = bmc_status_cache[cache_key]
            entry["model"] = entry.get("auto_model")
        return {"status": "cleared"}
    if row:
        row.value = new_model
    else:
        row = SystemSettings(key=settings_key, value=new_model)
        db.add(row)
    db.commit()
    if cache_key in bmc_status_cache:
        bmc_status_cache[cache_key]["model"] = new_model
    return {"status": "ok", "model": new_model}


# ─────────────────────────────────────────────────────────────
# Proxmox host iDRAC endpoints
# ─────────────────────────────────────────────────────────────

@router.get("/{host_id}/test")
def test_idrac_connection(
    host_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    host = _get_host_or_404(db, host_id)
    client = _build_client(host)
    try:
        success = client.test_connection()
        if success:
            return {"status": "success", "message": f"Connected to {host.idrac_type or 'BMC'} successfully"}
        return {"status": "error", "message": "Connection established but Redfish response invalid"}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@router.get("/{host_id}/info")
def get_server_info(
    host_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    host = _get_host_or_404(db, host_id)
    client = _build_client(host)
    try:
        return client.get_system_info()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


@router.get("/{host_id}/power")
def get_power_state(
    host_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    host = _get_host_or_404(db, host_id)
    client = _build_client(host)
    try:
        state = client.get_power_state()
        return {"host_id": host_id, "power_state": state}
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


@router.post("/{host_id}/power/{action}")
def power_action(
    host_id: int,
    action: str = Path(...),
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    valid_actions = ("on", "off", "graceful_off", "reset", "graceful_reset", "power_cycle", "pxe")
    if action not in valid_actions:
        raise HTTPException(status_code=400, detail=f"Invalid action '{action}'")
    host = _get_host_or_404(db, host_id)
    client = _build_client(host)
    try:
        result = client.power_action(action)
        logger.info(f"Power action '{action}' on host {host_id} by {current_user.username}")
        return {"status": "success", "action": action, "result": result}
    except BmcNotSupported as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


@router.get("/{host_id}/logs")
def get_event_log(
    host_id: int,
    limit: int = 50,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    host = _get_host_or_404(db, host_id)
    client = _build_client(host)
    try:
        entries = client.get_event_log(limit=limit)
        return {"host_id": host_id, "entries": entries}
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


@router.get("/{host_id}/thermal")
def get_thermal(
    host_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    host = _get_host_or_404(db, host_id)
    client = _build_client(host)
    try:
        return client.get_thermal()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


@router.get("/{host_id}/power-usage")
def get_power_usage(
    host_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    host = _get_host_or_404(db, host_id)
    client = _build_client(host)
    try:
        return client.get_power_usage()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


@router.get("/{host_id}/manager")
def get_manager_info(
    host_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    host = _get_host_or_404(db, host_id)
    client = _build_client(host)
    try:
        return client.get_manager_info()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


@router.get("/{host_id}/network")
def get_network_interfaces(
    host_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    host = _get_host_or_404(db, host_id)
    client = _build_client(host)
    try:
        return client.get_network_interfaces()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


@router.patch("/{host_id}/network/{iface_id}")
def patch_network_interface(
    host_id: int,
    iface_id: str,
    config: dict,
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    host = _get_host_or_404(db, host_id)
    client = _build_client(host)
    try:
        return client.patch_network_interface(iface_id, config)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


@router.get("/{host_id}/processors")
def get_processors(
    host_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    host = _get_host_or_404(db, host_id)
    client = _build_client(host)
    try:
        return client.get_processors()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


@router.get("/{host_id}/memory")
def get_memory_modules(
    host_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    host = _get_host_or_404(db, host_id)
    client = _build_client(host)
    try:
        return client.get_memory_modules()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


@router.get("/{host_id}/storage")
def get_storage(
    host_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    host = _get_host_or_404(db, host_id)
    client = _build_client(host)
    try:
        return client.get_storage()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


@router.get("/{host_id}/firmware")
def get_firmware_inventory(
    host_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    host = _get_host_or_404(db, host_id)
    client = _build_client(host)
    try:
        return client.get_firmware_inventory()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


@router.get("/{host_id}/sensors")
def get_sensors(
    host_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return unified IPMI-style sensor table (temperatures, fans, voltages, PSUs)."""
    host = _get_host_or_404(db, host_id)
    client = _build_client(host)
    try:
        return client.get_sensors()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


# ─────────────────────────────────────────────────────────────
# SSH-based hardware / network (host OS, not BMC)
# ─────────────────────────────────────────────────────────────

_EMPTY_HW = {"processors": [], "modules": [], "controllers": [], "system": {},
             "max_temp_c": None, "consumed_watts": None, "raid_arrays": []}
_EMPTY_LOGS = {"entries": []}


def _ssh_ok(fn, *args, empty, label="ssh", **kwargs):
    """Run an SSH data-fetch call; return `empty` (with _ssh_error) instead of
    raising when SSH isn't usable on this BMC (common for iDRAC CLI endpoints)."""
    try:
        return fn(*args, **kwargs)
    except Exception as e:
        import logging as _log
        _log.getLogger(__name__).info(f"{label}: SSH unavailable: {e}")
        return {**empty, "_ssh_error": str(e)}


def _get_ssh_creds(obj, hostname_attr: str = "hostname"):
    """Extract SSH hostname + decrypted credentials from a host object."""
    ssh_host = getattr(obj, hostname_attr, None)
    if ssh_host and isinstance(obj, ProxmoxHost) and hostname_attr == "hostname":
        from app.services.host_ssh import ssh_address
        ssh_host = ssh_address(obj)   # the API hostname may not reach the node's SSH
    if not ssh_host:
        raise HTTPException(status_code=400, detail="No hostname configured for SSH")
    if not getattr(obj, "idrac_username", None) or not getattr(obj, "idrac_password", None):
        raise HTTPException(status_code=400, detail="iDRAC credentials not configured (used for SSH)")
    try:
        password = decrypt_data(obj.idrac_password)
    except Exception:
        raise HTTPException(status_code=500, detail="Failed to decrypt credentials")
    return ssh_host, obj.idrac_username, password


@router.post("/{host_id}/ssh/update")
def run_ssh_update(host_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    host = _get_host_or_404(db, host_id)
    ssh_host, username, password = _get_ssh_creds(host, "hostname")
    try:
        from app.services.ssh_hw import run_system_update
        return run_system_update(ssh_host, username, password)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"SSH error: {str(e)}")

@router.post("/standalone/{bmc_id}/ssh/update")
def run_standalone_ssh_update(bmc_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc: raise HTTPException(status_code=404, detail="Standalone BMC not found")
    ssh_host, username, password = _get_ssh_creds(bmc, "idrac_hostname")
    try:
        from app.services.ssh_hw import run_system_update
        return run_system_update(ssh_host, username, password)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"SSH error: {str(e)}")

@router.get("/{host_id}/ssh/test")
def test_ssh_connection(host_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    host = _get_host_or_404(db, host_id)
    ssh_host, username, password = _get_ssh_creds(host, "hostname")
    try:
        from app.services.ssh_hw import test_ssh
        test_ssh(ssh_host, username, password)
        return {"status": "success", "message": f"SSH connection to {ssh_host} successful"}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@router.get("/{host_id}/ssh/hardware")
def get_ssh_hardware(
    host_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    host = _get_host_or_404(db, host_id)
    ssh_host, username, password = _get_ssh_creds(host, "hostname")
    from app.services.ssh_hw import get_hardware_info
    return _ssh_ok(get_hardware_info, ssh_host, username, password, empty=_EMPTY_HW, label=f"host:{host_id}")


@router.get("/{host_id}/ssh/network")
def get_ssh_network(host_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    host = _get_host_or_404(db, host_id)
    ssh_host, username, password = _get_ssh_creds(host, "hostname")
    try:
        from app.services.ssh_hw import get_network_info
        return get_network_info(ssh_host, username, password)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"SSH error: {str(e)}")

@router.get("/{host_id}/ssh/firmware")
def get_ssh_firmware(host_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    host = _get_host_or_404(db, host_id)
    ssh_host, username, password = _get_ssh_creds(host, "hostname")
    try:
        from app.services.ssh_hw import get_firmware_info
        return get_firmware_info(ssh_host, username, password)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"SSH error: {str(e)}")

@router.get("/{host_id}/ssh/logs")
def get_ssh_logs(host_id: int, limit: int = 100, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    host = _get_host_or_404(db, host_id)
    ssh_host, username, password = _get_ssh_creds(host, "hostname")
    from app.services.ssh_hw import get_log_entries
    return _ssh_ok(get_log_entries, ssh_host, username, password, limit=limit, empty=_EMPTY_LOGS, label=f"host:{host_id}")


# ─────────────────────────────────────────────────────────────
# Proxmox Node iDRAC endpoints  (per-physical-server BMC)
# ─────────────────────────────────────────────────────────────

def _get_node_or_404(db: Session, node_id: int) -> ProxmoxNode:
    node = db.query(ProxmoxNode).filter(ProxmoxNode.id == node_id).first()
    if not node:
        raise HTTPException(status_code=404, detail="Proxmox node not found")
    return node


@router.get("/node/list")
def list_nodes_with_idrac(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return all ProxmoxNodes so users can configure iDRAC/iLO for each."""
    allowed = accessible_host_ids(current_user, db)
    q = db.query(ProxmoxNode)
    if allowed is not None:
        q = q.filter(ProxmoxNode.host_id.in_(allowed))
    nodes = q.order_by(ProxmoxNode.node_name).all()
    return [
        {
            "id": n.id,
            "name": n.node_name,
            "node_name": n.node_name,
            "host_id": n.host_id,
            "idrac_hostname": n.idrac_hostname,
            "idrac_port": n.idrac_port or 443,
            "idrac_username": n.idrac_username,
            "idrac_type": n.idrac_type or "idrac",
            "idrac_use_ssh": bool(n.idrac_use_ssh),
            "status": n.status,
        }
        for n in nodes
    ]


@router.get("/node/{node_id}/test")
def test_node_idrac(node_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    node = _get_node_or_404(db, node_id)
    client = _build_client_from_obj(node)
    try:
        success = client.test_connection()
        msg = f"Connected to {node.idrac_type or 'BMC'} successfully" if success else "Connection established but Redfish response invalid"
        return {"status": "success" if success else "error", "message": msg}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@router.get("/node/{node_id}/info")
def get_node_idrac_info(node_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    node = _get_node_or_404(db, node_id)
    client = _build_client_from_obj(node)
    try:
        return client.get_system_info()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


@router.get("/node/{node_id}/power")
def get_node_power_state(node_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    node = _get_node_or_404(db, node_id)
    client = _build_client_from_obj(node)
    try:
        return {"node_id": node_id, "power_state": client.get_power_state()}
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


@router.post("/node/{node_id}/clear-sel")
def node_clear_sel(node_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    node = _get_node_or_404(db, node_id)
    try:
        result = _build_client_from_obj(node).clear_sel()
        _bust_node_sel_cache(node_id)
        logger.info(f"SEL cleared on node {node_id} by {current_user.username}")
        return {"status": "success", "result": result}
    except BmcNotSupported as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


@router.post("/{host_id}/clear-sel")
def host_clear_sel(host_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    host = _get_host_or_404(db, host_id)
    try:
        result = _build_client_from_obj(host).clear_sel()
        logger.info(f"SEL cleared on host {host_id} by {current_user.username}")
        return {"status": "success", "result": result}
    except BmcNotSupported as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


@router.post("/standalone/{bmc_id}/clear-sel")
def standalone_clear_sel(bmc_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc:
        raise HTTPException(status_code=404, detail="Standalone BMC not found")
    try:
        result = _build_client_from_obj(bmc).clear_sel()
        logger.info(f"SEL cleared on standalone BMC {bmc_id} by {current_user.username}")
        return {"status": "success", "result": result}
    except BmcNotSupported as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


@router.post("/node/{node_id}/power/{action}")
def node_power_action(node_id: int, action: str = Path(...), current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    valid_actions = ("on", "off", "graceful_off", "reset", "graceful_reset", "power_cycle", "pxe")
    if action not in valid_actions:
        raise HTTPException(status_code=400, detail=f"Invalid action '{action}'")
    node = _get_node_or_404(db, node_id)
    client = _build_client_from_obj(node)
    try:
        result = client.power_action(action)
        logger.info(f"Power action '{action}' on node {node_id} by {current_user.username}")
        return {"status": "success", "action": action, "result": result}
    except BmcNotSupported as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


_node_sel_cache: dict[tuple, tuple[float, list]] = {}
_NODE_SEL_TTL = 15.0


@router.get("/node/{node_id}/logs")
def get_node_event_log(node_id: int, limit: int = 50, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    import time
    key = (node_id, limit)
    now = time.time()
    cached = _node_sel_cache.get(key)
    if cached and (now - cached[0]) < _NODE_SEL_TTL:
        return {"node_id": node_id, "entries": cached[1], "cached": True}
    node = _get_node_or_404(db, node_id)
    client = _build_client_from_obj(node)
    try:
        entries = client.get_event_log(limit=limit)
        _node_sel_cache[key] = (now, entries)
        return {"node_id": node_id, "entries": entries}
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


def _bust_node_sel_cache(node_id: int):
    for k in list(_node_sel_cache.keys()):
        if k[0] == node_id:
            _node_sel_cache.pop(k, None)


@router.get("/node/{node_id}/thermal")
def get_node_thermal(node_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    node = _get_node_or_404(db, node_id)
    return _build_client_from_obj(node).get_thermal()


@router.get("/node/{node_id}/power-usage")
def get_node_power_usage(node_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    node = _get_node_or_404(db, node_id)
    return _build_client_from_obj(node).get_power_usage()


@router.get("/node/{node_id}/manager")
def get_node_manager(node_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    node = _get_node_or_404(db, node_id)
    return _build_client_from_obj(node).get_manager_info()


@router.get("/node/{node_id}/network")
def get_node_network(node_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    node = _get_node_or_404(db, node_id)
    return _build_client_from_obj(node).get_network_interfaces()


@router.patch("/node/{node_id}/network/{iface_id}")
def patch_node_network(node_id: int, iface_id: str, config: dict, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    node = _get_node_or_404(db, node_id)
    return _build_client_from_obj(node).patch_network_interface(iface_id, config)


@router.get("/node/{node_id}/processors")
def get_node_processors(node_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    node = _get_node_or_404(db, node_id)
    return _build_client_from_obj(node).get_processors()


@router.get("/node/{node_id}/memory")
def get_node_memory(node_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    node = _get_node_or_404(db, node_id)
    return _build_client_from_obj(node).get_memory_modules()


@router.get("/node/{node_id}/storage")
def get_node_storage(node_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    node = _get_node_or_404(db, node_id)
    return _build_client_from_obj(node).get_storage()


@router.get("/node/{node_id}/firmware")
def get_node_firmware(node_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    node = _get_node_or_404(db, node_id)
    return _build_client_from_obj(node).get_firmware_inventory()


@router.get("/node/{node_id}/sensors")
def get_node_sensors(node_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    node = _get_node_or_404(db, node_id)
    return _build_client_from_obj(node).get_sensors()


@router.get("/node/{node_id}/ssh/test")
def test_node_ssh(node_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    node = _get_node_or_404(db, node_id)
    ssh_host, username, password = _get_ssh_creds(node, "idrac_hostname")
    try:
        from app.services.ssh_hw import test_ssh
        test_ssh(ssh_host, username, password)
        return {"status": "success", "message": f"SSH connection to {ssh_host} successful"}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@router.get("/node/{node_id}/ssh/hardware")
def get_node_ssh_hardware(node_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    node = _get_node_or_404(db, node_id)
    ssh_host, username, password = _get_ssh_creds(node, "idrac_hostname")
    from app.services.ssh_hw import get_hardware_info
    return _ssh_ok(get_hardware_info, ssh_host, username, password, empty=_EMPTY_HW, label=f"node:{node_id}")


@router.get("/node/{node_id}/ssh/network")
def get_node_ssh_network(node_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    node = _get_node_or_404(db, node_id)
    ssh_host, username, password = _get_ssh_creds(node, "idrac_hostname")
    from app.services.ssh_hw import get_network_info
    return get_network_info(ssh_host, username, password)


@router.get("/node/{node_id}/ssh/firmware")
def get_node_ssh_firmware(node_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    node = _get_node_or_404(db, node_id)
    ssh_host, username, password = _get_ssh_creds(node, "idrac_hostname")
    from app.services.ssh_hw import get_firmware_info
    return get_firmware_info(ssh_host, username, password)


@router.get("/node/{node_id}/ssh/logs")
def get_node_ssh_logs(node_id: int, limit: int = 100, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    node = _get_node_or_404(db, node_id)
    ssh_host, username, password = _get_ssh_creds(node, "idrac_hostname")
    from app.services.ssh_hw import get_log_entries
    return _ssh_ok(get_log_entries, ssh_host, username, password, limit=limit, empty=_EMPTY_LOGS, label=f"node:{node_id}")


@router.post("/node/{node_id}/ssh/update")
def run_node_ssh_update(node_id: int, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    node = _get_node_or_404(db, node_id)
    ssh_host, username, password = _get_ssh_creds(node, "idrac_hostname")
    from app.services.ssh_hw import run_system_update
    return run_system_update(ssh_host, username, password)


# ─────────────────────────────────────────────────────────────
# Standalone BMC CRUD
# ─────────────────────────────────────────────────────────────

@router.get("/standalone/", response_model=list[StandaloneBMCResponse])
def list_standalone_bmc(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return db.query(StandaloneBMC).order_by(StandaloneBMC.name).all()


@router.post("/standalone/", response_model=StandaloneBMCResponse)
def create_standalone_bmc(
    data: StandaloneBMCCreate,
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if db.query(StandaloneBMC).filter(StandaloneBMC.name == data.name).first():
        raise HTTPException(status_code=400, detail="A BMC entry with this name already exists")
    if data.idrac_type not in ("idrac", "ilo"):
        raise HTTPException(status_code=400, detail="idrac_type must be 'idrac' or 'ilo'")
    bmc = StandaloneBMC(
        name=data.name,
        description=data.description,
        idrac_hostname=data.idrac_hostname,
        idrac_port=data.idrac_port,
        idrac_username=data.idrac_username,
        idrac_password=encrypt_data(data.idrac_password),
        idrac_type=data.idrac_type,
        idrac_use_ssh=data.idrac_use_ssh,
    )
    db.add(bmc)
    db.commit()
    db.refresh(bmc)
    return bmc


@router.get("/standalone/{bmc_id}", response_model=StandaloneBMCResponse)
def get_standalone_bmc(
    bmc_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc:
        raise HTTPException(status_code=404, detail="Standalone BMC not found")
    return bmc


@router.put("/standalone/{bmc_id}", response_model=StandaloneBMCResponse)
def update_standalone_bmc(
    bmc_id: int,
    data: StandaloneBMCUpdate,
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc:
        raise HTTPException(status_code=404, detail="Standalone BMC not found")
    for field in ("name", "description", "idrac_hostname", "idrac_port", "idrac_username", "idrac_type", "is_active"):
        val = getattr(data, field, None)
        if val is not None:
            setattr(bmc, field, val)
    if data.idrac_use_ssh is not None:
        bmc.idrac_use_ssh = data.idrac_use_ssh
    if data.idrac_password:
        bmc.idrac_password = encrypt_data(data.idrac_password)
    db.commit()
    db.refresh(bmc)
    return bmc


@router.delete("/standalone/{bmc_id}")
def delete_standalone_bmc(
    bmc_id: int,
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc:
        raise HTTPException(status_code=404, detail="Standalone BMC not found")
    db.delete(bmc)
    db.commit()
    bmc_status_cache.pop(f"standalone:{bmc_id}", None)
    return {"message": "Standalone BMC deleted"}


@router.get("/standalone/{bmc_id}/test")
def test_standalone_bmc(
    bmc_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc:
        raise HTTPException(status_code=404, detail="Standalone BMC not found")
    client = _build_client_from_obj(bmc)
    try:
        success = client.test_connection()
        if success:
            return {"status": "success", "message": f"Connected to {bmc.idrac_type} successfully"}
        return {"status": "error", "message": "Connection established but Redfish response invalid"}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@router.get("/standalone/{bmc_id}/info")
def get_standalone_info(
    bmc_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc:
        raise HTTPException(status_code=404, detail="Standalone BMC not found")
    client = _build_client_from_obj(bmc)
    try:
        return client.get_system_info()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


@router.post("/standalone/{bmc_id}/power/{action}")
def standalone_power_action(
    bmc_id: int,
    action: str = Path(...),
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    valid_actions = ("on", "off", "graceful_off", "reset", "graceful_reset", "power_cycle", "pxe")
    if action not in valid_actions:
        raise HTTPException(status_code=400, detail=f"Invalid action '{action}'")
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc:
        raise HTTPException(status_code=404, detail="Standalone BMC not found")
    client = _build_client_from_obj(bmc)
    try:
        result = client.power_action(action)
        return {"status": "success", "action": action, "result": result}
    except BmcNotSupported as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


@router.get("/standalone/{bmc_id}/logs")
def get_standalone_logs(
    bmc_id: int,
    limit: int = 50,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc:
        raise HTTPException(status_code=404, detail="Standalone BMC not found")
    client = _build_client_from_obj(bmc)
    try:
        entries = client.get_event_log(limit=limit)
        return {"bmc_id": bmc_id, "entries": entries}
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


@router.get("/standalone/{bmc_id}/thermal")
def get_standalone_thermal(
    bmc_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc:
        raise HTTPException(status_code=404, detail="Standalone BMC not found")
    client = _build_client_from_obj(bmc)
    try:
        return client.get_thermal()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


@router.get("/standalone/{bmc_id}/power-usage")
def get_standalone_power_usage(
    bmc_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc:
        raise HTTPException(status_code=404, detail="Standalone BMC not found")
    client = _build_client_from_obj(bmc)
    try:
        return client.get_power_usage()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")


@router.get("/standalone/{bmc_id}/manager")
def get_standalone_manager(bmc_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc: raise HTTPException(status_code=404, detail="Standalone BMC not found")
    client = _build_client_from_obj(bmc)
    try: return client.get_manager_info()
    except Exception as e: raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")

@router.get("/standalone/{bmc_id}/network")
def get_standalone_network(bmc_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc: raise HTTPException(status_code=404, detail="Standalone BMC not found")
    client = _build_client_from_obj(bmc)
    try: return client.get_network_interfaces()
    except Exception as e: raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")

@router.patch("/standalone/{bmc_id}/network/{iface_id}")
def patch_standalone_network(bmc_id: int, iface_id: str, config: dict, current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc: raise HTTPException(status_code=404, detail="Standalone BMC not found")
    client = _build_client_from_obj(bmc)
    try: return client.patch_network_interface(iface_id, config)
    except HTTPException: raise
    except Exception as e: raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")

@router.get("/standalone/{bmc_id}/processors")
def get_standalone_processors(bmc_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc: raise HTTPException(status_code=404, detail="Standalone BMC not found")
    client = _build_client_from_obj(bmc)
    try: return client.get_processors()
    except Exception as e: raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")

@router.get("/standalone/{bmc_id}/memory")
def get_standalone_memory(bmc_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc: raise HTTPException(status_code=404, detail="Standalone BMC not found")
    client = _build_client_from_obj(bmc)
    try: return client.get_memory_modules()
    except Exception as e: raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")

@router.get("/standalone/{bmc_id}/storage")
def get_standalone_storage(bmc_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc: raise HTTPException(status_code=404, detail="Standalone BMC not found")
    client = _build_client_from_obj(bmc)
    try: return client.get_storage()
    except Exception as e: raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")

@router.get("/standalone/{bmc_id}/firmware")
def get_standalone_firmware(bmc_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc: raise HTTPException(status_code=404, detail="Standalone BMC not found")
    client = _build_client_from_obj(bmc)
    try: return client.get_firmware_inventory()
    except Exception as e: raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")

@router.get("/standalone/{bmc_id}/sensors")
def get_standalone_sensors(bmc_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Return unified IPMI-style sensor table for a standalone BMC."""
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc: raise HTTPException(status_code=404, detail="Standalone BMC not found")
    client = _build_client_from_obj(bmc)
    try: return client.get_sensors()
    except Exception as e: raise HTTPException(status_code=502, detail=f"Redfish error: {str(e)}")

@router.get("/standalone/{bmc_id}/ssh/test")
def test_standalone_ssh(bmc_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc: raise HTTPException(status_code=404, detail="Standalone BMC not found")
    ssh_host, username, password = _get_ssh_creds(bmc, "idrac_hostname")
    try:
        from app.services.ssh_hw import test_ssh
        test_ssh(ssh_host, username, password)
        return {"status": "success", "message": f"SSH connection to {ssh_host} successful"}
    except Exception as e:
        return {"status": "error", "message": str(e)}

@router.get("/standalone/{bmc_id}/ssh/hardware")
def get_standalone_ssh_hardware(bmc_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc: raise HTTPException(status_code=404, detail="Standalone BMC not found")
    ssh_host, username, password = _get_ssh_creds(bmc, "idrac_hostname")
    try:
        from app.services.ssh_hw import get_hardware_info
        return get_hardware_info(ssh_host, username, password)
    except Exception as e: raise HTTPException(status_code=502, detail=f"SSH error: {str(e)}")

@router.get("/standalone/{bmc_id}/ssh/network")
def get_standalone_ssh_network(bmc_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc: raise HTTPException(status_code=404, detail="Standalone BMC not found")
    ssh_host, username, password = _get_ssh_creds(bmc, "idrac_hostname")
    try:
        from app.services.ssh_hw import get_network_info
        return get_network_info(ssh_host, username, password)
    except Exception as e: raise HTTPException(status_code=502, detail=f"SSH error: {str(e)}")

@router.get("/standalone/{bmc_id}/ssh/firmware")
def get_standalone_ssh_firmware(bmc_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc: raise HTTPException(status_code=404, detail="Standalone BMC not found")
    ssh_host, username, password = _get_ssh_creds(bmc, "idrac_hostname")
    try:
        from app.services.ssh_hw import get_firmware_info
        return get_firmware_info(ssh_host, username, password)
    except Exception as e: raise HTTPException(status_code=502, detail=f"SSH error: {str(e)}")

@router.get("/standalone/{bmc_id}/ssh/logs")
def get_standalone_ssh_logs(bmc_id: int, limit: int = 100, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    bmc = db.query(StandaloneBMC).filter(StandaloneBMC.id == bmc_id).first()
    if not bmc: raise HTTPException(status_code=404, detail="Standalone BMC not found")
    ssh_host, username, password = _get_ssh_creds(bmc, "idrac_hostname")
    try:
        from app.services.ssh_hw import get_log_entries
        return get_log_entries(ssh_host, username, password, limit=limit)
    except Exception as e: raise HTTPException(status_code=502, detail=f"SSH error: {str(e)}")

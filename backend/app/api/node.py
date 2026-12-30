"""Node-level Proxmox management: status, RRD charts, tasks, storage content, network"""
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Body, Request
from sqlalchemy.orm import Session
from pydantic import BaseModel, Field, field_validator
from typing import Optional, List, Any, Dict
from app.core.database import get_db
from app.core.logsafe import log_safe
from app.core.errors import InvalidInput, error_brief
from app.core.errors import api_error, error_message
from app.models import ProxmoxHost
from app.core import guest_options
from app.core.guest_options import check_options
from app.api.auth import ensure_host_access, get_current_user, require_operator, require_admin
from app.services.proxmox import ProxmoxService
from app.services.task_tracker import task_tracker
from app.core.cache import pve_cache
import io
import logging
import re
import time as _time

logger = logging.getLogger(__name__)
router = APIRouter()

# ── Disk I/O rate tracking (backend-side, survives between requests) ──────────
_disk_io_prev: dict = {}   # host_id -> {vmKey: {read, write, time}}
_disk_io_rates: dict = {}  # host_id -> [{node, read, write}]  (last good result)


# ── Validated create request models ──────────────────────────────────────────

_VM_NAME_RE = re.compile(r'^[a-zA-Z0-9]([a-zA-Z0-9\-\.]*[a-zA-Z0-9])?\Z')
_HOSTNAME_RE = re.compile(r'^[a-zA-Z0-9]([a-zA-Z0-9\-]*[a-zA-Z0-9])?\Z')


class VMCreateRequest(BaseModel):
    """Strict validation model for QEMU VM creation parameters."""
    vmid: int = Field(..., ge=100, le=999999999, description="VM ID (100-999999999)")
    name: str = Field(..., min_length=1, max_length=63)
    memory: int = Field(..., ge=512, le=4194304, description="Memory in MB (512 MB – 4 TB)")
    cores: int = Field(..., ge=1, le=512)
    sockets: int = Field(1, ge=1, le=16)

    @field_validator('name')

    @classmethod
    def name_valid(cls, v):
        v = v.strip()
        if ' ' in v:
            raise ValueError('VM name cannot contain spaces')
        if not _VM_NAME_RE.match(v):
            raise ValueError(
                'VM name must start and end with alphanumeric characters '
                'and contain only letters, numbers, hyphens, or dots'
            )
        return v


class LXCCreateRequest(BaseModel):
    """Strict validation model for LXC container creation parameters."""
    vmid: int = Field(..., ge=100, le=999999999, description="CT ID (100-999999999)")
    hostname: str = Field(..., min_length=1, max_length=63)
    memory: int = Field(..., ge=64, le=4194304, description="Memory in MB (64 MB – 4 TB)")
    cores: int = Field(..., ge=1, le=512)
    password: str = Field(..., min_length=8, description="Root password (min 8 chars)")

    @field_validator('hostname')

    @classmethod
    def hostname_valid(cls, v):
        v = v.strip()
        if ' ' in v:
            raise ValueError('Hostname cannot contain spaces')
        if not _HOSTNAME_RE.match(v):
            raise ValueError(
                'Hostname must start and end with alphanumeric characters '
                'and contain only letters, numbers, or hyphens'
            )
        return v

    @field_validator('password')

    @classmethod
    def password_not_trivial(cls, v):
        if len(v) < 8:
            raise ValueError('Password must be at least 8 characters')
        return v


def _get_host(host_id: int, db: Session) -> ProxmoxHost:
    host = db.query(ProxmoxHost).filter(ProxmoxHost.id == host_id, ProxmoxHost.is_active == True).first()
    if not host:
        raise HTTPException(status_code=404, detail="Proxmox host not found")
    return host


def _pve(host: ProxmoxHost):
    return ProxmoxService(host).proxmox


# Connection-error fragments raised by proxmoxer when a node is offline
# (host powered off, NIC down, etc). When matched, we surface an empty
# result rather than a 500 — the dashboard polls every node and a single
# powered-off box should not break the request.
_OFFLINE_FRAGMENTS = (
    "no route to host",
    "connection refused",
    "timed out",
    "name or service not known",
    "unreachable",
    "network is unreachable",
)


def _is_offline_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(s in msg for s in _OFFLINE_FRAGMENTS)


# ── Field-level validation helpers ────────────────────────────────────────────

def _validate_vm_create_fields(data: dict) -> None:
    """Validate core VM creation fields. Raises ValueError with a descriptive message."""
    errors = []

    vmid = data.get("vmid")
    if vmid is not None:
        try:
            vmid = int(vmid)
        except (TypeError, ValueError):
            errors.append("vmid must be an integer")
        else:
            if vmid < 100 or vmid > 999999999:
                errors.append("vmid must be between 100 and 999999999")

    name = data.get("name")
    if name is not None:
        name = str(name).strip()
        if not name:
            errors.append("name cannot be empty")
        elif len(name) > 63:
            errors.append("name must be 63 characters or fewer")
        elif ' ' in name:
            errors.append("name cannot contain spaces")
        elif not _VM_NAME_RE.match(name):
            errors.append(
                "name must start and end with alphanumeric characters and "
                "contain only letters, numbers, hyphens, or dots"
            )

    memory = data.get("memory")
    if memory is not None:
        try:
            memory = int(memory)
        except (TypeError, ValueError):
            errors.append("memory must be an integer (MB)")
        else:
            if memory < 512:
                errors.append("memory must be at least 512 MB")
            elif memory > 4194304:
                errors.append("memory must be at most 4194304 MB (4 TB)")

    cores = data.get("cores")
    if cores is not None:
        try:
            cores = int(cores)
        except (TypeError, ValueError):
            errors.append("cores must be an integer")
        else:
            if cores < 1 or cores > 512:
                errors.append("cores must be between 1 and 512")

    sockets = data.get("sockets")
    if sockets is not None:
        try:
            sockets = int(sockets)
        except (TypeError, ValueError):
            errors.append("sockets must be an integer")
        else:
            if sockets < 1 or sockets > 16:
                errors.append("sockets must be between 1 and 16")

    if errors:
        raise InvalidInput("; ".join(errors))


def _validate_lxc_create_fields(data: dict) -> None:
    """Validate core LXC container creation fields. Raises ValueError with a descriptive message."""
    errors = []

    vmid = data.get("vmid")
    if vmid is not None:
        try:
            vmid = int(vmid)
        except (TypeError, ValueError):
            errors.append("vmid must be an integer")
        else:
            if vmid < 100 or vmid > 999999999:
                errors.append("vmid must be between 100 and 999999999")

    hostname = data.get("hostname")
    if hostname is not None:
        hostname = str(hostname).strip()
        if not hostname:
            errors.append("hostname cannot be empty")
        elif len(hostname) > 63:
            errors.append("hostname must be 63 characters or fewer")
        elif ' ' in hostname:
            errors.append("hostname cannot contain spaces")
        elif not _HOSTNAME_RE.match(hostname):
            errors.append(
                "hostname must start and end with alphanumeric characters "
                "and contain only letters, numbers, or hyphens"
            )

    memory = data.get("memory")
    if memory is not None:
        try:
            memory = int(memory)
        except (TypeError, ValueError):
            errors.append("memory must be an integer (MB)")
        else:
            if memory < 64:
                errors.append("memory must be at least 64 MB")
            elif memory > 4194304:
                errors.append("memory must be at most 4194304 MB (4 TB)")

    cores = data.get("cores")
    if cores is not None:
        try:
            cores = int(cores)
        except (TypeError, ValueError):
            errors.append("cores must be an integer")
        else:
            if cores < 1 or cores > 512:
                errors.append("cores must be between 1 and 512")

    password = data.get("password")
    if password is not None:
        if len(str(password)) < 8:
            errors.append("password must be at least 8 characters")

    if errors:
        raise InvalidInput("; ".join(errors))


# ── Cluster-level ─────────────────────────────────────────────────────────────

@router.get("/{host_id}/cluster/status")
def cluster_status(host_id: int, db: Session = Depends(get_db),
                   current_user=Depends(get_current_user)):
    host = _get_host(host_id, db)
    cache_key = f"pve:{host_id}:cluster/status"
    cached = pve_cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        result = _pve(host).cluster.status.get()
        pve_cache.set(cache_key, result, ttl=30)
        return result
    except Exception as e:
        raise api_error(500, 'Request failed: cluster status', e)


@router.get("/{host_id}/cluster/resources")
def cluster_resources(host_id: int, type: Optional[str] = None, nocache: bool = False,
                      db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    host = _get_host(host_id, db)
    cache_key = f"pve:{host_id}:cluster/resources:{type or ''}"
    if not nocache:
        cached = pve_cache.get(cache_key)
        if cached is not None:
            return cached
    try:
        # Proxmox /cluster/resources only accepts type=vm|storage|node|sdn.
        # LXC containers are returned as type=vm at the API level but have
        # item["type"]=="lxc". Map "lxc"/"qemu" → "vm" then post-filter.
        filter_subtype = None
        pve_type = type
        if type in ("lxc", "qemu"):
            filter_subtype = type
            pve_type = "vm"
        params = {}
        if pve_type:
            params["type"] = pve_type
        result = _pve(host).cluster.resources.get(**params)
        if filter_subtype:
            result = [r for r in result if r.get("type") == filter_subtype]
        pve_cache.set(cache_key, result, ttl=15)
        return result
    except Exception as e:
        raise api_error(500, 'Request failed: cluster resources', e)


@router.get("/{host_id}/disk-io-rates")
def get_disk_io_rates(host_id: int, db: Session = Depends(get_db),
                      current_user=Depends(get_current_user)):
    """Return per-node disk I/O rates (B/s) computed from VM counter deltas.
    First call primes the state and returns the last cached result (or []).
    Subsequent calls return live rates. State persists for the backend lifetime."""
    host = _get_host(host_id, db)
    try:
        resources = _pve(host).cluster.resources.get()
    except Exception:
        # Return last known good rates rather than an error
        return _disk_io_rates.get(host_id, [])

    now = _time.time()
    prev = _disk_io_prev.get(host_id, {})
    next_prev = {}
    node_agg: dict = {}

    vms = [r for r in resources
           if r.get("type") in ("qemu", "lxc") and r.get("status") == "running"]

    for vm in vms:
        vm_key = f"{vm.get('node', '')}::{vm.get('vmid', '')}"
        node = vm.get("node", "unknown")
        read_bytes = vm.get("diskread") or 0
        write_bytes = vm.get("diskwrite") or 0

        if vm_key in prev:
            elapsed = now - prev[vm_key]["time"]
            if elapsed > 0.5:
                r_rate = max(0.0, (read_bytes  - prev[vm_key]["read"]))  / elapsed
                w_rate = max(0.0, (write_bytes - prev[vm_key]["write"])) / elapsed
                if node not in node_agg:
                    node_agg[node] = {"node": node, "read": 0.0, "write": 0.0}
                node_agg[node]["read"]  += r_rate
                node_agg[node]["write"] += w_rate

        next_prev[vm_key] = {"read": read_bytes, "write": write_bytes, "time": now}

    _disk_io_prev[host_id] = next_prev

    rates = sorted(node_agg.values(), key=lambda x: x["node"])
    if rates:
        _disk_io_rates[host_id] = rates  # cache last good result
        return rates

    # No rates yet (first call) — return last cached if available
    return _disk_io_rates.get(host_id, [])


@router.get("/{host_id}/cluster/nextid")
def next_vmid(host_id: int, db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    host = _get_host(host_id, db)
    try:
        return {"vmid": int(_pve(host).cluster.nextid.get())}
    except Exception as e:
        raise api_error(500, 'Request failed: next vmid', e)


@router.get("/{host_id}/cluster/options")
def cluster_options(host_id: int, db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    host = _get_host(host_id, db)
    try:
        return _pve(host).cluster.options.get()
    except Exception as e:
        raise api_error(500, 'Request failed: cluster options', e)


# ── Datacenter firewall ───────────────────────────────────────────────────────

@router.get("/{host_id}/cluster/firewall/rules")
def dc_firewall_rules(host_id: int, db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    host = _get_host(host_id, db)
    try:
        return _pve(host).cluster.firewall.rules.get()
    except Exception as e:
        raise api_error(500, 'Request failed: dc firewall rules', e)


@router.post("/{host_id}/cluster/firewall/rules")
def add_dc_firewall_rule(host_id: int, rule: dict, db: Session = Depends(get_db),
                         current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).cluster.firewall.rules.post(**rule)
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not add dc firewall rule', e)


@router.delete("/{host_id}/cluster/firewall/rules/{pos}")
def delete_dc_firewall_rule(host_id: int, pos: int, db: Session = Depends(get_db),
                            current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).cluster.firewall.rules(pos).delete()
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not delete dc firewall rule', e)


# ── HA (native proxmoxer, replaces SSH) ──────────────────────────────────────

@router.get("/{host_id}/cluster/ha/resources")
def ha_resources(host_id: int, db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    host = _get_host(host_id, db)
    try:
        return _pve(host).cluster.ha.resources.get()
    except Exception as e:
        raise api_error(500, 'Request failed: ha resources', e)


@router.post("/{host_id}/cluster/ha/resources")
def add_ha_resource(host_id: int, resource: dict, db: Session = Depends(get_db),
                    current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).cluster.ha.resources.post(**resource)
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not add ha resource', e)


@router.put("/{host_id}/cluster/ha/resources/{sid}")
def update_ha_resource(host_id: int, sid: str, data: dict = {}, db: Session = Depends(get_db),
                       current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).cluster.ha.resources(sid).put(**data)
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not update ha resource', e)


@router.delete("/{host_id}/cluster/ha/resources/{sid}")
def remove_ha_resource(host_id: int, sid: str, db: Session = Depends(get_db),
                       current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).cluster.ha.resources(sid).delete()
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not remove ha resource', e)


# ── HA rules (Proxmox VE 9+; they replace HA groups) ──────────────────────────

_RULE_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{1,63}\Z")
_HA_SID = re.compile(r"^(vm|ct):\d{2,9}\Z")
_NODE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,62}\Z")


class HaRuleNode(BaseModel):
    node: str
    priority: Optional[int] = Field(None, ge=0, le=1000)


class HaRuleRequest(BaseModel):
    rule: Optional[str] = None          # required on create, taken from the URL on update
    type: str                           # node-affinity | resource-affinity
    resources: List[str]
    nodes: List[HaRuleNode] = []        # node-affinity only
    strict: bool = False                # node-affinity only
    affinity: str = "positive"          # resource-affinity: positive = together, negative = apart
    comment: str = ""
    disable: bool = False

    @field_validator("type")

    @classmethod
    def _type(cls, v):
        if v not in ("node-affinity", "resource-affinity"):
            raise ValueError("type must be node-affinity or resource-affinity")
        return v

    @field_validator("resources")

    @classmethod
    def _resources(cls, v):
        v = [r.strip() for r in v if r.strip()]
        bad = [r for r in v if not _HA_SID.match(r)]
        if bad:
            raise ValueError(f"not an HA resource id (vm:<id> or ct:<id>): {', '.join(bad)}")
        if not v:
            raise ValueError("pick at least one HA resource")
        return sorted(set(v), key=v.index)

    @field_validator("affinity")

    @classmethod
    def _affinity(cls, v):
        if v not in ("positive", "negative"):
            raise ValueError("affinity must be positive or negative")
        return v

    @field_validator("comment")

    @classmethod
    def _comment(cls, v):
        if "\n" in v or len(v) > 4096:
            raise ValueError("comment must be a single line")
        return v


def _rule_params(body: HaRuleRequest) -> dict:
    params = {"type": body.type, "resources": ",".join(body.resources), "disable": int(body.disable)}
    if body.type == "node-affinity":
        if not body.nodes:
            raise HTTPException(status_code=422, detail="A node-affinity rule needs at least one node")
        bad = [n.node for n in body.nodes if not _NODE_NAME.match(n.node)]
        if bad:
            raise HTTPException(status_code=422, detail=f"Invalid node name: {', '.join(bad)}")
        params["nodes"] = ",".join(n.node if n.priority is None else f"{n.node}:{n.priority}" for n in body.nodes)
        params["strict"] = int(body.strict)
    else:
        if len(body.resources) < 2:
            raise HTTPException(status_code=422, detail="A resource-affinity rule needs at least two HA resources")
        params["affinity"] = body.affinity
    if body.comment:
        params["comment"] = body.comment
    return params


def _pve_error(e: Exception) -> HTTPException:
    text = str(e)
    return HTTPException(status_code=400 if "400" in text[:20] or "Parameter verification" in text else 500,
                         detail=text)


@router.get("/{host_id}/cluster/ha/rules")
def ha_rules(host_id: int, db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    """HA rules, and whether this cluster has them (Proxmox VE 9+; older versions use groups)."""
    host = _get_host(host_id, db)
    pve = _pve(host)
    try:
        version = str((pve.version.get() or {}).get("version", ""))
    except Exception:
        version = ""
    major = int(re.match(r"\d+", version).group()) if re.match(r"\d+", version) else None
    if major is not None and major < 9:
        return {"supported": False, "pve_version": version, "rules": []}
    try:
        rules = pve.cluster.ha.rules.get() or []
    except Exception as e:
        if major is None:
            return {"supported": False, "pve_version": version, "rules": []}
        raise api_error(500, 'Request failed: ha rules', e)
    return {"supported": True, "pve_version": version, "rules": rules}


@router.post("/{host_id}/cluster/ha/rules")
def create_ha_rule(host_id: int, body: HaRuleRequest, db: Session = Depends(get_db),
                   current_user=Depends(require_admin)):
    if not body.rule or not _RULE_ID.match(body.rule):
        raise HTTPException(status_code=422, detail="Rule ID must start with a letter and use only letters, "
                                                    "digits, '-' and '_' (2-64 characters)")
    host = _get_host(host_id, db)
    try:
        _pve(host).cluster.ha.rules.post(rule=body.rule, **_rule_params(body))
    except HTTPException:
        raise
    except Exception as e:
        raise _pve_error(e)
    return {"success": True, "rule": body.rule}


@router.put("/{host_id}/cluster/ha/rules/{rule}")
def update_ha_rule(host_id: int, rule: str, body: HaRuleRequest, db: Session = Depends(get_db),
                   current_user=Depends(require_admin)):
    if not _RULE_ID.match(rule):
        raise HTTPException(status_code=422, detail="Invalid rule ID")
    host = _get_host(host_id, db)
    params = _rule_params(body)
    if not body.comment:
        params["delete"] = "comment"
    try:
        _pve(host).cluster.ha.rules(rule).put(**params)
    except HTTPException:
        raise
    except Exception as e:
        raise _pve_error(e)
    return {"success": True, "rule": rule}


@router.delete("/{host_id}/cluster/ha/rules/{rule}")
def delete_ha_rule(host_id: int, rule: str, db: Session = Depends(get_db), current_user=Depends(require_admin)):
    if not _RULE_ID.match(rule):
        raise HTTPException(status_code=422, detail="Invalid rule ID")
    host = _get_host(host_id, db)
    try:
        _pve(host).cluster.ha.rules(rule).delete()
    except Exception as e:
        raise _pve_error(e)
    return {"success": True}


@router.get("/{host_id}/cluster/ha/groups")
def ha_groups(host_id: int, db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    host = _get_host(host_id, db)
    try:
        return _pve(host).cluster.ha.groups.get()
    except Exception:
        return []


@router.post("/{host_id}/cluster/ha/groups")
def create_ha_group(host_id: int, data: dict = {}, db: Session = Depends(get_db),
                    current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).cluster.ha.groups.post(**data)
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not create ha group', e)


@router.put("/{host_id}/cluster/ha/groups/{groupid}")
def update_ha_group(host_id: int, groupid: str, data: dict = {}, db: Session = Depends(get_db),
                    current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).cluster.ha.groups(groupid).put(**data)
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not update ha group', e)


@router.delete("/{host_id}/cluster/ha/groups/{groupid}")
def delete_ha_group(host_id: int, groupid: str, db: Session = Depends(get_db),
                    current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).cluster.ha.groups(groupid).delete()
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not delete ha group', e)


@router.get("/{host_id}/cluster/ha/status")
def ha_status(host_id: int, db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    """Flatten PVE's /cluster/ha/status/manager_status wrapper so the UI gets
    master_node / node_status at the top level (the PVE API returns them nested
    under a `manager_status` key alongside `quorum` and `lrm_status`)."""
    host = _get_host(host_id, db)
    try:
        wrapper = _pve(host).cluster.ha.status.manager_status.get() or {}
        inner = wrapper.get("manager_status") or {}
        quorum = wrapper.get("quorum") or {}
        node_status = inner.get("node_status") or {}
        online = sum(1 for s in node_status.values() if s == "online")
        # PVE reports per-node state but no single manager state, so derive one
        # the same way /api/v1/ha/status does. The UI reads `status` (and keys
        # off `type`) to render the "HA Manager" badge and the event timeline;
        # without them the badge stayed empty on a perfectly healthy cluster.
        if inner.get("master_node") and online > 0:
            manager_state = "active"
        elif online > 0:
            manager_state = "no-master"
        else:
            manager_state = "inactive"
        return {
            "type": "manager",
            "status": manager_state,
            "master_node": inner.get("master_node"),
            "node_status": node_status,
            "service_status": inner.get("service_status") or {},
            "timestamp": inner.get("timestamp"),
            "quorum": quorum,
            "quorate": str(quorum.get("quorate", "")) == "1",
            "nodes_online": online,
            "nodes_total": len(node_status),
            "lrm_status": wrapper.get("lrm_status") or {},
        }
    except Exception as e:
        raise api_error(500, 'Request failed: ha status', e)


_HA_SERVICES = ("pve-ha-crm", "pve-ha-lrm")


def _ha_service_states(pve):
    nodes = []
    for res in pve.cluster.resources.get(type="node"):
        entry = {"node": res["node"], "online": res.get("status") == "online"}
        for svc in _HA_SERVICES:
            state = "unknown"
            if entry["online"]:
                try:
                    state = pve.nodes(res["node"]).services(svc).state.get().get("state") or "unknown"
                except Exception:
                    state = "unknown"
            entry[svc.replace("pve-ha-", "")] = state
        nodes.append(entry)
    nodes.sort(key=lambda n: n["node"])
    return nodes


@router.get("/{host_id}/cluster/ha/services")
def ha_services(host_id: int, db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    """State of the HA services (pve-ha-crm, pve-ha-lrm) on every node.

    Proxmox HA has no cluster-wide on/off switch: both services run on every node, and a
    guest is protected by being an HA resource. "Running everywhere" is what HA needs."""
    host = _get_host(host_id, db)
    try:
        nodes = _ha_service_states(_pve(host))
    except Exception as e:
        raise api_error(500, 'Request failed: ha services', e)
    online = [n for n in nodes if n["online"]]
    running = [n for n in online if n["crm"] == "running" and n["lrm"] == "running"]
    return {"nodes": nodes, "online": len(online), "running": len(running),
            "all_running": bool(online) and len(running) == len(online)}


@router.post("/{host_id}/cluster/ha/services/start")
def start_ha_services(host_id: int, db: Session = Depends(get_db), current_user=Depends(require_admin)):
    """Start pve-ha-crm and pve-ha-lrm on every online node where they are not running."""
    host = _get_host(host_id, db)
    pve = _pve(host)
    try:
        status = pve.cluster.status.get()
    except Exception as e:
        raise api_error(500, 'Could not start ha services', e)
    cluster = next((x for x in status if x.get("type") == "cluster"), None)
    if not cluster:
        raise HTTPException(status_code=400, detail="This host is not part of a cluster; HA needs a Proxmox cluster.")
    if not cluster.get("quorate"):
        raise HTTPException(status_code=400, detail="The cluster is not quorate; HA services cannot be started safely.")
    started, failed = [], []
    for n in _ha_service_states(pve):
        if not n["online"]:
            continue
        for svc in _HA_SERVICES:
            if n[svc.replace("pve-ha-", "")] == "running":
                continue
            try:
                upid = pve.nodes(n["node"]).services(svc).start.post()
                task_tracker.register(upid, host_id, n["node"], f"Start {svc} on {n['node']}",
                                      user_id=getattr(current_user, "id", None))
                started.append(f"{svc} on {n['node']}")
            except Exception as e:
                failed.append(f"{svc} on {n['node']}: {error_brief(e)}")
    if failed:
        raise HTTPException(status_code=500, detail="Could not start " + "; ".join(failed))
    return {"started": started,
            "message": "Started " + ", ".join(started) if started else "HA services were already running on every online node"}


# ── Access management ─────────────────────────────────────────────────────────

@router.get("/{host_id}/access/users")
def list_pve_users(host_id: int, db: Session = Depends(get_db), current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        return _pve(host).access.users.get()
    except Exception as e:
        raise api_error(500, 'Could not list pve users', e)


@router.post("/{host_id}/access/users")
def create_pve_user(host_id: int, user: dict, db: Session = Depends(get_db),
                    current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).access.users.post(**user)
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not create pve user', e)


@router.put("/{host_id}/access/users/{userid}")
def update_pve_user(host_id: int, userid: str, user: dict, db: Session = Depends(get_db),
                    current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).access.users(userid).put(**user)
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not update pve user', e)


@router.delete("/{host_id}/access/users/{userid}")
def delete_pve_user(host_id: int, userid: str, db: Session = Depends(get_db),
                    current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).access.users(userid).delete()
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not delete pve user', e)


@router.get("/{host_id}/access/users/{userid}/tokens")
def list_user_tokens(host_id: int, userid: str, db: Session = Depends(get_db),
                     current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        return _pve(host).access.users(userid).token.get()
    except Exception as e:
        raise api_error(500, 'Could not list user tokens', e)


@router.post("/{host_id}/access/users/{userid}/tokens/{tokenid}")
def create_user_token(host_id: int, userid: str, tokenid: str, token: dict = {},
                      db: Session = Depends(get_db), current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        result = _pve(host).access.users(userid).token(tokenid).post(**token)
        return result
    except Exception as e:
        raise api_error(500, 'Could not create user token', e)


@router.delete("/{host_id}/access/users/{userid}/tokens/{tokenid}")
def delete_user_token(host_id: int, userid: str, tokenid: str, db: Session = Depends(get_db),
                      current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).access.users(userid).token(tokenid).delete()
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not delete user token', e)


@router.get("/{host_id}/access/roles")
def list_roles(host_id: int, db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    host = _get_host(host_id, db)
    try:
        return _pve(host).access.roles.get()
    except Exception as e:
        raise api_error(500, 'Could not list roles', e)


@router.post("/{host_id}/access/roles")
def create_role(host_id: int, data: dict, db: Session = Depends(get_db),
                current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).access.roles.post(**data)
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not create role', e)


@router.put("/{host_id}/access/roles/{roleid}")
def update_role(host_id: int, roleid: str, data: dict, db: Session = Depends(get_db),
                current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).access.roles(roleid).put(**data)
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not update role', e)


@router.delete("/{host_id}/access/roles/{roleid}")
def delete_role(host_id: int, roleid: str, db: Session = Depends(get_db),
                current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).access.roles(roleid).delete()
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not delete role', e)


@router.get("/{host_id}/access/acl")
def get_acl(host_id: int, db: Session = Depends(get_db), current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        return _pve(host).access.acl.get()
    except Exception as e:
        raise api_error(500, 'Could not get acl', e)


@router.put("/{host_id}/access/acl")
def update_acl(host_id: int, acl: dict, db: Session = Depends(get_db),
               current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).access.acl.put(**acl)
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not update acl', e)


# ── Access groups ─────────────────────────────────────────────────────────────

@router.get("/{host_id}/access/groups")
def list_groups(host_id: int, db: Session = Depends(get_db), current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        return _pve(host).access.groups.get()
    except Exception as e:
        raise api_error(500, 'Could not list groups', e)


@router.post("/{host_id}/access/groups")
def create_group(host_id: int, data: dict, db: Session = Depends(get_db),
                 current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).access.groups.post(**data)
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not create group', e)


@router.put("/{host_id}/access/groups/{groupid}")
def update_group(host_id: int, groupid: str, data: dict, db: Session = Depends(get_db),
                 current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).access.groups(groupid).put(**data)
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not update group', e)


@router.delete("/{host_id}/access/groups/{groupid}")
def delete_group(host_id: int, groupid: str, db: Session = Depends(get_db),
                 current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).access.groups(groupid).delete()
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not delete group', e)


# ── Resource pools ────────────────────────────────────────────────────────────

@router.get("/{host_id}/pools")
def list_pools(host_id: int, db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    host = _get_host(host_id, db)
    try:
        return _pve(host).pools.get()
    except Exception as e:
        raise api_error(500, 'Could not list pools', e)


@router.get("/{host_id}/pools/{poolid}")
def get_pool(host_id: int, poolid: str, db: Session = Depends(get_db),
             current_user=Depends(get_current_user)):
    host = _get_host(host_id, db)
    try:
        return _pve(host).pools(poolid).get()
    except Exception as e:
        raise api_error(500, 'Could not get pool', e)


@router.post("/{host_id}/pools")
def create_pool(host_id: int, pool: dict, db: Session = Depends(get_db),
                current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).pools.post(**pool)
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not create pool', e)


@router.put("/{host_id}/pools/{poolid}")
def update_pool(host_id: int, poolid: str, pool: dict, db: Session = Depends(get_db),
                current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).pools(poolid).put(**pool)
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not update pool', e)


@router.delete("/{host_id}/pools/{poolid}")
def delete_pool(host_id: int, poolid: str, db: Session = Depends(get_db),
                current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).pools(poolid).delete()
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not delete pool', e)


# ── Node status & RRD ─────────────────────────────────────────────────────────

@router.get("/{host_id}/nodes/{node}/status")
def node_status(host_id: int, node: str, db: Session = Depends(get_db),
                current_user=Depends(get_current_user)):
    host = _get_host(host_id, db)
    cache_key = f"pve:{host_id}:nodes/{node}/status"
    cached = pve_cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        result = _pve(host).nodes(node).status.get()
        pve_cache.set(cache_key, result, ttl=20)
        return result
    except Exception as e:
        if _is_offline_error(e):
            return {"status": "offline", "error": error_message('Request failed: node status', e)}
        raise api_error(500, 'Request failed: node status', e)


@router.get("/{host_id}/nodes/{node}/rrddata")
def node_rrddata(host_id: int, node: str, timeframe: str = "hour", cf: str = "AVERAGE",
                 db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    host = _get_host(host_id, db)
    cache_key = f"pve:{host_id}:nodes/{node}/rrddata:{timeframe}:{cf}"
    cached = pve_cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        result = _pve(host).nodes(node).rrddata.get(timeframe=timeframe, cf=cf)
        pve_cache.set(cache_key, result, ttl=60)
        return result
    except Exception as e:
        raise api_error(500, 'Request failed: node rrddata', e)


@router.get("/{host_id}/nodes/{node}/vms")
def node_vms(host_id: int, node: str, db: Session = Depends(get_db),
             current_user=Depends(get_current_user)):
    """List all VMs on a specific node."""
    host = _get_host(host_id, db)
    cache_key = f"pve:{host_id}:nodes/{node}/vms"
    cached = pve_cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        vms = _pve(host).nodes(node).qemu.get()
        cts = []
        try:
            cts = _pve(host).nodes(node).lxc.get()
            for c in cts:
                c["type"] = "lxc"
        except Exception:
            pass
        for v in vms:
            v["type"] = "qemu"
        result = {"vms": vms, "containers": cts}
        pve_cache.set(cache_key, result, ttl=15)
        return result
    except Exception as e:
        if _is_offline_error(e):
            return {"vms": [], "containers": [], "offline": True}
        raise api_error(500, 'Request failed: node vms', e)


# ── Tasks ─────────────────────────────────────────────────────────────────────

@router.get("/{host_id}/nodes/{node}/tasks")
def node_tasks(host_id: int, node: str, limit: int = 50, start: int = 0,
               vmid: Optional[int] = None, typefilter: Optional[str] = None,
               db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    host = _get_host(host_id, db)
    params: Dict[str, Any] = {"limit": limit, "start": start}
    if vmid:
        params["vmid"] = vmid
    if typefilter:
        params["typefilter"] = typefilter
    try:
        return _pve(host).nodes(node).tasks.get(**params)
    except Exception as e:
        if _is_offline_error(e):
            logger.debug('node_tasks: %s/%s offline (%s) — returning empty list', log_safe(host_id), log_safe(node), log_safe(e))
            return []
        raise api_error(500, 'Request failed: node tasks', e)


@router.get("/{host_id}/nodes/{node}/tasks/{upid}/status")
def task_status(host_id: int, node: str, upid: str, db: Session = Depends(get_db),
                current_user=Depends(get_current_user)):
    host = _get_host(host_id, db)
    from app.services import host_upgrade
    if host_upgrade.is_job_id(upid):   # an apt upgrade run by depl0y over SSH, not a Proxmox task
        job = host_upgrade.find_job(upid, host_id=host_id, node=node)
        if not job:
            raise HTTPException(status_code=404, detail="Update job not found")
        return host_upgrade.job_task_status(job)
    try:
        return _pve(host).nodes(node).tasks(upid).status.get()
    except Exception as e:
        raise api_error(500, 'Request failed: task status', e)


@router.get("/{host_id}/nodes/{node}/tasks/{upid}/log")
def task_log(host_id: int, node: str, upid: str, start: int = 0, limit: int = 500,
             db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    host = _get_host(host_id, db)
    from app.services import host_upgrade
    if host_upgrade.is_job_id(upid):   # an apt upgrade run by depl0y over SSH, not a Proxmox task
        job = host_upgrade.find_job(upid, host_id=host_id, node=node)
        if not job:
            raise HTTPException(status_code=404, detail="Update job not found")
        return {"lines": [ln["t"] for ln in host_upgrade.job_task_log(job, start, limit)]}
    try:
        lines = _pve(host).nodes(node).tasks(upid).log.get(start=start, limit=limit)
        return {"lines": [l.get("t", "") for l in lines]}
    except Exception as e:
        raise api_error(500, 'Request failed: task log', e)


@router.delete("/{host_id}/nodes/{node}/tasks/{upid}")
def stop_task(host_id: int, node: str, upid: str, db: Session = Depends(get_db),
              current_user=Depends(require_operator)):
    host = _get_host(host_id, db)
    try:
        _pve(host).nodes(node).tasks(upid).delete()
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not stop task', e)


# ── Storage content ───────────────────────────────────────────────────────────

# proxmoxer joins path parts unescaped and requests collapses "..", so a ".."
# in a node, storage, volume or file name would retarget the call to another
# Proxmox API path. Refuse those before anything is sent.
_UPLOAD_CONTENT = ("iso", "vztmpl", "import")


def _check_segment(value: str, what: str) -> None:
    if value in ("", ".", "..") or "/" in value or "\\" in value or any(ord(c) < 32 for c in value):
        raise HTTPException(status_code=422, detail=f"Invalid {what}")


def _check_volid(volid: str) -> None:
    if any(part in ("", ".", "..") for part in volid.split("/")) or any(ord(c) < 32 for c in volid):
        raise HTTPException(status_code=422, detail="Invalid volume ID")


@router.get("/{host_id}/nodes/{node}/storage")
def node_storage(host_id: int, node: str, db: Session = Depends(get_db),
                 current_user=Depends(get_current_user)):
    host = _get_host(host_id, db)
    cache_key = f"pve:{host_id}:nodes/{node}/storage"
    cached = pve_cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        result = _pve(host).nodes(node).storage.get(enabled=1)
        pve_cache.set(cache_key, result, ttl=60)
        return result
    except Exception as e:
        raise api_error(500, 'Request failed: node storage', e)


@router.get("/{host_id}/nodes/{node}/storage/{storage}/content")
def storage_content(host_id: int, node: str, storage: str, content: Optional[str] = None,
                    db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    _check_segment(node, "node name")
    _check_segment(storage, "storage name")
    host = _get_host(host_id, db)
    params: Dict[str, Any] = {}
    if content:
        params["content"] = content
    try:
        return _pve(host).nodes(node).storage(storage).content.get(**params)
    except Exception as e:
        # Storage may not be accessible on this node (e.g. local storage on another node)
        err = str(e).lower()
        if any(k in err for k in ("not found", "does not exist", "storage", "permission", "500")):
            return []
        raise api_error(500, 'Request failed: storage content', e)


@router.delete("/{host_id}/nodes/{node}/storage/{storage}/content/{volid:path}")
def delete_storage_volume(host_id: int, node: str, storage: str, volid: str,
                          db: Session = Depends(get_db), current_user=Depends(require_admin)):
    _check_segment(node, "node name")
    _check_segment(storage, "storage name")
    _check_volid(volid)
    host = _get_host(host_id, db)
    try:
        _pve(host).nodes(node).storage(storage).content(volid).delete()
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not delete storage volume', e)


# ── Network management ────────────────────────────────────────────────────────

@router.get("/{host_id}/nodes/{node}/network")
def node_network(host_id: int, node: str, db: Session = Depends(get_db),
                 current_user=Depends(get_current_user)):
    """All network interfaces on a node (all types)."""
    host = _get_host(host_id, db)
    cache_key = f"pve:{host_id}:nodes/{node}/network"
    cached = pve_cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        result = _pve(host).nodes(node).network.get()
        pve_cache.set(cache_key, result, ttl=60)
        return result
    except Exception as e:
        raise api_error(500, 'Request failed: node network', e)


@router.post("/{host_id}/nodes/{node}/network")
def create_network_iface(host_id: int, node: str, iface: dict,
                         db: Session = Depends(get_db), current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).nodes(node).network.post(**iface)
        pve_cache.clear_prefix(f"pve:{host_id}:")
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not create network iface', e)


@router.put("/{host_id}/nodes/{node}/network/{iface}")
def update_network_iface(host_id: int, node: str, iface: str, config: dict,
                         db: Session = Depends(get_db), current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).nodes(node).network(iface).put(**config)
        pve_cache.clear_prefix(f"pve:{host_id}:")
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not update network iface', e)


@router.delete("/{host_id}/nodes/{node}/network/{iface}")
def delete_network_iface(host_id: int, node: str, iface: str,
                         db: Session = Depends(get_db), current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).nodes(node).network(iface).delete()
        pve_cache.clear_prefix(f"pve:{host_id}:")
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not delete network iface', e)


@router.put("/{host_id}/nodes/{node}/network")
def apply_network_config(host_id: int, node: str, db: Session = Depends(get_db),
                         current_user=Depends(require_admin)):
    """Apply pending network configuration changes."""
    host = _get_host(host_id, db)
    try:
        _pve(host).nodes(node).network.put()
        pve_cache.clear_prefix(f"pve:{host_id}:")
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not apply network config', e)


@router.delete("/{host_id}/nodes/{node}/network")
def revert_network_config(host_id: int, node: str, db: Session = Depends(get_db),
                          current_user=Depends(require_admin)):
    """Revert pending network configuration changes."""
    host = _get_host(host_id, db)
    try:
        _pve(host).nodes(node).network.delete()
        pve_cache.clear_prefix(f"pve:{host_id}:")
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Request failed: revert network config', e)


# ── Node shell termproxy ──────────────────────────────────────────────────────

@router.post("/{host_id}/nodes/{node}/termproxy")
def node_termproxy(host_id: int, node: str, db: Session = Depends(get_db),
                   current_user=Depends(require_admin)):
    ensure_host_access(current_user, host_id, db)
    host = _get_host(host_id, db)
    try:
        result = _pve(host).nodes(node).termproxy.post()
        return {**result, "host": host.hostname, "pve_port": host.port}
    except Exception as e:
        raise api_error(500, 'Request failed: node termproxy', e)


# ── Backup (vzdump) ───────────────────────────────────────────────────────────

@router.post("/{host_id}/nodes/{node}/vzdump")
def run_vzdump(host_id: int, node: str, backup: dict,
               db: Session = Depends(get_db), current_user=Depends(require_operator)):
    host = _get_host(host_id, db)
    backup = check_options(backup, guest_options.BACKUP, current_user)
    try:
        upid = _pve(host).nodes(node).vzdump.post(**backup)
        vmid = backup.get("vmid")
        task_tracker.register(
            upid, host_id, node,
            f"Backup VM {vmid}" if vmid else "Backup",
            user_id=getattr(current_user, "id", None),
            vmid=int(vmid) if vmid else None,
            task_type="vzdump",
        )
        return {"upid": upid}
    except Exception as e:
        raise api_error(500, 'Could not run vzdump', e)


@router.get("/{host_id}/cluster/backup")
def list_backup_schedules(host_id: int, db: Session = Depends(get_db),
                          current_user=Depends(get_current_user)):
    host = _get_host(host_id, db)
    try:
        return _pve(host).cluster.backup.get()
    except Exception as e:
        raise api_error(500, 'Could not list backup schedules', e)


@router.post("/{host_id}/cluster/backup")
def create_backup_schedule(host_id: int, schedule: dict, db: Session = Depends(get_db),
                            current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).cluster.backup.post(**schedule)
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not create backup schedule', e)


@router.put("/{host_id}/cluster/backup/{id}")
def update_backup_schedule(host_id: int, id: str, schedule: dict,
                            db: Session = Depends(get_db), current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).cluster.backup(id).put(**schedule)
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not update backup schedule', e)


@router.delete("/{host_id}/cluster/backup/{id}")
def delete_backup_schedule(host_id: int, id: str, db: Session = Depends(get_db),
                            current_user=Depends(require_admin)):
    host = _get_host(host_id, db)
    try:
        _pve(host).cluster.backup(id).delete()
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not delete backup schedule', e)


@router.post("/{host_id}/cluster/backup/{id}/run")
def run_backup_schedule_now(host_id: int, id: str, data: dict = Body(default={}),
                             db: Session = Depends(get_db),
                             current_user=Depends(require_operator)):
    """Run a backup schedule job immediately on the given node (node required in body)."""
    host = _get_host(host_id, db)
    node = data.get("node")
    if not node:
        raise HTTPException(status_code=400, detail="'node' is required")
    overrides = check_options({k: v for k, v in data.items() if k != "node"}, guest_options.BACKUP, current_user)
    try:
        # Fetch schedule to get its parameters
        schedules = _pve(host).cluster.backup.get()
        sched = next((s for s in schedules if str(s.get("id")) == str(id)), None)
        if not sched:
            raise HTTPException(status_code=404, detail=f"Backup schedule '{id}' not found")
        # Build vzdump payload from schedule parameters
        payload: Dict[str, Any] = {}
        for k in ("vmid", "storage", "mode", "compress", "mailnotification", "mailto",
                  "maxfiles", "keep-last", "keep-daily", "keep-weekly", "keep-monthly",
                  "keep-yearly", "protected", "notes-template"):
            if k in sched and sched[k] not in (None, ""):
                payload[k] = sched[k]
        # Merge any overrides from request body (except 'node')
        payload.update(overrides)
        upid = _pve(host).nodes(node).vzdump.post(**payload)
        task_tracker.register(
            upid, host_id, node,
            f"Backup schedule {id} on {node}",
            user_id=getattr(current_user, "id", None),
            task_type="vzdump",
        )
        return {"upid": upid}
    except HTTPException:
        raise
    except Exception as e:
        raise api_error(500, 'Could not run backup schedule now', e)


@router.get("/{host_id}/backup/history")
def backup_task_history(host_id: int, node: Optional[str] = None,
                        limit: int = 2000, start: int = 0,
                        db: Session = Depends(get_db),
                        current_user=Depends(get_current_user)):
    """Return completed backup tasks across all (or a specific) node(s)."""
    host = _get_host(host_id, db)
    try:
        if node:
            nodes_to_query = [node]
        else:
            resources = _pve(host).cluster.resources.get(type="node")
            nodes_to_query = [r["node"] for r in resources if "node" in r]

        all_tasks: List[Dict[str, Any]] = []
        # Fetch enough per-node so multi-node clusters aren't truncated
        per_node_limit = max(limit, 500) * len(nodes_to_query) if nodes_to_query else limit
        for n in nodes_to_query:
            try:
                tasks = _pve(host).nodes(n).tasks.get(
                    limit=per_node_limit, start=start, typefilter="vzdump"
                )
                for t in tasks:
                    t["_node"] = n
                all_tasks.extend(tasks)
            except Exception:
                pass

        # Sort by starttime descending
        all_tasks.sort(key=lambda t: t.get("starttime", 0), reverse=True)
        return all_tasks[:limit]
    except Exception as e:
        raise api_error(500, 'Request failed: backup task history', e)


# ── LXC containers ────────────────────────────────────────────────────────────

@router.get("/{host_id}/nodes/{node}/lxc")
def list_containers(host_id: int, node: str, db: Session = Depends(get_db),
                    current_user=Depends(get_current_user)):
    host = _get_host(host_id, db)
    cache_key = f"pve:{host_id}:nodes/{node}/lxc"
    cached = pve_cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        result = _pve(host).nodes(node).lxc.get()
        pve_cache.set(cache_key, result, ttl=15)
        return result
    except Exception as e:
        if _is_offline_error(e):
            return []
        raise api_error(500, 'Could not list containers', e)


@router.get("/{host_id}/nodes/{node}/lxc/{vmid}/config")
def get_ct_config(host_id: int, node: str, vmid: int, db: Session = Depends(get_db),
                  current_user=Depends(get_current_user)):
    host = _get_host(host_id, db)
    try:
        return _pve(host).nodes(node).lxc(vmid).config.get()
    except Exception as e:
        raise api_error(500, 'Could not get ct config', e)


def _check_container_features(container: dict, user) -> None:
    """Nesting in a privileged container gives its root user the node, so that is for administrators."""
    if not guest_options.is_admin(user) and str(container.get("unprivileged") or "0").lower() not in ("1", "true"):
        raise HTTPException(status_code=403, detail="Only an administrator can enable features of a privileged container")


@router.put("/{host_id}/nodes/{node}/lxc/{vmid}/config")
def update_ct_config(host_id: int, node: str, vmid: int, config: dict,
                     db: Session = Depends(get_db), current_user=Depends(require_operator)):
    host = _get_host(host_id, db)
    config = check_options(config, guest_options.CONTAINER, current_user)
    try:
        container = _pve(host).nodes(node).lxc(vmid)
        if "features" in config:
            _check_container_features(container.config.get(), current_user)
        container.config.put(**config)
        return {"success": True}
    except HTTPException:
        raise
    except Exception as e:
        raise api_error(500, 'Could not update ct config', e)


@router.get("/{host_id}/nodes/{node}/lxc/{vmid}/status")
def get_ct_status(host_id: int, node: str, vmid: int, db: Session = Depends(get_db),
                  current_user=Depends(get_current_user)):
    host = _get_host(host_id, db)
    try:
        return _pve(host).nodes(node).lxc(vmid).status.current.get()
    except Exception as e:
        raise api_error(500, 'Could not get ct status', e)


# Registered after the other POST /lxc/{vmid}/<name> routes (below create_lxc):
# a catch-all {action} declared first shadowed snapshots, clone, migrate, termproxy,
# resize and restore, which all answered 400 "Invalid action".
def ct_action(host_id: int, node: str, vmid: int, action: str,
              db: Session = Depends(get_db), current_user=Depends(require_operator)):
    allowed = {"start", "stop", "shutdown", "reboot", "suspend", "resume"}
    if action not in allowed:
        raise HTTPException(status_code=400, detail=f"Invalid action. Allowed: {allowed}")
    host = _get_host(host_id, db)
    try:
        upid = getattr(_pve(host).nodes(node).lxc(vmid).status, action).post()
        pve_cache.clear_prefix(f"pve:{host_id}:")
        task_tracker.register(
            upid, host_id, node,
            f"LXC {vmid} {action}",
            user_id=getattr(current_user, "id", None),
            vmid=vmid,
            task_type=f"vz{action}",
        )
        return {"upid": upid}
    except Exception as e:
        raise api_error(500, 'Request failed: ct action', e)


@router.get("/{host_id}/nodes/{node}/lxc/{vmid}/snapshots")
def list_ct_snapshots(host_id: int, node: str, vmid: int, db: Session = Depends(get_db),
                      current_user=Depends(get_current_user)):
    host = _get_host(host_id, db)
    try:
        return _pve(host).nodes(node).lxc(vmid).snapshot.get()
    except Exception as e:
        raise api_error(500, 'Could not list ct snapshots', e)


@router.post("/{host_id}/nodes/{node}/lxc/{vmid}/snapshots")
def create_ct_snapshot(host_id: int, node: str, vmid: int, snap: dict,
                       db: Session = Depends(get_db), current_user=Depends(require_operator)):
    host = _get_host(host_id, db)
    snap = check_options(snap, guest_options.CONTAINER_SNAPSHOT, current_user)
    try:
        upid = _pve(host).nodes(node).lxc(vmid).snapshot.post(**snap)
        task_tracker.register(
            upid, host_id, node,
            f"Snapshot LXC {vmid}: {snap.get('snapname', '')}",
            user_id=getattr(current_user, "id", None),
            vmid=vmid,
            task_type="vzsnapshot",
        )
        return {"upid": upid}
    except Exception as e:
        raise api_error(500, 'Could not create ct snapshot', e)


@router.post("/{host_id}/nodes/{node}/lxc/{vmid}/snapshots/{snapname}/rollback")
def rollback_ct_snapshot(host_id: int, node: str, vmid: int, snapname: str,
                         db: Session = Depends(get_db), current_user=Depends(require_operator)):
    host = _get_host(host_id, db)
    try:
        upid = _pve(host).nodes(node).lxc(vmid).snapshot(snapname).rollback.post()
        task_tracker.register(
            upid, host_id, node,
            f"Rollback LXC {vmid} to {snapname}",
            user_id=getattr(current_user, "id", None),
            vmid=vmid,
            task_type="vzrollback",
        )
        return {"upid": upid}
    except Exception as e:
        raise api_error(500, 'Request failed: rollback ct snapshot', e)


@router.post("/{host_id}/nodes/{node}/lxc/{vmid}/termproxy")
def ct_termproxy(host_id: int, node: str, vmid: int, db: Session = Depends(get_db),
                 current_user=Depends(require_operator)):
    ensure_host_access(current_user, host_id, db)
    host = _get_host(host_id, db)
    try:
        result = _pve(host).nodes(node).lxc(vmid).termproxy.post()
        return {**result, "host": host.hostname, "pve_port": host.port}
    except Exception as e:
        raise api_error(500, 'Request failed: ct termproxy', e)


@router.delete("/{host_id}/nodes/{node}/lxc/{vmid}")
def delete_ct(host_id: int, node: str, vmid: int,
              db: Session = Depends(get_db), current_user=Depends(require_operator)):
    host = _get_host(host_id, db)
    try:
        upid = _pve(host).nodes(node).lxc(vmid).delete()
        pve_cache.clear_prefix(f"pve:{host_id}:")
        task_tracker.register(
            upid, host_id, node,
            f"Delete LXC {vmid}",
            user_id=getattr(current_user, "id", None),
            vmid=vmid,
            task_type="vzdestroy",
        )
        return {"upid": upid}
    except Exception as e:
        raise api_error(500, 'Could not delete ct', e)


@router.post("/{host_id}/nodes/{node}/lxc/{vmid}/clone")
def clone_ct(host_id: int, node: str, vmid: int, data: dict,
             db: Session = Depends(get_db), current_user=Depends(require_operator)):
    """Clone an LXC container."""
    host = _get_host(host_id, db)
    data = check_options(data, guest_options.CONTAINER_CLONE, current_user)
    try:
        upid = _pve(host).nodes(node).lxc(vmid).clone.post(**data)
        pve_cache.clear_prefix(f"pve:{host_id}:")
        new_vmid = data.get("newid")
        task_tracker.register(
            upid, host_id, node,
            f"Clone LXC {vmid} → {new_vmid}",
            user_id=getattr(current_user, "id", None),
            vmid=vmid,
            task_type="vzclone",
        )
        return {"upid": upid}
    except Exception as e:
        raise api_error(500, 'Could not clone ct', e)


@router.post("/{host_id}/nodes/{node}/lxc/{vmid}/migrate")
def migrate_ct(host_id: int, node: str, vmid: int, data: dict,
               db: Session = Depends(get_db), current_user=Depends(require_operator)):
    """Migrate an LXC container to another node."""
    host = _get_host(host_id, db)
    target = data.get("target")
    if not target:
        raise HTTPException(status_code=400, detail="target node is required")
    params: dict = {"target": target}
    if "bwlimit" in data and data["bwlimit"]:
        params["bwlimit"] = data["bwlimit"]
    if "targetstorage" in data and data["targetstorage"]:
        params["targetstorage"] = data["targetstorage"]
    try:
        upid = _pve(host).nodes(node).lxc(vmid).migrate.post(**params)
        pve_cache.clear_prefix(f"pve:{host_id}:")
        task_tracker.register(
            upid, host_id, node,
            f"Migrate LXC {vmid} → {target}",
            user_id=getattr(current_user, "id", None),
            vmid=vmid,
            task_type="vzmigrate",
        )
        return {"upid": upid}
    except Exception as e:
        raise api_error(500, 'Could not migrate ct', e)


@router.delete("/{host_id}/nodes/{node}/lxc/{vmid}/snapshots/{snapname}")
def delete_ct_snapshot(host_id: int, node: str, vmid: int, snapname: str,
                       db: Session = Depends(get_db), current_user=Depends(require_operator)):
    """Delete an LXC snapshot."""
    host = _get_host(host_id, db)
    try:
        upid = _pve(host).nodes(node).lxc(vmid).snapshot(snapname).delete()
        return {"upid": upid}
    except Exception as e:
        raise api_error(500, 'Could not delete ct snapshot', e)


@router.post("/{host_id}/nodes/{node}/lxc/{vmid}/resize")
def resize_ct_disk(host_id: int, node: str, vmid: int, data: dict,
                   db: Session = Depends(get_db), current_user=Depends(require_operator)):
    """Resize an LXC disk/mount point. Expects disk=rootfs|mpN and size=+XG."""
    host = _get_host(host_id, db)
    data = check_options(data, guest_options.CONTAINER_RESIZE, current_user)
    try:
        upid = _pve(host).nodes(node).lxc(vmid).resize.put(**data)
        pve_cache.clear_prefix(f"pve:{host_id}:")
        return {"upid": upid}
    except Exception as e:
        raise api_error(500, 'Could not resize ct disk', e)


# ── LXC Firewall ──────────────────────────────────────────────────────────────

@router.get("/{host_id}/nodes/{node}/lxc/{vmid}/firewall/rules")
def list_ct_firewall_rules(host_id: int, node: str, vmid: int,
                           db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    host = _get_host(host_id, db)
    try:
        return _pve(host).nodes(node).lxc(vmid).firewall.rules.get()
    except Exception as e:
        raise api_error(500, 'Could not list ct firewall rules', e)


@router.post("/{host_id}/nodes/{node}/lxc/{vmid}/firewall/rules")
def add_ct_firewall_rule(host_id: int, node: str, vmid: int, rule: dict,
                         db: Session = Depends(get_db), current_user=Depends(require_operator)):
    host = _get_host(host_id, db)
    rule = check_options(rule, guest_options.FIREWALL_RULE, current_user)
    try:
        _pve(host).nodes(node).lxc(vmid).firewall.rules.post(**rule)
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not add ct firewall rule', e)


@router.put("/{host_id}/nodes/{node}/lxc/{vmid}/firewall/rules/{pos}")
def update_ct_firewall_rule(host_id: int, node: str, vmid: int, pos: int, rule: dict,
                            db: Session = Depends(get_db), current_user=Depends(require_operator)):
    host = _get_host(host_id, db)
    rule = check_options(rule, guest_options.FIREWALL_RULE, current_user)
    try:
        _pve(host).nodes(node).lxc(vmid).firewall.rules(pos).put(**rule)
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not update ct firewall rule', e)


@router.delete("/{host_id}/nodes/{node}/lxc/{vmid}/firewall/rules/{pos}")
def delete_ct_firewall_rule(host_id: int, node: str, vmid: int, pos: int,
                            db: Session = Depends(get_db), current_user=Depends(require_operator)):
    host = _get_host(host_id, db)
    try:
        _pve(host).nodes(node).lxc(vmid).firewall.rules(pos).delete()
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not delete ct firewall rule', e)


@router.get("/{host_id}/nodes/{node}/lxc/{vmid}/firewall/options")
def get_ct_firewall_options(host_id: int, node: str, vmid: int,
                            db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    host = _get_host(host_id, db)
    try:
        return _pve(host).nodes(node).lxc(vmid).firewall.options.get()
    except Exception as e:
        raise api_error(500, 'Could not get ct firewall options', e)


@router.put("/{host_id}/nodes/{node}/lxc/{vmid}/firewall/options")
def update_ct_firewall_options(host_id: int, node: str, vmid: int, opts: dict,
                               db: Session = Depends(get_db), current_user=Depends(require_operator)):
    host = _get_host(host_id, db)
    opts = check_options(opts, guest_options.FIREWALL_OPTIONS, current_user)
    try:
        _pve(host).nodes(node).lxc(vmid).firewall.options.put(**opts)
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not update ct firewall options', e)


@router.get("/{host_id}/nodes/{node}/lxc/{vmid}/rrddata")
def ct_rrddata(host_id: int, node: str, vmid: int,
               timeframe: str = "hour", cf: str = "AVERAGE",
               db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    """LXC container performance/RRD data."""
    host = _get_host(host_id, db)
    cache_key = f"pve:{host_id}:nodes/{node}/lxc/{vmid}/rrddata:{timeframe}:{cf}"
    cached = pve_cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        result = _pve(host).nodes(node).lxc(vmid).rrddata.get(timeframe=timeframe, cf=cf)
        pve_cache.set(cache_key, result, ttl=60)
        return result
    except Exception as e:
        raise api_error(500, 'Request failed: ct rrddata', e)


# ── VM restore from backup ────────────────────────────────────────────────────

@router.post("/{host_id}/nodes/{node}/qemu/{vmid}/restore")
def restore_vm_backup(host_id: int, node: str, vmid: int, restore: dict,
                      db: Session = Depends(get_db), current_user=Depends(require_operator)):
    """Restore a QEMU VM from a vzdump backup archive. Pass 'archive' and restore options in body."""
    host = _get_host(host_id, db)
    if "live" in restore:            # the restore wizard's name for it
        restore = {**restore, "live-restore": restore["live"]}
        del restore["live"]
    restore = check_options(restore, guest_options.VM_CREATE, current_user)
    try:
        upid = _pve(host).nodes(node).qemu.post(**{"vmid": vmid, **restore})
        pve_cache.clear_prefix(f"pve:{host_id}:")
        return {"upid": upid}
    except Exception as e:
        raise api_error(500, 'Could not restore vm backup', e)


@router.post("/{host_id}/nodes/{node}/lxc/{vmid}/restore")
def restore_lxc_backup(host_id: int, node: str, vmid: int, restore: dict,
                       db: Session = Depends(get_db), current_user=Depends(require_operator)):
    """Restore an LXC container from a vzdump backup archive. Pass 'ostemplate' (archive path) and options."""
    host = _get_host(host_id, db)
    if "archive" in restore:         # Proxmox calls it ostemplate for containers
        restore = {**restore, "ostemplate": restore["archive"], "restore": 1}
        del restore["archive"]
    restore = check_options(restore, guest_options.CONTAINER_CREATE, current_user)
    try:
        upid = _pve(host).nodes(node).lxc.post(**{"vmid": vmid, **restore})
        pve_cache.clear_prefix(f"pve:{host_id}:")
        return {"upid": upid}
    except Exception as e:
        raise api_error(500, 'Could not restore lxc backup', e)


# ── VM / LXC create ───────────────────────────────────────────────────────────

@router.post("/{host_id}/nodes/{node}/qemu")
def create_vm(host_id: int, node: str, data: dict,
              db: Session = Depends(get_db), current_user=Depends(require_operator)):
    """Create a new QEMU VM on a Proxmox node.

    Key fields are validated before forwarding to Proxmox:
      - vmid: integer 100–999999999
      - name: 1–63 chars, alphanumeric/hyphen/dot, no spaces
      - memory: integer 512–4194304 MB
      - cores: integer 1–512
      - sockets: integer 1–16
    """
    host = _get_host(host_id, db)
    data = check_options(data, guest_options.VM_CREATE, current_user)

    # Validate the core identity/resource fields if present in the payload.
    try:
        _validate_vm_create_fields(data)
    except ValueError as exc:
        raise api_error(422, 'Could not create vm', exc)

    try:
        upid = _pve(host).nodes(node).qemu.post(**data)
        pve_cache.clear_prefix(f"pve:{host_id}:")
        vmid = data.get("vmid")
        task_tracker.register(
            upid, host_id, node,
            f"Create VM {vmid}" if vmid else "Create VM",
            user_id=getattr(current_user, "id", None),
            vmid=int(vmid) if vmid else None,
            task_type="qmcreate",
        )
        return {"upid": upid}
    except HTTPException:
        raise
    except Exception as e:
        raise api_error(500, 'Could not create vm', e)


@router.post("/{host_id}/nodes/{node}/lxc")
def create_lxc(host_id: int, node: str, data: dict,
               db: Session = Depends(get_db), current_user=Depends(require_operator)):
    """Create a new LXC container on a Proxmox node.

    Key fields are validated before forwarding to Proxmox:
      - vmid: integer 100–999999999
      - hostname: 1–63 chars, alphanumeric/hyphen, no spaces
      - memory: integer 64–4194304 MB
      - cores: integer 1–512
      - password: min 8 chars
    """
    host = _get_host(host_id, db)
    data = check_options(data, guest_options.CONTAINER_CREATE, current_user)

    if "features" in data:
        _check_container_features(data, current_user)
    try:
        _validate_lxc_create_fields(data)
    except ValueError as exc:
        raise api_error(422, 'Could not create lxc', exc)

    try:
        upid = _pve(host).nodes(node).lxc.post(**data)
        pve_cache.clear_prefix(f"pve:{host_id}:")
        vmid = data.get("vmid")
        task_tracker.register(
            upid, host_id, node,
            f"Create LXC {vmid}" if vmid else "Create LXC",
            user_id=getattr(current_user, "id", None),
            vmid=int(vmid) if vmid else None,
            task_type="vzcreate",
        )
        return {"upid": upid}
    except HTTPException:
        raise
    except Exception as e:
        raise api_error(500, 'Could not create lxc', e)


router.post("/{host_id}/nodes/{node}/lxc/{vmid}/{action}")(ct_action)


# ── LXC templates ─────────────────────────────────────────────────────────────

@router.get("/{host_id}/nodes/{node}/lxc-templates")
def list_lxc_templates(host_id: int, node: str, storage: str,
                       db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    """List available LXC templates in a storage."""
    host = _get_host(host_id, db)
    try:
        return _pve(host).nodes(node).storage(storage).content.get(content="vztmpl")
    except Exception as e:
        raise api_error(500, 'Could not list lxc templates', e)


@router.get("/{host_id}/nodes/{node}/storage/{storage}/templates")
def list_storage_templates(host_id: int, node: str, storage: str,
                           db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    """List LXC templates (vztmpl content) on a specific storage."""
    host = _get_host(host_id, db)
    try:
        items = _pve(host).nodes(node).storage(storage).content.get(content="vztmpl")
        return items if items else []
    except Exception as e:
        raise api_error(500, 'Could not list storage templates', e)


@router.get("/{host_id}/nodes/{node}/pveam/available")
def list_pveam_available(host_id: int, node: str, section: Optional[str] = None,
                         db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    """List LXC templates available for download from Proxmox mirrors (pveam)."""
    host = _get_host(host_id, db)
    try:
        params: Dict[str, Any] = {}
        if section:
            params["section"] = section
        result = _pve(host).nodes(node).pveam.available.get(**params)
        return result if result else []
    except Exception as e:
        raise api_error(500, 'Could not list pveam available', e)


@router.post("/{host_id}/nodes/{node}/pveam/download")
def download_pveam_template(host_id: int, node: str, data: dict = Body(default={}),
                             db: Session = Depends(get_db), current_user=Depends(require_operator)):
    """Download an LXC template from Proxmox mirrors to a local storage."""
    host = _get_host(host_id, db)
    storage = data.get("storage")
    template = data.get("template")
    if not storage or not template:
        raise HTTPException(status_code=400, detail="'storage' and 'template' are required")
    try:
        result = _pve(host).nodes(node).pveam.post(storage=storage, template=template)
        return {"task": result} if result else {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not download pveam template', e)


@router.get("/{host_id}/pveam/available")
def list_all_pveam_available(host_id: int, section: Optional[str] = None,
                              db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    """List all downloadable LXC templates across all sections (uses first available node)."""
    host = _get_host(host_id, db)
    try:
        # Find first available node
        nodes_list = _pve(host).cluster.resources.get(type="node")
        if not nodes_list:
            return []
        node = nodes_list[0].get("node")
        if not node:
            return []
        params: Dict[str, Any] = {}
        if section:
            params["section"] = section
        result = _pve(host).nodes(node).pveam.available.get(**params)
        return result if result else []
    except Exception as e:
        raise api_error(500, 'Could not list all pveam available', e)


# ── VM templates ──────────────────────────────────────────────────────────────

@router.get("/{host_id}/nodes/{node}/templates")
def list_vm_templates(host_id: int, node: str,
                      db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    """List QEMU VM templates on a node."""
    host = _get_host(host_id, db)
    try:
        vms = _pve(host).nodes(node).qemu.get()
        return [v for v in vms if v.get("template") == 1]
    except Exception as e:
        raise api_error(500, 'Could not list vm templates', e)


# ── Disk / SMART ──────────────────────────────────────────────────────────────

@router.get("/{host_id}/nodes/{node}/disks/list")
def node_disk_list(host_id: int, node: str, db: Session = Depends(get_db),
                   current_user=Depends(get_current_user)):
    """List physical disks on a node."""
    host = _get_host(host_id, db)
    try:
        return _pve(host).nodes(node).disks.list.get()
    except Exception as e:
        raise api_error(500, 'Request failed: node disk list', e)


@router.get("/{host_id}/nodes/{node}/disks/{disk}/smart")
def node_disk_smart(host_id: int, node: str, disk: str, db: Session = Depends(get_db),
                    current_user=Depends(get_current_user)):
    """SMART data for a physical disk on a node."""
    host = _get_host(host_id, db)
    try:
        return _pve(host).nodes(node).disks.smart.get(disk=disk)
    except Exception as e:
        raise api_error(500, 'Request failed: node disk smart', e)


# ── Services ──────────────────────────────────────────────────────────────────

@router.get("/{host_id}/nodes/{node}/services")
def list_services(host_id: int, node: str, db: Session = Depends(get_db),
                  current_user=Depends(get_current_user)):
    """List system services on a node."""
    host = _get_host(host_id, db)
    try:
        return _pve(host).nodes(node).services.get()
    except Exception as e:
        raise api_error(500, 'Could not list services', e)


@router.post("/{host_id}/nodes/{node}/services/{service}/{command}")
def service_action(host_id: int, node: str, service: str, command: str,
                   db: Session = Depends(get_db), current_user=Depends(require_admin)):
    """Perform an action (start/stop/restart/reload) on a node service."""
    allowed = {"start", "stop", "restart", "reload"}
    if command not in allowed:
        raise HTTPException(status_code=400, detail=f"Invalid command. Allowed: {allowed}")
    host = _get_host(host_id, db)
    try:
        result = getattr(_pve(host).nodes(node).services(service), command).post()
        return {"upid": result} if result else {"success": True}
    except Exception as e:
        raise api_error(500, 'Request failed: service action', e)


# ── Certificates ──────────────────────────────────────────────────────────────

@router.get("/{host_id}/nodes/{node}/certificates/info")
def get_certificates(host_id: int, node: str, db: Session = Depends(get_db),
                     current_user=Depends(get_current_user)):
    """List TLS certificates installed on a node."""
    host = _get_host(host_id, db)
    try:
        return _pve(host).nodes(node).certificates.info.get()
    except Exception as e:
        raise api_error(500, 'Could not get certificates', e)


# ── Storage upload ────────────────────────────────────────────────────────────

class _NamedUpload(io.IOBase):
    """The uploaded file, read from disk while it is sent. proxmoxer sends a file object as a
    multipart part named after its `name`; `len` lets requests-toolbelt stream it."""

    def __init__(self, upload: UploadFile):
        self._file, self.name = upload.file, upload.filename
        self.len = self._file.seek(0, io.SEEK_END) or self._file.tell()
        self._file.seek(0)

    def read(self, size=-1):
        return self._file.read(size)

    def seek(self, offset, whence=io.SEEK_SET):
        self._file.seek(offset, whence)
        return self._file.tell()

    def tell(self):
        return self._file.tell()


@router.post("/{host_id}/nodes/{node}/storage/{storage}/upload")
def upload_to_storage(host_id: int, node: str, storage: str,
                            file: Optional[UploadFile] = File(None),
                            filename: Optional[UploadFile] = File(None),
                            content: str = Form("iso"),
                            db: Session = Depends(get_db),
                            current_user=Depends(require_operator)):
    """Upload an ISO, container template or import image to Proxmox storage.

    The browser sends the file in the 'filename' field (as Proxmox's own
    upload API names it); 'file' is accepted too.
    """
    upload = file or filename
    if upload is None:
        raise HTTPException(status_code=422, detail="No file uploaded")
    if content not in _UPLOAD_CONTENT:
        raise HTTPException(status_code=422, detail=f"content must be one of {', '.join(_UPLOAD_CONTENT)}")
    _check_segment(node, "node name")
    _check_segment(storage, "storage name")
    _check_segment(upload.filename or "", "file name")
    host = _get_host(host_id, db)
    try:
        result = _pve(host).nodes(node).storage(storage).upload.post(content=content, filename=_NamedUpload(upload))
        return {"upid": result}
    except Exception as e:
        raise api_error(500, 'Could not upload to storage', e)


# ── Storage download-url ──────────────────────────────────────────────────────

@router.post("/{host_id}/nodes/{node}/storage/{storage}/download-url")
def download_url_to_storage(host_id: int, node: str, storage: str,
                             data: dict = Body(default={}),
                             db: Session = Depends(get_db),
                             current_user=Depends(require_operator)):
    """Instruct Proxmox to download a URL directly to node storage."""
    _check_segment(node, "node name")
    _check_segment(storage, "storage name")
    if "filename" in data:
        _check_segment(str(data["filename"]), "file name")
    host = _get_host(host_id, db)
    data = check_options(data, guest_options.DOWNLOAD, current_user)
    try:
        result = _pve(host).nodes(node).storage(storage)("download-url").post(**data)
        return {"upid": result}
    except Exception as e:
        raise api_error(500, 'Could not download url to storage', e)


# ── Storage management (cluster-wide) ─────────────────────────────────────────

@router.get("/{host_id}/storage")
def list_all_storage(host_id: int, db: Session = Depends(get_db),
                     current_user=Depends(get_current_user)):
    """List all storage definitions on a Proxmox host (cluster-wide)."""
    host = _get_host(host_id, db)
    cache_key = f"pve:{host_id}:storage"
    cached = pve_cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        result = _pve(host).storage.get()
        pve_cache.set(cache_key, result, ttl=30)
        return result
    except Exception as e:
        raise api_error(500, 'Could not list all storage', e)


@router.post("/{host_id}/storage")
def create_storage(host_id: int, data: dict = Body(default={}),
                   db: Session = Depends(get_db),
                   current_user=Depends(require_admin)):
    """Create a new storage definition."""
    host = _get_host(host_id, db)
    try:
        _pve(host).storage.post(**data)
        pve_cache.clear_prefix(f"pve:{host_id}:storage")
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not create storage', e)


@router.put("/{host_id}/storage/{storage_id}")
def update_storage(host_id: int, storage_id: str, data: dict = Body(default={}),
                   db: Session = Depends(get_db),
                   current_user=Depends(require_admin)):
    """Update a storage definition."""
    host = _get_host(host_id, db)
    try:
        _pve(host).storage(storage_id).put(**data)
        pve_cache.clear_prefix(f"pve:{host_id}:storage")
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not update storage', e)


@router.delete("/{host_id}/storage/{storage_id}")
def delete_storage(host_id: int, storage_id: str,
                   db: Session = Depends(get_db),
                   current_user=Depends(require_admin)):
    """Delete a storage definition."""
    host = _get_host(host_id, db)
    try:
        _pve(host).storage(storage_id).delete()
        pve_cache.clear_prefix(f"pve:{host_id}:storage")
        return {"success": True}
    except Exception as e:
        raise api_error(500, 'Could not delete storage', e)


# ── ZFS pool management ───────────────────────────────────────────────────────

@router.get("/{host_id}/nodes/{node}/disks/zfs")
def list_zfs_pools(host_id: int, node: str, db: Session = Depends(get_db),
                   current_user=Depends(get_current_user)):
    """List ZFS pools on a node."""
    host = _get_host(host_id, db)
    try:
        return _pve(host).nodes(node).disks.zfs.get()
    except Exception as e:
        raise api_error(500, 'Could not list zfs pools', e)


@router.post("/{host_id}/nodes/{node}/disks/zfs")
def create_zfs_pool(host_id: int, node: str, data: dict = Body(default={}),
                    db: Session = Depends(get_db),
                    current_user=Depends(require_admin)):
    """Create a new ZFS pool on a node."""
    host = _get_host(host_id, db)
    try:
        result = _pve(host).nodes(node).disks.zfs.post(**data)
        pve_cache.clear_prefix(f"pve:{host_id}:")
        return {"upid": result}
    except Exception as e:
        raise api_error(500, 'Could not create zfs pool', e)


@router.get("/{host_id}/nodes/{node}/disks/zfs/{name}")
def get_zfs_pool(host_id: int, node: str, name: str, db: Session = Depends(get_db),
                 current_user=Depends(get_current_user)):
    """Get ZFS pool details including vdev tree."""
    host = _get_host(host_id, db)
    try:
        return _pve(host).nodes(node).disks.zfs(name).get()
    except Exception as e:
        raise api_error(500, 'Could not get zfs pool', e)


@router.post("/{host_id}/nodes/{node}/disks/zfs/{name}/scrub")
def scrub_zfs_pool(host_id: int, node: str, name: str,
                   db: Session = Depends(get_db),
                   current_user=Depends(require_admin)):
    """Start a scrub on a ZFS pool."""
    host = _get_host(host_id, db)
    try:
        result = _pve(host).nodes(node).disks.zfs(name).scrub.post()
        return {"upid": result} if result else {"success": True}
    except Exception as e:
        raise api_error(500, 'Request failed: scrub zfs pool', e)


# ── Ceph management ───────────────────────────────────────────────────────────
#
# Reads are open to anyone with access to the host. Everything that changes
# the cluster is admin-only, audit-logged with its parameters, and checked
# against the live cluster state first (app.services.ceph): unsafe requests
# are refused with 409 and an explanation instead of being passed to Proxmox.
# Destroying an OSD, a pool or a CephFS also needs `confirm` set to its name.
#
# Installing the Ceph packages (`pveceph install`) is not part of the Proxmox
# REST API; see ceph_setup_state for why Depl0y shows the command instead of
# running it over SSH.

_CEPH_TASK_LABELS = {
    "cephcreateosd": "Create Ceph OSD", "cephdestroyosd": "Destroy Ceph OSD",
    "cephcreatemon": "Create Ceph monitor", "cephdestroymon": "Destroy Ceph monitor",
    "cephcreatemgr": "Create Ceph manager", "cephdestroymgr": "Destroy Ceph manager",
    "cephcreatemds": "Create Ceph MDS", "cephdestroymds": "Destroy Ceph MDS",
    "cephfscreate": "Create CephFS", "cephdestroyfs": "Destroy CephFS",
    "cephcreatepool": "Create Ceph pool", "cephdestroypool": "Destroy Ceph pool",
    "srvstart": "Start Ceph service", "srvstop": "Stop Ceph service",
}


class CephInitRequest(BaseModel):
    network: str = Field(..., description="Public network (CIDR), e.g. 10.10.10.0/24")
    cluster_network: Optional[str] = Field(None, description="Separate OSD replication network (CIDR)")
    size: Optional[int] = Field(None, ge=1, le=7, description="Default replica count")
    min_size: Optional[int] = Field(None, ge=1, le=7, description="Default minimum replicas")
    pg_bits: Optional[int] = Field(None, ge=6, le=14)


class CephOsdCreateRequest(BaseModel):
    dev: str
    db_dev: Optional[str] = None
    db_dev_size: Optional[float] = Field(None, gt=0, description="GiB")
    wal_dev: Optional[str] = None
    wal_dev_size: Optional[float] = Field(None, gt=0, description="GiB")
    encrypted: bool = False
    crush_device_class: Optional[str] = None


class CephNamedCreateRequest(BaseModel):
    mon_address: Optional[str] = None      # monitors only
    hotstandby: bool = False               # MDS only


class CephFsCreateRequest(BaseModel):
    pg_num: Optional[int] = Field(None, ge=8, le=32768)
    add_storage: bool = True


def _ceph_audit(request: Request, db: Session, user, action: str, host_id: int, node: str,
                success: bool = True, **details):
    from app.api.audit import log_audit_event
    log_audit_event(
        db, action, user_id=getattr(user, "id", None), resource_type="ceph",
        details={"host_id": host_id, "node": node, **details},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
        success=success, http_method=request.method, request_path=request.url.path,
    )


def _ceph_refuse(request: Request, db: Session, user, action: str, host_id: int, node: str,
                 reason: str, status: int = 409, **details):
    _ceph_audit(request, db, user, action, host_id, node, success=False, refused=reason, **details)
    raise HTTPException(status_code=status, detail=reason)


def _ceph_task(result, host_id: int, node: str, user, description: str) -> dict:
    """Register a returned UPID with the task tracker (GlobalTaskBar)."""
    if isinstance(result, str) and result.startswith("UPID:"):
        task_type = task_tracker._infer_type(result)
        task_tracker.register(result, host_id, node,
                              f"{_CEPH_TASK_LABELS.get(task_type, description)}: {description}",
                              user_id=getattr(user, "id", None), task_type=task_type)
        return {"upid": result}
    return {"success": True}


def _ceph_fail(request: Request, db: Session, user, action: str, host_id: int, node: str, exc: Exception,
               **details):
    err = api_error(500, f"Ceph {action} failed", exc)
    # The audit record carries the same safe text and reference id as the response.
    _ceph_audit(request, db, user, action, host_id, node, success=False, error=err.detail, **details)
    raise err


def _cmd_safety(pve, node: str, service: str, ident, action: str):
    """Ceph's own ok-to-stop / safe-to-destroy check (PVE 7.2+). None when unavailable."""
    try:
        res = pve.nodes(node).ceph("cmd-safety").get(service=service, id=str(ident), action=action)
    except Exception as e:  # older PVE, or the check itself failed: rely on our checks and PVE's
        logger.info('ceph cmd-safety %s %s %s on %s unavailable: %s', log_safe(service), log_safe(ident), log_safe(action), log_safe(node), log_safe(e))
        return None
    if isinstance(res, dict) and "safe" in res:
        return bool(res["safe"]) and res["safe"] not in (0, "0"), res.get("status") or ""
    return None


def _pool_api(pve, node: str, method: str, *args, **kw):
    """ceph/pool (PVE 7.2+), falling back to the older ceph/pools path."""
    last = None
    for path in ("pool", "pools"):
        ep = getattr(pve.nodes(node).ceph, path)
        if args:
            ep = ep(*args)
        try:
            return getattr(ep, method)(**kw)
        except Exception as e:
            if getattr(e, "status_code", None) in (404, 501):
                last = e
                continue
            raise
    raise last


@router.get("/{host_id}/nodes/{node}/ceph/setup-state")
def ceph_setup_state(host_id: int, node: str, db: Session = Depends(get_db),
                     current_user=Depends(get_current_user)):
    """Whether Ceph is installed and initialised on a node.

    `pveceph install` is CLI-only (the Proxmox UI runs it in an interactive
    terminal). Depl0y does not run it over SSH: it rewrites the node's APT
    sources and installs packages as root, prompts for confirmation, runs for
    minutes with no task UPID to track or cancel, and must be repeated on
    every node. Instead the exact command is returned for the admin to run in
    the node shell.
    """
    from app.services import ceph as ceph_svc
    host = _get_host(host_id, db)
    out = {"node": node, "install_commands": {v: ceph_svc.install_command(v) for v in ceph_svc.CEPH_RELEASES}}
    try:
        status = _pve(host).nodes(node).ceph.status.get()
        return {**out, "state": "ok", "installed": True, "initialised": True,
                "fsid": (status or {}).get("fsid"), "message": None}
    except Exception as e:
        if _is_offline_error(e):
            raise api_error(502, 'Node', e)
        state = ceph_svc.classify_status_error(str(e))
        if state == "no_monitor":
            # Monitors that exist but do not answer are a quorum problem, not a
            # cluster waiting for its first monitor.
            try:
                if _pve(host).nodes(node).ceph.mon.get():
                    state = "no_quorum"
            except Exception:
                pass
        return {**out, "state": state, "installed": state != "not_installed",
                "initialised": state in ("no_monitor", "no_quorum"), "fsid": None, "message": error_message('Request failed: ceph setup state', e)}


@router.post("/{host_id}/nodes/{node}/ceph/init")
def ceph_init(host_id: int, node: str, body: CephInitRequest, request: Request,
              db: Session = Depends(get_db), current_user=Depends(require_admin)):
    """Write the initial Ceph configuration (POST nodes/{node}/ceph/init)."""
    from app.services import ceph as ceph_svc
    action = "ceph_init"
    params = {"network": body.network}
    if not ceph_svc.valid_network(body.network):
        _ceph_refuse(request, db, current_user, action, host_id, node,
                     "network must be a CIDR such as 10.10.10.0/24", status=400)
    if body.cluster_network:
        if not ceph_svc.valid_network(body.cluster_network):
            _ceph_refuse(request, db, current_user, action, host_id, node,
                         "cluster_network must be a CIDR such as 10.10.20.0/24", status=400)
        params["cluster-network"] = body.cluster_network
    if body.size is not None:
        params["size"] = body.size
    if body.min_size is not None:
        if body.size is not None and body.min_size > body.size:
            _ceph_refuse(request, db, current_user, action, host_id, node,
                         "min_size cannot be larger than size", status=400)
        params["min_size"] = body.min_size
    if body.pg_bits is not None:
        params["pg_bits"] = body.pg_bits
    host = _get_host(host_id, db)
    pve = _pve(host)
    try:
        status = pve.nodes(node).ceph.status.get()
        _ceph_refuse(request, db, current_user, action, host_id, node,
                     f"Ceph is already initialised on this cluster (fsid {(status or {}).get('fsid', '?')}).",
                     **params)
    except HTTPException:
        raise
    except Exception as e:
        state = ceph_svc.classify_status_error(str(e))
        if state == "not_installed":
            _ceph_refuse(request, db, current_user, action, host_id, node,
                         f"The Ceph packages are not installed on {node}. Run "
                         f"'{ceph_svc.install_command()}' in the node shell first.", **params)
        if state == "no_monitor":
            _ceph_refuse(request, db, current_user, action, host_id, node,
                         "Ceph is already initialised; create the first monitor instead.", **params)
    try:
        result = pve.nodes(node).ceph.init.post(**params)
    except Exception as e:
        _ceph_fail(request, db, current_user, action, host_id, node, e, **params)
    _ceph_audit(request, db, current_user, action, host_id, node, **params)
    return _ceph_task(result, host_id, node, current_user, f"init on {node}")


@router.get("/{host_id}/nodes/{node}/ceph/status")
def ceph_status(host_id: int, node: str, db: Session = Depends(get_db),
                current_user=Depends(get_current_user)):
    """Get Ceph cluster status from a node."""
    host = _get_host(host_id, db)
    try:
        return _pve(host).nodes(node).ceph.status.get()
    except Exception as e:
        raise api_error(500, 'Request failed: ceph status', e)


@router.get("/{host_id}/nodes/{node}/ceph/osd")
def ceph_osd(host_id: int, node: str, db: Session = Depends(get_db),
             current_user=Depends(get_current_user)):
    """List Ceph OSDs."""
    host = _get_host(host_id, db)
    try:
        return _pve(host).nodes(node).ceph.osd.get()
    except Exception as e:
        raise api_error(500, 'Request failed: ceph osd', e)


@router.get("/{host_id}/nodes/{node}/ceph/disks")
def ceph_candidate_disks(host_id: int, node: str, db: Session = Depends(get_db),
                         current_user=Depends(get_current_user)):
    """Disks on a node, each marked `eligible` for a new OSD or with the `reason` it is not."""
    from app.services import ceph as ceph_svc
    host = _get_host(host_id, db)
    try:
        disks = _pve(host).nodes(node).disks.list.get(**{"include-partitions": 0})
    except Exception as e:
        raise api_error(500, 'Request failed: ceph candidate disks', e)
    return ceph_svc.classify_disks(disks)


@router.post("/{host_id}/nodes/{node}/ceph/osd")
def create_ceph_osd(host_id: int, node: str, body: CephOsdCreateRequest, request: Request,
                    db: Session = Depends(get_db), current_user=Depends(require_admin)):
    """Create an OSD on an unused disk (POST nodes/{node}/ceph/osd). Returns the task UPID."""
    from app.services import ceph as ceph_svc
    action = "ceph_osd_create"
    params = {"dev": body.dev}
    for key, value in (("db_dev", body.db_dev), ("wal_dev", body.wal_dev)):
        if value:
            params[key] = value
    for path in params.values():
        if not ceph_svc.DEVPATH_RE.match(path):
            _ceph_refuse(request, db, current_user, action, host_id, node,
                         f"{path} is not a device path (expected /dev/...)", status=400)
    if body.db_dev_size is not None:
        if not body.db_dev:
            _ceph_refuse(request, db, current_user, action, host_id, node, "db_dev_size needs db_dev", status=400)
        params["db_dev_size"] = body.db_dev_size
    if body.wal_dev_size is not None:
        if not body.wal_dev:
            _ceph_refuse(request, db, current_user, action, host_id, node, "wal_dev_size needs wal_dev", status=400)
        params["wal_dev_size"] = body.wal_dev_size
    if body.encrypted:
        params["encrypted"] = 1
    if body.crush_device_class:
        if not ceph_svc.DEVICE_CLASS_RE.match(body.crush_device_class):
            _ceph_refuse(request, db, current_user, action, host_id, node,
                         "crush_device_class may only contain letters, digits, '-' and '_'", status=400)
        params["crush-device-class"] = body.crush_device_class
    host = _get_host(host_id, db)
    pve = _pve(host)
    try:
        disks = pve.nodes(node).disks.list.get(**{"include-partitions": 0})
    except Exception as e:
        _ceph_fail(request, db, current_user, action, host_id, node, e, **params)
    problem = ceph_svc.osd_create_problem(disks, body.dev, body.db_dev, body.wal_dev)
    if problem:
        _ceph_refuse(request, db, current_user, action, host_id, node, problem, **params)
    try:
        result = pve.nodes(node).ceph.osd.post(**params)
    except Exception as e:
        _ceph_fail(request, db, current_user, action, host_id, node, e, **params)
    _ceph_audit(request, db, current_user, action, host_id, node, upid=result, **params)
    return _ceph_task(result, host_id, node, current_user, f"{body.dev} on {node}")


@router.delete("/{host_id}/nodes/{node}/ceph/osd/{osdid}")
def destroy_ceph_osd(host_id: int, node: str, osdid: int, request: Request,
                     confirm: str = "", cleanup: bool = False,
                     db: Session = Depends(get_db), current_user=Depends(require_admin)):
    """Destroy an OSD that is already OUT and DOWN (DELETE nodes/{node}/ceph/osd/{osdid}).

    `confirm` must be "osd.<id>". `cleanup` also wipes the disk's partition table and LVM.
    """
    from app.services import ceph as ceph_svc
    action = "ceph_osd_destroy"
    details = {"osdid": osdid, "cleanup": cleanup}
    if confirm != f"osd.{osdid}":
        _ceph_refuse(request, db, current_user, action, host_id, node,
                     f"Type osd.{osdid} to confirm destroying this OSD.", status=400, **details)
    host = _get_host(host_id, db)
    pve = _pve(host)
    try:
        tree = pve.nodes(node).ceph.osd.get()
    except Exception as e:
        _ceph_fail(request, db, current_user, action, host_id, node, e, **details)
    problem = ceph_svc.osd_destroy_problem(tree, osdid, node)
    if problem:
        _ceph_refuse(request, db, current_user, action, host_id, node, problem, **details)
    safety = _cmd_safety(pve, node, "osd", osdid, "destroy")
    if safety is not None and not safety[0]:
        _ceph_refuse(request, db, current_user, action, host_id, node,
                     f"Ceph reports osd.{osdid} is not safe to destroy yet: {safety[1] or 'data still depends on it'}. "
                     f"Wait for recovery to finish (all PGs active+clean) and try again.", **details)
    try:
        result = pve.nodes(node).ceph.osd(osdid).delete(cleanup=1 if cleanup else 0)
    except Exception as e:
        _ceph_fail(request, db, current_user, action, host_id, node, e, **details)
    _ceph_audit(request, db, current_user, action, host_id, node, upid=result, **details)
    return _ceph_task(result, host_id, node, current_user, f"osd.{osdid} on {node}")


@router.get("/{host_id}/nodes/{node}/ceph/mon")
def ceph_mon(host_id: int, node: str, db: Session = Depends(get_db),
             current_user=Depends(get_current_user)):
    """List Ceph monitors."""
    host = _get_host(host_id, db)
    try:
        return _pve(host).nodes(node).ceph.mon.get()
    except Exception as e:
        raise api_error(500, 'Request failed: ceph mon', e)


@router.post("/{host_id}/nodes/{node}/ceph/mon/{monid}")
def create_ceph_mon(host_id: int, node: str, monid: str, request: Request,
                    body: CephNamedCreateRequest = Body(default=CephNamedCreateRequest()),
                    db: Session = Depends(get_db), current_user=Depends(require_admin)):
    """Create a monitor (and, if none exists yet, a manager) on this node. Returns the task UPID."""
    from app.services import ceph as ceph_svc
    action = "ceph_mon_create"
    if not ceph_svc.valid_name(monid):
        _ceph_refuse(request, db, current_user, action, host_id, node, "Invalid monitor id", status=400)
    params = {}
    if body.mon_address:
        try:
            import ipaddress
            for a in body.mon_address.split(","):
                ipaddress.ip_address(a.strip())
        except ValueError:
            _ceph_refuse(request, db, current_user, action, host_id, node,
                         "mon_address must be one or more IP addresses", status=400)
        params["mon-address"] = body.mon_address
    host = _get_host(host_id, db)
    pve = _pve(host)
    try:
        mons = pve.nodes(node).ceph.mon.get()
    except Exception:
        mons = []   # no monitor yet: the list can fail before the first one exists
    if any(isinstance(m, dict) and m.get("name") == monid for m in mons or []):
        _ceph_refuse(request, db, current_user, action, host_id, node, f"Monitor {monid} already exists.", monid=monid)
    try:
        result = pve.nodes(node).ceph.mon(monid).post(**params)
    except Exception as e:
        _ceph_fail(request, db, current_user, action, host_id, node, e, monid=monid, **params)
    _ceph_audit(request, db, current_user, action, host_id, node, upid=result, monid=monid, **params)
    return _ceph_task(result, host_id, node, current_user, f"mon.{monid}")


@router.delete("/{host_id}/nodes/{node}/ceph/mon/{monid}")
def destroy_ceph_mon(host_id: int, node: str, monid: str, request: Request,
                     db: Session = Depends(get_db), current_user=Depends(require_admin)):
    """Remove a monitor, unless it is the last one or its removal would break quorum."""
    from app.services import ceph as ceph_svc
    action = "ceph_mon_destroy"
    host = _get_host(host_id, db)
    pve = _pve(host)
    try:
        mons = pve.nodes(node).ceph.mon.get()
    except Exception as e:
        _ceph_fail(request, db, current_user, action, host_id, node, e, monid=monid)
    problem = ceph_svc.mon_removal_problem(mons, monid, node)
    if problem:
        _ceph_refuse(request, db, current_user, action, host_id, node, problem, monid=monid)
    safety = _cmd_safety(pve, node, "mon", monid, "destroy")
    if safety is not None and not safety[0]:
        _ceph_refuse(request, db, current_user, action, host_id, node,
                     f"Ceph reports monitor {monid} cannot be removed safely: {safety[1] or 'quorum would be lost'}.",
                     monid=monid)
    try:
        result = pve.nodes(node).ceph.mon(monid).delete()
    except Exception as e:
        _ceph_fail(request, db, current_user, action, host_id, node, e, monid=monid)
    _ceph_audit(request, db, current_user, action, host_id, node, upid=result, monid=monid)
    return _ceph_task(result, host_id, node, current_user, f"mon.{monid}")


@router.get("/{host_id}/nodes/{node}/ceph/mgr")
def ceph_mgr(host_id: int, node: str, db: Session = Depends(get_db),
             current_user=Depends(get_current_user)):
    """List Ceph managers."""
    host = _get_host(host_id, db)
    try:
        return _pve(host).nodes(node).ceph.mgr.get()
    except Exception as e:
        raise api_error(500, 'Request failed: ceph mgr', e)


@router.post("/{host_id}/nodes/{node}/ceph/mgr/{mgrid}")
def create_ceph_mgr(host_id: int, node: str, mgrid: str, request: Request,
                    db: Session = Depends(get_db), current_user=Depends(require_admin)):
    """Create a manager on this node. Returns the task UPID."""
    from app.services import ceph as ceph_svc
    action = "ceph_mgr_create"
    if not ceph_svc.valid_name(mgrid):
        _ceph_refuse(request, db, current_user, action, host_id, node, "Invalid manager id", status=400)
    host = _get_host(host_id, db)
    pve = _pve(host)
    try:
        mgrs = pve.nodes(node).ceph.mgr.get()
    except Exception:
        mgrs = []
    if any(isinstance(m, dict) and m.get("name") == mgrid for m in mgrs or []):
        _ceph_refuse(request, db, current_user, action, host_id, node, f"Manager {mgrid} already exists.", mgrid=mgrid)
    try:
        result = pve.nodes(node).ceph.mgr(mgrid).post()
    except Exception as e:
        _ceph_fail(request, db, current_user, action, host_id, node, e, mgrid=mgrid)
    _ceph_audit(request, db, current_user, action, host_id, node, upid=result, mgrid=mgrid)
    return _ceph_task(result, host_id, node, current_user, f"mgr.{mgrid}")


@router.delete("/{host_id}/nodes/{node}/ceph/mgr/{mgrid}")
def destroy_ceph_mgr(host_id: int, node: str, mgrid: str, request: Request,
                     db: Session = Depends(get_db), current_user=Depends(require_admin)):
    """Remove a manager, unless it is the last one."""
    from app.services import ceph as ceph_svc
    action = "ceph_mgr_destroy"
    host = _get_host(host_id, db)
    pve = _pve(host)
    try:
        mgrs = pve.nodes(node).ceph.mgr.get()
    except Exception as e:
        _ceph_fail(request, db, current_user, action, host_id, node, e, mgrid=mgrid)
    problem = ceph_svc.mgr_removal_problem(mgrs, mgrid, node)
    if problem:
        _ceph_refuse(request, db, current_user, action, host_id, node, problem, mgrid=mgrid)
    try:
        result = pve.nodes(node).ceph.mgr(mgrid).delete()
    except Exception as e:
        _ceph_fail(request, db, current_user, action, host_id, node, e, mgrid=mgrid)
    _ceph_audit(request, db, current_user, action, host_id, node, upid=result, mgrid=mgrid)
    return _ceph_task(result, host_id, node, current_user, f"mgr.{mgrid}")


@router.get("/{host_id}/nodes/{node}/ceph/mds")
def ceph_mds(host_id: int, node: str, db: Session = Depends(get_db),
             current_user=Depends(get_current_user)):
    """List Ceph metadata servers."""
    host = _get_host(host_id, db)
    try:
        return _pve(host).nodes(node).ceph.mds.get()
    except Exception as e:
        raise api_error(500, 'Request failed: ceph mds', e)


@router.post("/{host_id}/nodes/{node}/ceph/mds/{name}")
def create_ceph_mds(host_id: int, node: str, name: str, request: Request,
                    body: CephNamedCreateRequest = Body(default=CephNamedCreateRequest()),
                    db: Session = Depends(get_db), current_user=Depends(require_admin)):
    """Create a metadata server on this node. Returns the task UPID."""
    from app.services import ceph as ceph_svc
    action = "ceph_mds_create"
    if not ceph_svc.valid_name(name):
        _ceph_refuse(request, db, current_user, action, host_id, node, "Invalid MDS name", status=400)
    host = _get_host(host_id, db)
    pve = _pve(host)
    try:
        mdss = pve.nodes(node).ceph.mds.get()
    except Exception:
        mdss = []
    if any(isinstance(m, dict) and m.get("name") == name for m in mdss or []):
        _ceph_refuse(request, db, current_user, action, host_id, node, f"Metadata server {name} already exists.",
                     name=name)
    params = {"hotstandby": 1} if body.hotstandby else {}
    try:
        result = pve.nodes(node).ceph.mds(name).post(**params)
    except Exception as e:
        _ceph_fail(request, db, current_user, action, host_id, node, e, name=name)
    _ceph_audit(request, db, current_user, action, host_id, node, upid=result, name=name, **params)
    return _ceph_task(result, host_id, node, current_user, f"mds.{name}")


@router.delete("/{host_id}/nodes/{node}/ceph/mds/{name}")
def destroy_ceph_mds(host_id: int, node: str, name: str, request: Request,
                     db: Session = Depends(get_db), current_user=Depends(require_admin)):
    """Remove a metadata server, unless it is the last one serving an existing CephFS."""
    from app.services import ceph as ceph_svc
    action = "ceph_mds_destroy"
    host = _get_host(host_id, db)
    pve = _pve(host)
    try:
        mdss = pve.nodes(node).ceph.mds.get()
        filesystems = pve.nodes(node).ceph.fs.get()
    except Exception as e:
        _ceph_fail(request, db, current_user, action, host_id, node, e, name=name)
    problem = ceph_svc.mds_removal_problem(mdss, filesystems, name, node)
    if problem:
        _ceph_refuse(request, db, current_user, action, host_id, node, problem, name=name)
    try:
        result = pve.nodes(node).ceph.mds(name).delete()
    except Exception as e:
        _ceph_fail(request, db, current_user, action, host_id, node, e, name=name)
    _ceph_audit(request, db, current_user, action, host_id, node, upid=result, name=name)
    return _ceph_task(result, host_id, node, current_user, f"mds.{name}")


@router.get("/{host_id}/nodes/{node}/ceph/fs")
def ceph_fs(host_id: int, node: str, db: Session = Depends(get_db),
            current_user=Depends(get_current_user)):
    """List CephFS filesystems."""
    host = _get_host(host_id, db)
    try:
        return _pve(host).nodes(node).ceph.fs.get()
    except Exception as e:
        raise api_error(500, 'Request failed: ceph fs', e)


@router.post("/{host_id}/nodes/{node}/ceph/fs/{name}")
def create_ceph_fs(host_id: int, node: str, name: str, request: Request,
                   body: CephFsCreateRequest = Body(default=CephFsCreateRequest()),
                   db: Session = Depends(get_db), current_user=Depends(require_admin)):
    """Create a CephFS (data + metadata pools), optionally adding it as PVE storage. Returns the task UPID."""
    from app.services import ceph as ceph_svc
    action = "ceph_fs_create"
    if not ceph_svc.valid_name(name):
        _ceph_refuse(request, db, current_user, action, host_id, node, "Invalid filesystem name", status=400)
    params = {"add-storage": 1 if body.add_storage else 0}
    if body.pg_num is not None:
        params["pg_num"] = body.pg_num
    host = _get_host(host_id, db)
    pve = _pve(host)
    try:
        mdss = pve.nodes(node).ceph.mds.get()
        filesystems = pve.nodes(node).ceph.fs.get()
    except Exception as e:
        _ceph_fail(request, db, current_user, action, host_id, node, e, name=name)
    problem = ceph_svc.fs_create_problem(mdss, filesystems, name)
    if problem:
        _ceph_refuse(request, db, current_user, action, host_id, node, problem, name=name)
    try:
        result = pve.nodes(node).ceph.fs(name).post(**params)
    except Exception as e:
        _ceph_fail(request, db, current_user, action, host_id, node, e, name=name, **params)
    _ceph_audit(request, db, current_user, action, host_id, node, upid=result, name=name, **params)
    return _ceph_task(result, host_id, node, current_user, f"CephFS {name}")


@router.delete("/{host_id}/nodes/{node}/ceph/fs/{name}")
def destroy_ceph_fs(host_id: int, node: str, name: str, request: Request,
                    confirm: str = "", remove_pools: bool = False, remove_storages: bool = False,
                    db: Session = Depends(get_db), current_user=Depends(require_admin)):
    """Destroy a CephFS (DELETE nodes/{node}/ceph/fs/{name}). `confirm` must be the filesystem name.

    Proxmox refuses while the filesystem is still mounted or served by an MDS.
    """
    action = "ceph_fs_destroy"
    details = {"name": name, "remove_pools": remove_pools, "remove_storages": remove_storages}
    if confirm != name:
        _ceph_refuse(request, db, current_user, action, host_id, node,
                     f"Type the filesystem name ({name}) to confirm destroying it.", status=400, **details)
    host = _get_host(host_id, db)
    pve = _pve(host)
    try:
        filesystems = pve.nodes(node).ceph.fs.get()
    except Exception as e:
        _ceph_fail(request, db, current_user, action, host_id, node, e, **details)
    if not any(isinstance(f, dict) and f.get("name") == name for f in filesystems or []):
        _ceph_refuse(request, db, current_user, action, host_id, node, f"CephFS {name} does not exist.",
                     status=404, **details)
    try:
        result = pve.nodes(node).ceph.fs(name).delete(**{
            "remove-pools": 1 if remove_pools else 0,
            "remove-storages": 1 if remove_storages else 0,
        })
    except Exception as e:
        _ceph_fail(request, db, current_user, action, host_id, node, e, **details)
    _ceph_audit(request, db, current_user, action, host_id, node, upid=result, **details)
    return _ceph_task(result, host_id, node, current_user, f"CephFS {name}")


@router.get("/{host_id}/nodes/{node}/ceph/pools")
def ceph_pools(host_id: int, node: str, db: Session = Depends(get_db),
               current_user=Depends(get_current_user)):
    """List Ceph pools."""
    host = _get_host(host_id, db)
    try:
        return _pool_api(_pve(host), node, "get")
    except Exception as e:
        raise api_error(500, 'Request failed: ceph pools', e)


@router.post("/{host_id}/nodes/{node}/ceph/pools")
def create_ceph_pool(host_id: int, node: str, request: Request, data: dict = Body(default={}),
                     db: Session = Depends(get_db),
                     current_user=Depends(require_admin)):
    """Create a new Ceph pool."""
    host = _get_host(host_id, db)
    if not data.get("name"):
        raise HTTPException(status_code=400, detail="'name' is required")
    try:
        result = _pool_api(_pve(host), node, "post", **data)
    except Exception as e:
        _ceph_fail(request, db, current_user, "ceph_pool_create", host_id, node, e, params=data)
    _ceph_audit(request, db, current_user, "ceph_pool_create", host_id, node, upid=result, params=data)
    return _ceph_task(result, host_id, node, current_user, f"pool {data.get('name')}")


@router.delete("/{host_id}/nodes/{node}/ceph/pools/{pool}")
def delete_ceph_pool(host_id: int, node: str, pool: str, request: Request,
                     confirm: str = "", remove_storages: bool = False,
                     db: Session = Depends(get_db),
                     current_user=Depends(require_admin)):
    """Delete a Ceph pool and all data in it. `confirm` must be the pool name."""
    action = "ceph_pool_destroy"
    details = {"pool": pool, "remove_storages": remove_storages}
    if confirm != pool:
        _ceph_refuse(request, db, current_user, action, host_id, node,
                     f"Type the pool name ({pool}) to confirm deleting it.", status=400, **details)
    host = _get_host(host_id, db)
    params = {"remove_storages": 1} if remove_storages else {}
    try:
        result = _pool_api(_pve(host), node, "delete", pool, **params)
    except Exception as e:
        _ceph_fail(request, db, current_user, action, host_id, node, e, **details)
    _ceph_audit(request, db, current_user, action, host_id, node, upid=result, **details)
    return _ceph_task(result, host_id, node, current_user, f"pool {pool}")


@router.post("/{host_id}/nodes/{node}/ceph/osd/{osdid}/{action}")
def ceph_osd_action(host_id: int, node: str, osdid: int, action: str, request: Request,
                    db: Session = Depends(get_db),
                    current_user=Depends(require_admin)):
    """Act on an OSD: in, out, start, stop, scrub.

    Proxmox has no "up"/"down" endpoints; they are accepted as aliases of
    start/stop (the OSD daemon), which is what marks an OSD up or down.
    """
    from app.services import ceph as ceph_svc
    aliases = {"up": "start", "down": "stop"}
    allowed = {"in", "out", "start", "stop", "scrub", "up", "down"}
    if action not in allowed:
        raise HTTPException(status_code=400, detail=f"Invalid action. Allowed: {sorted(allowed)}")
    op = aliases.get(action, action)
    audit_action = f"ceph_osd_{op}"
    host = _get_host(host_id, db)
    pve = _pve(host)
    if op in ("start", "stop"):
        try:
            tree = pve.nodes(node).ceph.osd.get()
        except Exception as e:
            _ceph_fail(request, db, current_user, audit_action, host_id, node, e, osdid=osdid)
        problem = ceph_svc.osd_stop_problem(tree, osdid, node)
        if problem:
            _ceph_refuse(request, db, current_user, audit_action, host_id, node, problem, osdid=osdid)
        if op == "stop":
            safety = _cmd_safety(pve, node, "osd", osdid, "stop")
            if safety is not None and not safety[0]:
                _ceph_refuse(request, db, current_user, audit_action, host_id, node,
                             f"Ceph reports stopping osd.{osdid} now would make data unavailable: "
                             f"{safety[1] or 'not ok-to-stop'}. Mark it out and wait for recovery first.",
                             osdid=osdid)
    try:
        if op in ("start", "stop"):
            result = getattr(pve.nodes(node).ceph, op).post(service=f"osd.{osdid}")
        else:
            result = getattr(pve.nodes(node).ceph.osd(osdid), op).post()
    except Exception as e:
        _ceph_fail(request, db, current_user, audit_action, host_id, node, e, osdid=osdid)
    _ceph_audit(request, db, current_user, audit_action, host_id, node, upid=result, osdid=osdid)
    return _ceph_task(result, host_id, node, current_user, f"osd.{osdid} on {node}")


# ── APT / Package updates ──────────────────────────────────────────────────────

@router.get("/{host_id}/nodes/{node}/apt/update")
def apt_list_updates(host_id: int, node: str, db: Session = Depends(get_db),
                     current_user=Depends(get_current_user)):
    """List available package updates on a node."""
    host = _get_host(host_id, db)
    cache_key = f"pve:{host_id}:nodes/{node}/apt/update"
    cached = pve_cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        result = _pve(host).nodes(node).apt.update.get()
        pve_cache.set(cache_key, result, ttl=120)
        return result
    except Exception as e:
        raise api_error(500, 'Request failed: apt list updates', e)


@router.post("/{host_id}/nodes/{node}/apt/update")
def apt_refresh_packages(host_id: int, node: str, db: Session = Depends(get_db),
                         current_user=Depends(require_operator)):
    """Refresh package list (apt-get update) on a node."""
    host = _get_host(host_id, db)
    try:
        upid = _pve(host).nodes(node).apt.update.post()
        pve_cache.clear_prefix(f"pve:{host_id}:nodes/{node}/apt")
        task_tracker.register(
            upid, host_id, node,
            f"APT refresh packages on {node}",
            user_id=getattr(current_user, "id", None),
            task_type="aptupdate",
        )
        return {"upid": upid}
    except Exception as e:
        raise api_error(500, 'Request failed: apt refresh packages', e)


@router.post("/{host_id}/nodes/{node}/apt/upgrade")
def apt_upgrade_all(host_id: int, node: str, data: dict = Body(default={}),
                    db: Session = Depends(get_db),
                    current_user=Depends(require_admin)):
    """Upgrade packages on a node (used by the node detail page).

    If 'packages' is provided in the request body (list of package names),
    only those packages are upgraded. Otherwise all packages are upgraded
    (dist-upgrade). Proxmox has no API for this, so it runs apt-get over SSH
    as a background job (services/host_upgrade.py); `upid` is that job's id,
    answered by the task status/log routes above.
    """
    from app.services import host_upgrade
    host = _get_host(host_id, db)
    try:
        packages = host_upgrade.normalize_packages((data or {}).get("packages"))
        job = host_upgrade.start_pve_upgrade(
            _pve(host), host, node, packages, user_id=getattr(current_user, "id", None))
    except host_upgrade.UpgradeError as e:
        raise api_error(e.status_code, 'Request failed: apt upgrade all', e)
    except Exception as e:
        raise api_error(500, 'Request failed: apt upgrade all', e)
    pve_cache.clear_prefix(f"pve:{host_id}:nodes/{node}/apt")
    return {"upid": job["id"]}


@router.get("/{host_id}/nodes/{node}/apt/versions")
def apt_installed_versions(host_id: int, node: str, db: Session = Depends(get_db),
                           current_user=Depends(get_current_user)):
    """Get currently installed Proxmox package versions."""
    host = _get_host(host_id, db)
    cache_key = f"pve:{host_id}:nodes/{node}/apt/versions"
    cached = pve_cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        result = _pve(host).nodes(node).apt.versions.get()
        pve_cache.set(cache_key, result, ttl=300)
        return result
    except Exception as e:
        raise api_error(500, 'Request failed: apt installed versions', e)


# ── Hardware info ──────────────────────────────────────────────────────────────

@router.get("/{host_id}/nodes/{node}/hardware/pci")
def list_pci_devices(host_id: int, node: str, db: Session = Depends(get_db),
                     current_user=Depends(get_current_user)):
    """List PCI devices on a node (passthrough candidates)."""
    host = _get_host(host_id, db)
    cache_key = f"pve:{host_id}:nodes/{node}/hardware/pci"
    cached = pve_cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        result = _pve(host).nodes(node).hardware.pci.get()
        pve_cache.set(cache_key, result, ttl=300)
        return result
    except Exception as e:
        raise api_error(500, 'Could not list pci devices', e)


@router.get("/{host_id}/nodes/{node}/hardware/usb")
def list_usb_devices(host_id: int, node: str, db: Session = Depends(get_db),
                     current_user=Depends(get_current_user)):
    """List USB devices on a node."""
    host = _get_host(host_id, db)
    cache_key = f"pve:{host_id}:nodes/{node}/hardware/usb"
    cached = pve_cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        result = _pve(host).nodes(node).hardware.usb.get()
        pve_cache.set(cache_key, result, ttl=300)
        return result
    except Exception as e:
        raise api_error(500, 'Could not list usb devices', e)


@router.get("/{host_id}/nodes/{node}/hardware/pci/{pciid}")
def get_pci_device_detail(host_id: int, node: str, pciid: str,
                          db: Session = Depends(get_db),
                          current_user=Depends(get_current_user)):
    """Get PCI device detail including IOMMU group members."""
    host = _get_host(host_id, db)
    cache_key = f"pve:{host_id}:nodes/{node}/hardware/pci/{pciid}"
    cached = pve_cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        result = _pve(host).nodes(node).hardware.pci(pciid).get()
        pve_cache.set(cache_key, result, ttl=120)
        return result
    except Exception as e:
        raise api_error(500, 'Could not get pci device detail', e)


@router.get("/{host_id}/nodes/{node}/hardware/pci/{pciid}/mdev")
def list_pci_mdev_types(host_id: int, node: str, pciid: str,
                        db: Session = Depends(get_db),
                        current_user=Depends(get_current_user)):
    """List mediated device (vGPU) types available for a PCI device."""
    host = _get_host(host_id, db)
    cache_key = f"pve:{host_id}:nodes/{node}/hardware/pci/{pciid}/mdev"
    cached = pve_cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        result = _pve(host).nodes(node).hardware.pci(pciid).mdev.get()
        pve_cache.set(cache_key, result, ttl=300)
        return result
    except Exception as e:
        raise api_error(500, 'Could not list pci mdev types', e)


# ── Node power (Proxmox OS-level: shutdown / reboot) ─────────────────────────
@router.post("/{host_id}/nodes/{node}/status/{command}")
def node_power_command(
    host_id: int,
    node: str,
    command: str,
    db: Session = Depends(get_db),
    current_user=Depends(require_admin),
):
    """Run a Proxmox OS-level power command on a node.

    Valid commands: `shutdown`, `reboot`. These go through `pvesh
    /nodes/{node}/status` and trigger the OS to halt/reboot — distinct from
    iDRAC/BMC-level power actions, which work even when the OS is unresponsive.
    """
    if command not in ("shutdown", "reboot"):
        raise HTTPException(status_code=400, detail=f"Invalid command '{command}'")
    host = _get_host(host_id, db)
    try:
        _pve(host).nodes(node).status.post(command=command)
        logger.info('PVE node %s on host %s by %s', log_safe(command), log_safe(host_id), log_safe(current_user.username))
        return {"status": "success", "command": command, "node": node}
    except Exception as e:
        raise api_error(502, 'Proxmox error', e)

"""Mark Depl0y VM records whose Proxmox VM no longer exists.

Depl0y keeps a `virtual_machines` row for every deployment, including failed
attempts, and nothing removed the row when the VM was later deleted in Proxmox
or its VMID was reused by another VM. Such rows were still shown as running,
counted on the dashboard, and the scheduled update checks logged in over SSH
to whatever machine now held their IP address.

This job compares the records of each host with that host's live VM list and
sets `missing_since` on records that no longer correspond to a VM (and clears
it if one does again). Records are never deleted here.

At most one record per live VMID corresponds to the VM: the newest record,
preferring ones that did not fail, among
  * the records whose name matches the VM's (case-insensitive), or, if none
    does (the VM may have been renamed in Proxmox),
  * the records created no later than a day after the VM.
The VM's creation time comes from its `meta: ctime`. Proxmox copies that on
clone and restore, so it can be older than the VM but never newer: a VM
created after a record proves the VMID was reused, while an older ctime proves
nothing and the record is kept.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Dict, Iterable, List, Optional, Set

from app.models.database import ProxmoxHost, VirtualMachine, VMStatus
from app.core.timeutil import utcnow, utcfromtimestamp

logger = logging.getLogger(__name__)

# A deployment that is still being created may not exist in Proxmox yet.
CREATING_GRACE = timedelta(hours=6)


REUSE_SLACK = timedelta(days=1)


def stale_record_ids(records: Iterable, live_names: Dict[int, str], now: datetime,
                     live_ctimes: Optional[Dict[int, datetime]] = None) -> Set[int]:
    """Return the ids of records that do not correspond to a live VM.

    `records` need .id, .vmid, .name, .status, .created_at; `live_names` maps
    each VMID on the host to the VM's current name; `live_ctimes` gives the
    creation time of VMs whose name matches none of their records."""
    live_ctimes = live_ctimes or {}
    by_vmid: Dict[int, List] = {}
    stale: Set[int] = set()
    for r in records:
        if r.vmid is None:
            continue
        if r.status in (VMStatus.CREATING, VMStatus.DELETING) and r.created_at and \
                now - r.created_at < CREATING_GRACE:
            continue
        if r.vmid not in live_names:
            stale.add(r.id)
            continue
        by_vmid.setdefault(r.vmid, []).append(r)

    for vmid, recs in by_vmid.items():
        live = (live_names[vmid] or "").strip().lower()
        candidates = [r for r in recs if (r.name or "").strip().lower() == live]
        if not candidates:
            ctime = live_ctimes.get(vmid)
            candidates = [r for r in recs
                          if ctime is None or r.created_at is None or ctime <= r.created_at + REUSE_SLACK]
        keep = set()
        if candidates:
            ok = [r for r in candidates if r.status != VMStatus.ERROR] or candidates
            keep.add(max(ok, key=lambda r: (r.created_at or datetime.min, r.id)).id)
        stale.update(r.id for r in recs if r.id not in keep)
    return stale


def vmids_needing_ctime(records: Iterable, live_names: Dict[int, str]) -> Set[int]:
    """Live VMIDs that have records but none with the VM's name."""
    names: Dict[int, Set[str]] = {}
    for r in records:
        if r.vmid in live_names:
            names.setdefault(r.vmid, set()).add((r.name or "").strip().lower())
    return {v for v, n in names.items() if (live_names[v] or "").strip().lower() not in n}


def _live_vms(host: ProxmoxHost):
    """(service, {vmid: (name, node)}) for every QEMU VM on the host. Raises if unavailable."""
    from app.services.proxmox import ProxmoxService

    svc = ProxmoxService(host)
    resources = svc.proxmox.cluster.resources.get(type="vm")
    if not isinstance(resources, list):
        raise RuntimeError("unexpected cluster/resources response")
    return svc, {int(r["vmid"]): (r.get("name") or "", r.get("node"))
                 for r in resources if r.get("type") == "qemu" and r.get("vmid") is not None}


def _vm_ctime(svc, node: str, vmid: int) -> Optional[datetime]:
    meta = (svc.proxmox.nodes(node).qemu(vmid).config.get() or {}).get("meta") or ""
    for part in meta.split(","):
        key, _, value = part.partition("=")
        if key.strip() == "ctime" and value.strip().isdigit():
            return utcfromtimestamp(int(value))
    return None


def reconcile_host(db, host: ProxmoxHost, live_names: Dict[int, str],
                   now: Optional[datetime] = None, ctime_lookup=None) -> Dict[str, int]:
    """ctime_lookup(vmid) -> creation time or None, asked only for VMIDs whose
    records all carry other names."""
    now = now or utcnow()
    records = db.query(VirtualMachine).filter(VirtualMachine.proxmox_host_id == host.id).all()
    ctimes = {}
    if ctime_lookup:
        for vmid in vmids_needing_ctime(records, live_names):
            try:
                ctimes[vmid] = ctime_lookup(vmid)
            except Exception as exc:
                logger.debug("No creation time for VMID %s: %s", vmid, exc)
    stale = stale_record_ids(records, live_names, now, ctimes)
    marked = cleared = 0
    for r in records:
        if r.id in stale and r.missing_since is None:
            r.missing_since = now
            marked += 1
        elif r.id not in stale and r.missing_since is not None and r.vmid in live_names:
            r.missing_since = None
            cleared += 1
    db.commit()
    if marked or cleared:
        logger.info("VM records on host '%s': %d marked missing, %d found again",
                    host.name, marked, cleared)
    return {"marked": marked, "cleared": cleared,
            "missing": sum(1 for r in records if r.missing_since is not None)}


def reconcile_all(db, now: Optional[datetime] = None) -> Dict[str, Dict[str, int]]:
    """Reconcile every active host whose VM list can be read; others are left alone."""
    out = {}
    for host in db.query(ProxmoxHost).filter(ProxmoxHost.is_active == True).all():  # noqa: E712
        try:
            svc, live = _live_vms(host)
        except Exception as exc:
            logger.warning("VM record check skipped for host '%s': %s", host.name, exc)
            continue
        names = {vmid: name for vmid, (name, _node) in live.items()}
        out[host.name] = reconcile_host(
            db, host, names, now, lambda vmid: _vm_ctime(svc, live[vmid][1], vmid))
    return out


def run_vm_record_reconcile():
    """Scheduler entry point."""
    from app.core.database import SessionLocal

    db = SessionLocal()
    try:
        reconcile_all(db)
    except Exception as exc:
        logger.error("VM record reconcile failed: %s", exc)
    finally:
        db.close()

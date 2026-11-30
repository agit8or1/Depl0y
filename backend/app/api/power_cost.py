"""Power draw and energy cost per node (standalone view of the AI-reports
power profiles / electricity rate, backed by BMC readings history)."""
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.auth import ensure_host_access, get_current_user, scope_to_hosts
from app.core.database import get_db
from app.models.database import ProxmoxNode, User
from app.services.power_usage import build_summary

router = APIRouter()


@router.get("/summary")
def power_cost_summary(
    host_id: Optional[int] = Query(None, description="Limit to one Proxmox host"),
    days: int = Query(30, ge=1, le=120, description="History window (BMC readings are kept 120 days)"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Per-node and total current draw, kWh and cost per day / 30-day month.

    Each figure carries its source: ``measured`` (BMC live reading or the
    time-weighted bmc_readings history) or ``estimated`` (idle/load profile
    interpolated on CPU utilisation). Nodes follow per-host access; PBS and
    standalone BMCs, which are not tied to a Proxmox host, are listed only
    when no host filter is given.
    """
    from app.api.idrac import bmc_status_cache

    q = scope_to_hosts(db.query(ProxmoxNode), ProxmoxNode.host_id, current_user, db)
    if host_id is not None:
        ensure_host_access(current_user, host_id, db)
        q = q.filter(ProxmoxNode.host_id == host_id)
    nodes = q.order_by(ProxmoxNode.host_id, ProxmoxNode.node_name).all()
    return build_summary(db, nodes, dict(bmc_status_cache), days=days,
                         include_other_bmcs=host_id is None)

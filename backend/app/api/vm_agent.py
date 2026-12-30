"""VM Agent API — push agent enrollment, registration, scan reporting, and management

Onboarding: an administrator issues a short-lived, single-use enrollment token
for one VM (POST /enrollments). The VM runs the install command, which calls
/register with that token and receives its own agent token. The VM the agent
belongs to comes from the enrollment, never from the request.
"""
import hashlib
import re
import secrets
from datetime import datetime, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.api.auth import ensure_host_access, require_admin, scope_to_hosts
from app.core.logsafe import log_safe
from app.core.errors import api_error
from app.core.errors import InvalidInput
from app.core.config import settings
from app.core.database import get_db
from app.models.database import (
    ScanSeverity,
    ScanStatus,
    ScanType,
    SystemSettings,
    VirtualMachine,
    VmAgent,
    VmAgentAction,
    VmAgentEnrollment,
    VmScanResult,
)
from app.core.timeutil import utcnow
from app.models import User, UserRole
import logging

logger = logging.getLogger(__name__)

router = APIRouter()

# Limits on what an agent can send. The request-body caps for these paths are
# enforced before parsing by BodySizeLimitMiddleware (see main.py).
MAX_SCANS_PER_REPORT = 10
MAX_RESULT_JSON = 256 * 1024
MAX_STORED_SCANS_PER_AGENT = 500
MIN_REPORT_INTERVAL_S = 10
ENROLLMENT_TTL_DEFAULT_MIN = 60
ENROLLMENT_TTL_MAX_MIN = 24 * 60
REGISTER_BODY_LIMIT = 16 * 1024
REPORT_BODY_LIMIT = 4 * 1024 * 1024

AGENT_VERSION = "1.2.0"
# Remediation: the agent asks for queued actions every POLL_INTERVAL_MIN
# minutes (systemd timer on the VM) and the server refuses faster polling.
POLL_INTERVAL_MIN = 5
MIN_POLL_INTERVAL_S = 30
ACTION_TTL_DEFAULT_H = 24
ACTION_TTL_MAX_H = 24
MAX_QUEUED_ACTIONS_PER_AGENT = 5
MAX_STORED_ACTIONS_PER_AGENT = 200
MAX_ACTION_OUTPUT = 16 * 1024          # characters stored per result
AGENT_MAX_ACTION_OUTPUT = 16000        # characters the agent sends (tail of the output)
ACTION_RESULT_BODY_LIMIT = 128 * 1024


# ---------------------------------------------------------------------------
# Pydantic schemas
# ---------------------------------------------------------------------------

class AgentRegisterRequest(BaseModel):
    hostname: str = Field(min_length=1, max_length=253)
    os_info: Optional[str] = Field(default=None, max_length=255)
    agent_version: Optional[str] = Field(default=None, max_length=50)
    # Optional cross-check only: it must match the VM the enrollment was issued for.
    vm_id: Optional[int] = None


class AgentRegisterResponse(BaseModel):
    agent_id: int
    token: str
    hostname: str
    vm_id: int


class ScanResultItem(BaseModel):
    scan_type: ScanType
    status: ScanStatus
    result_json: Optional[str] = Field(default=None, max_length=MAX_RESULT_JSON)
    summary: Optional[str] = Field(default=None, max_length=2000)
    severity: Optional[ScanSeverity] = ScanSeverity.INFO


class AgentReportRequest(BaseModel):
    hostname: Optional[str] = Field(default=None, max_length=253)
    os_info: Optional[str] = Field(default=None, max_length=255)
    agent_version: Optional[str] = Field(default=None, max_length=50)
    scans: List[ScanResultItem] = Field(max_length=MAX_SCANS_PER_REPORT)


class EnrollmentCreateRequest(BaseModel):
    vm_id: int
    ttl_minutes: int = Field(default=ENROLLMENT_TTL_DEFAULT_MIN, ge=5, le=ENROLLMENT_TTL_MAX_MIN)


class EnrollmentResponse(BaseModel):
    id: int
    vm_id: int
    vm_name: Optional[str]
    created_at: datetime
    expires_at: datetime
    used_at: Optional[datetime]
    agent_id: Optional[int]
    status: str  # pending | used | expired


class EnrollmentCreatedResponse(EnrollmentResponse):
    token: str
    install_command: str


class AgentResponse(BaseModel):
    id: int
    vm_id: Optional[int]
    hostname: Optional[str]
    os_info: Optional[str]
    agent_version: Optional[str]
    enabled: bool
    last_seen: Optional[datetime]
    registered_at: datetime
    scan_count: int
    remediation_enabled: bool = False
    # The agent's poll timer has checked in at least once (agent >= 1.2.0).
    last_poll_at: Optional[datetime] = None


class ScanResultResponse(BaseModel):
    id: int
    vm_agent_id: int
    scan_type: str
    status: str
    result_json: Optional[str]
    summary: Optional[str]
    severity: str
    scanned_at: datetime


class LinuxAgentSettings(BaseModel):
    enabled: bool
    ai_enabled: bool = False


class RemediationSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class ActionCreateRequest(BaseModel):
    # Only the action name: no command, arguments or other parameters.
    model_config = ConfigDict(extra="forbid")
    action: str = Field(max_length=160)
    ttl_hours: int = Field(default=ACTION_TTL_DEFAULT_H, ge=1, le=ACTION_TTL_MAX_H)


class ActionResponse(BaseModel):
    id: int
    agent_id: int
    action: str
    status: str  # queued | dispatched | succeeded | failed | rejected | cancelled | expired
    created_by: Optional[int]
    created_by_username: Optional[str] = None
    created_at: datetime
    expires_at: datetime
    dispatched_at: Optional[datetime]
    completed_at: Optional[datetime]
    exit_code: Optional[int]
    output: Optional[str]


class ActionResultRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action_id: int
    status: str = Field(pattern="^(succeeded|failed|rejected)$")
    exit_code: Optional[int] = Field(default=None, ge=-1000, le=1000)
    output: Optional[str] = Field(default=None, max_length=MAX_ACTION_OUTPUT)


# ---------------------------------------------------------------------------
# Remediation allow-list
# ---------------------------------------------------------------------------

SIMPLE_ACTIONS = ("apply_security_updates", "apply_all_updates", "reboot_if_required")
RESTART_PREFIX = "restart_service:"
# systemd unit name, ASCII only, cannot start with "-" (no option injection),
# no "/", whitespace, quotes or shell metacharacters. Checked with fullmatch.
_UNIT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,99}")
_NON_SERVICE_SUFFIXES = (".socket", ".target", ".timer", ".mount", ".automount", ".path",
                         ".slice", ".scope", ".device", ".swap")


def validate_action(action) -> str:
    """Return *action* if it is on the remediation allow-list, else raise ValueError.

    The agent applies the same check before running anything."""
    if not isinstance(action, str):
        raise InvalidInput("Action must be a string")
    if action in SIMPLE_ACTIONS:
        return action
    if action.startswith(RESTART_PREFIX):
        name = action[len(RESTART_PREFIX):]
        if (_UNIT_NAME.fullmatch(name) and ".." not in name
                and not name.endswith(_NON_SERVICE_SUFFIXES)):
            return action
        raise InvalidInput("Invalid service name: use a systemd service unit name such as nginx or nginx.service")
    raise InvalidInput("Action is not allowed. Allowed: " + ", ".join(SIMPLE_ACTIONS) + ", restart_service:<name>")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _bearer(authorization: Optional[str]) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Authorization header")
    token = authorization[len("Bearer "):].strip()
    if not token or len(token) > 256:
        raise HTTPException(status_code=401, detail="Missing or invalid Authorization header")
    return token


def _get_agent_by_token(authorization: str, db: Session) -> VmAgent:
    token = _bearer(authorization)
    agent = db.query(VmAgent).filter(VmAgent.token_hash == _hash_token(token), VmAgent.enabled == True).first()
    if not agent:
        raise HTTPException(status_code=401, detail="Invalid or revoked agent token")
    return agent


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _feature_enabled(db: Session) -> bool:
    row = db.query(SystemSettings).filter(SystemSettings.key == "linux_vm_agent_enabled").first()
    # Same default as GET /settings/linux-agent: off until an admin turns it on.
    return bool(row and row.value == "true")


def _require_feature(db: Session):
    if not _feature_enabled(db):
        raise HTTPException(status_code=403, detail="Linux VM agent feature is disabled")


def _audit(db: Session, action: str, request: Request, user_id=None, resource_id=None, **details):
    from app.api.audit import log_audit_event
    log_audit_event(db, action, user_id=user_id, resource_type="vm_agent", resource_id=resource_id,
                    details=details or None,
                    ip_address=request.client.host if request.client else None,
                    user_agent=request.headers.get("user-agent"))


def _get_depl0y_host() -> str:
    return getattr(settings, "DEPL0Y_HOST", "http://localhost")


def _agent_out(a: VmAgent) -> "AgentResponse":
    return AgentResponse(
        id=a.id, vm_id=a.vm_id, hostname=a.hostname, os_info=a.os_info,
        agent_version=a.agent_version, enabled=a.enabled, last_seen=a.last_seen,
        registered_at=a.registered_at, scan_count=len(a.scan_results),
        remediation_enabled=bool(a.remediation_enabled), last_poll_at=a.last_poll_at,
    )


def _agent_for_user(agent_id: int, user: User, db: Session) -> VmAgent:
    """The agent, if *user* may reach the Proxmox host of the VM it belongs to.
    Agents not tied to a known VM are visible to admins only."""
    agent = db.query(VmAgent).filter(VmAgent.id == agent_id).first()
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")
    if user.role != UserRole.ADMIN:
        vm = db.query(VirtualMachine).filter(VirtualMachine.id == agent.vm_id).first() if agent.vm_id else None
        ensure_host_access(user, vm.proxmox_host_id if vm else None, db)
    return agent


def _action_status(a: VmAgentAction, now: Optional[datetime] = None) -> str:
    if a.status == "queued" and a.expires_at <= (now or utcnow()):
        return "expired"
    return a.status


def _action_out(a: VmAgentAction, db: Session) -> "ActionResponse":
    user = db.query(User).filter(User.id == a.created_by).first() if a.created_by else None
    return ActionResponse(
        id=a.id, agent_id=a.agent_id, action=a.action, status=_action_status(a),
        created_by=a.created_by, created_by_username=user.username if user else None,
        created_at=a.created_at, expires_at=a.expires_at, dispatched_at=a.dispatched_at,
        completed_at=a.completed_at, exit_code=a.exit_code, output=a.output,
    )


def _enrollment_out(e: VmAgentEnrollment, db: Session) -> dict:
    vm = db.query(VirtualMachine).filter(VirtualMachine.id == e.vm_id).first()
    status = "used" if e.used_at else ("expired" if e.expires_at <= utcnow() else "pending")
    return dict(id=e.id, vm_id=e.vm_id, vm_name=vm.name if vm else None, created_at=e.created_at,
                expires_at=e.expires_at, used_at=e.used_at, agent_id=e.agent_id, status=status)


# ---------------------------------------------------------------------------
# Enrollment tokens (admin)
# ---------------------------------------------------------------------------

def _issue_enrollment(db: Session, request: Request, user: User, vm_id: int, ttl_minutes: int, agent_id: Optional[int] = None):
    """(row, token, install command). With `agent_id` the token re-installs that agent."""
    token = secrets.token_urlsafe(32)
    now = utcnow()
    e = VmAgentEnrollment(token_hash=_hash_token(token), vm_id=vm_id, created_by=user.id, agent_id=agent_id,
                          created_at=now, expires_at=now + timedelta(minutes=ttl_minutes))
    db.add(e)
    db.commit()
    db.refresh(e)
    _audit(db, "vm_agent_enrollment_created", request, user_id=user.id, resource_id=e.id,
           vm_id=vm_id, agent_id=agent_id, expires_at=e.expires_at.isoformat())
    return e, token, f"curl -fsSL '{_get_depl0y_host()}/api/v1/vm-agent/install.sh' | sudo bash -s -- '{token}'"


@router.post("/enrollments", response_model=EnrollmentCreatedResponse, status_code=201)
def create_enrollment(
    payload: EnrollmentCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Issue a single-use enrollment token bound to one VM. The token is shown once."""
    _require_feature(db)
    vm = db.query(VirtualMachine).filter(VirtualMachine.id == payload.vm_id).first()
    if not vm:
        raise HTTPException(status_code=404, detail="VM not found")
    e, token, command = _issue_enrollment(db, request, current_user, vm.id, payload.ttl_minutes)
    return EnrollmentCreatedResponse(**_enrollment_out(e, db), token=token, install_command=command)


@router.get("/enrollments", response_model=List[EnrollmentResponse])
def list_enrollments(db: Session = Depends(get_db), current_user: User = Depends(require_admin)):
    rows = db.query(VmAgentEnrollment).order_by(VmAgentEnrollment.created_at.desc()).limit(200).all()
    return [EnrollmentResponse(**_enrollment_out(e, db)) for e in rows]


@router.delete("/enrollments/{enrollment_id}")
def revoke_enrollment(
    enrollment_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Revoke an unused enrollment token."""
    e = db.query(VmAgentEnrollment).filter(VmAgentEnrollment.id == enrollment_id).first()
    if not e:
        raise HTTPException(status_code=404, detail="Enrollment not found")
    if e.used_at:
        raise HTTPException(status_code=409, detail="Enrollment already used; delete the agent instead")
    vm_id = e.vm_id
    db.delete(e)
    db.commit()
    _audit(db, "vm_agent_enrollment_revoked", request, user_id=current_user.id,
           resource_id=enrollment_id, vm_id=vm_id)
    return {"deleted": enrollment_id}


# ---------------------------------------------------------------------------
# Agent registration (enrollment-token auth)
# ---------------------------------------------------------------------------

_BAD_ENROLLMENT = "Invalid, expired or already used enrollment token"


@router.post("/register", response_model=AgentRegisterResponse, status_code=201)
def register_agent(
    payload: AgentRegisterRequest,
    request: Request,
    db: Session = Depends(get_db),
    authorization: Optional[str] = Header(default=None),
):
    """VM calls this once with its enrollment token and receives an agent token."""
    _require_feature(db)
    token_hash = _hash_token(_bearer(authorization))
    now = utcnow()

    e = db.query(VmAgentEnrollment).filter(VmAgentEnrollment.token_hash == token_hash).first()
    if not e or e.used_at or e.expires_at <= now:
        _audit(db, "vm_agent_register_rejected", request, reason="bad_token",
               enrollment_id=e.id if e else None)
        raise HTTPException(status_code=401, detail=_BAD_ENROLLMENT)
    if payload.vm_id is not None and payload.vm_id != e.vm_id:
        # Not consumed, so the VM it was issued for can still use it.
        _audit(db, "vm_agent_register_rejected", request, reason="vm_mismatch",
               enrollment_id=e.id, requested_vm_id=payload.vm_id, enrolled_vm_id=e.vm_id)
        raise HTTPException(status_code=403, detail="Enrollment token was issued for a different VM")
    enrollment_id, vm_id, reinstalled_id = e.id, e.vm_id, e.agent_id
    if not db.query(VirtualMachine).filter(VirtualMachine.id == vm_id).first():
        raise HTTPException(status_code=404, detail="VM not found")

    # Consume atomically: only one request can flip used_at from NULL.
    claimed = db.execute(
        update(VmAgentEnrollment)
        .where(VmAgentEnrollment.id == enrollment_id, VmAgentEnrollment.used_at.is_(None),
               VmAgentEnrollment.expires_at > now)
        .values(used_at=now)
        .execution_options(synchronize_session=False)
    ).rowcount
    if claimed != 1:
        db.rollback()
        _audit(db, "vm_agent_register_rejected", request, reason="reused", enrollment_id=enrollment_id)
        raise HTTPException(status_code=401, detail=_BAD_ENROLLMENT)

    token = secrets.token_urlsafe(32)
    agent = db.query(VmAgent).filter(VmAgent.id == reinstalled_id).first() if reinstalled_id else None
    if agent is None:
        agent = VmAgent(vm_id=vm_id, enabled=True, registered_at=now)
        db.add(agent)
    agent.token_hash = _hash_token(token)          # an earlier token of this agent stops working
    agent.hostname, agent.os_info, agent.agent_version = payload.hostname, payload.os_info, payload.agent_version
    db.flush()
    db.execute(update(VmAgentEnrollment).where(VmAgentEnrollment.id == enrollment_id)
               .values(agent_id=agent.id).execution_options(synchronize_session=False))
    db.commit()
    db.refresh(agent)
    _audit(db, "vm_agent_registered", request, resource_id=agent.id, vm_id=vm_id,
           enrollment_id=enrollment_id, hostname=payload.hostname)
    logger.info('VM agent registered: hostname=%s, agent_id=%s, vm_id=%s', log_safe(payload.hostname), log_safe(agent.id), log_safe(vm_id))
    return AgentRegisterResponse(agent_id=agent.id, token=token,
                                 hostname=agent.hostname or "", vm_id=vm_id)


# ---------------------------------------------------------------------------
# Agent scan report (bearer token auth)
# ---------------------------------------------------------------------------

@router.post("/report", status_code=200)
def report_scans(
    payload: AgentReportRequest,
    db: Session = Depends(get_db),
    authorization: Optional[str] = Header(default=None),
):
    """Agent POSTs scan results authenticated via Bearer token."""
    agent = _get_agent_by_token(authorization or "", db)
    _require_feature(db)

    now = utcnow()
    if agent.last_seen and (now - agent.last_seen).total_seconds() < MIN_REPORT_INTERVAL_S:
        raise HTTPException(status_code=429, detail="Reporting too often",
                            headers={"Retry-After": str(MIN_REPORT_INTERVAL_S)})

    agent.last_seen = now
    if payload.hostname:
        agent.hostname = payload.hostname
    if payload.os_info:
        agent.os_info = payload.os_info
    if payload.agent_version:
        agent.agent_version = payload.agent_version

    for scan in payload.scans:
        result = VmScanResult(
            vm_agent_id=agent.id,
            scan_type=scan.scan_type,
            status=scan.status,
            result_json=scan.result_json,
            summary=scan.summary,
            severity=scan.severity or ScanSeverity.INFO,
            scanned_at=now,
        )
        db.add(result)
    db.flush()

    # Keep each agent's stored history bounded.
    keep = (db.query(VmScanResult.id).filter(VmScanResult.vm_agent_id == agent.id)
            .order_by(VmScanResult.scanned_at.desc(), VmScanResult.id.desc())
            .limit(MAX_STORED_SCANS_PER_AGENT))
    db.query(VmScanResult).filter(
        VmScanResult.vm_agent_id == agent.id, VmScanResult.id.notin_(keep.scalar_subquery())
    ).delete(synchronize_session=False)

    db.commit()
    logger.info('Agent %s (%s) reported %s scan(s)', log_safe(agent.id), log_safe(agent.hostname), log_safe(len(payload.scans)))
    return {"received": len(payload.scans)}


# ---------------------------------------------------------------------------
# Remediation: agent side (bearer token auth, agent-initiated)
# ---------------------------------------------------------------------------

@router.get("/actions/pending")
def get_pending_actions(
    request: Request,
    db: Session = Depends(get_db),
    authorization: Optional[str] = Header(default=None),
):
    """The agent's poll: hands out at most one queued, unexpired action and
    marks it dispatched, so each action is delivered once."""
    agent = _get_agent_by_token(authorization or "", db)
    _require_feature(db)
    now = utcnow()
    if agent.last_poll_at and (now - agent.last_poll_at).total_seconds() < MIN_POLL_INTERVAL_S:
        raise HTTPException(status_code=429, detail="Polling too often",
                            headers={"Retry-After": str(MIN_POLL_INTERVAL_S)})
    agent.last_poll_at = now
    db.commit()
    if not agent.remediation_enabled:
        return {"remediation_enabled": False, "actions": []}

    candidates = (db.query(VmAgentAction)
                  .filter(VmAgentAction.agent_id == agent.id, VmAgentAction.status == "queued",
                          VmAgentAction.expires_at > now)
                  .order_by(VmAgentAction.created_at, VmAgentAction.id).limit(5).all())
    for a in candidates:
        # Claim atomically: only one poll can move it out of "queued".
        claimed = db.execute(
            update(VmAgentAction)
            .where(VmAgentAction.id == a.id, VmAgentAction.status == "queued", VmAgentAction.expires_at > now)
            .values(status="dispatched", dispatched_at=now)
            .execution_options(synchronize_session=False)
        ).rowcount
        db.commit()
        if claimed != 1:
            continue
        try:
            validate_action(a.action)  # defence in depth: never hand out anything else
        except ValueError:
            db.query(VmAgentAction).filter(VmAgentAction.id == a.id).update(
                {"status": "rejected", "completed_at": now, "output": "refused by server: not on the allow-list"},
                synchronize_session=False)
            db.commit()
            continue
        _audit(db, "vm_agent_action_dispatched", request, resource_id=agent.id,
               action_id=a.id, agent_action=a.action, vm_id=agent.vm_id)
        return {"remediation_enabled": True,
                "actions": [{"id": a.id, "action": a.action, "expires_at": a.expires_at.isoformat()}]}
    return {"remediation_enabled": True, "actions": []}


@router.post("/actions/result")
def report_action_result(
    payload: ActionResultRequest,
    request: Request,
    db: Session = Depends(get_db),
    authorization: Optional[str] = Header(default=None),
):
    """The agent reports the outcome of an action it was handed. Accepted
    once, and only for an action dispatched to this agent."""
    agent = _get_agent_by_token(authorization or "", db)
    _require_feature(db)
    a = db.query(VmAgentAction).filter(VmAgentAction.id == payload.action_id,
                                       VmAgentAction.agent_id == agent.id).first()
    if not a:
        raise HTTPException(status_code=404, detail="Action not found")
    now = utcnow()
    done = db.execute(
        update(VmAgentAction)
        .where(VmAgentAction.id == a.id, VmAgentAction.status == "dispatched")
        .values(status=payload.status, exit_code=payload.exit_code,
                output=(payload.output or "")[-MAX_ACTION_OUTPUT:], completed_at=now)
        .execution_options(synchronize_session=False)
    ).rowcount
    db.commit()
    if done != 1:
        raise HTTPException(status_code=409, detail="Action result already recorded or action not dispatched")
    _audit(db, "vm_agent_action_result", request, resource_id=agent.id, action_id=a.id,
           agent_action=a.action, status=payload.status, exit_code=payload.exit_code, vm_id=agent.vm_id)
    logger.info('Agent %s action %s (%s): %s (exit %s)', log_safe(agent.id), log_safe(a.id), log_safe(a.action), log_safe(payload.status), log_safe(payload.exit_code))
    return {"recorded": a.id, "status": payload.status}


# ---------------------------------------------------------------------------
# Install script (no user auth; holds no secret unless an agent token is given)
# ---------------------------------------------------------------------------

_REGISTER_SNIPPET = r'''ENROLL_TOKEN="${1:-$DEPL0Y_ENROLL_TOKEN}"
if [ -z "$ENROLL_TOKEN" ]; then
  echo "Usage: curl -fsSL '<depl0y>/api/v1/vm-agent/install.sh' | sudo bash -s -- <enrollment-token>" >&2
  exit 1
fi
AGENT_TOKEN=$(DEPL0Y_HOST="$DEPL0Y_HOST" ENROLL_TOKEN="$ENROLL_TOKEN" python3 - <<'REGISTER_EOF'
import json, os, socket, sys, urllib.request, urllib.error
body = json.dumps({"hostname": socket.gethostname()[:253], "agent_version": "__AGENT_VERSION__"}).encode()
req = urllib.request.Request(
    os.environ["DEPL0Y_HOST"] + "/api/v1/vm-agent/register", data=body, method="POST",
    headers={"Content-Type": "application/json", "Authorization": "Bearer " + os.environ["ENROLL_TOKEN"]})
try:
    with urllib.request.urlopen(req, timeout=30) as resp:
        print(json.load(resp)["token"])
except urllib.error.HTTPError as e:
    sys.stderr.write("Registration failed: HTTP %d %s\n" % (e.code, e.read().decode(errors="replace")[:300]))
    sys.exit(1)
REGISTER_EOF
)
unset ENROLL_TOKEN'''


_AGENT_SRC = r'''#!/usr/bin/env python3
# Depl0y VM Agent - runs scans, reports results and runs allow-listed remediation actions.
#
#   agent.py          scan and report (depl0y-agent.timer, every 12 hours)
#   agent.py --poll   fetch one queued remediation action, if any (depl0y-agent-poll.timer)
#
# Every connection is made by the agent to DEPL0Y_HOST with urllib's default
# TLS verification (system CA store and hostname check); nothing listens on
# this VM. The server can only name one of the allow-listed actions below and
# the agent checks the action again before running anything. Set
# DEPL0Y_REMEDIATION=off in /opt/depl0y-agent/env to refuse all actions here.
import fcntl, json, os, re, shutil, subprocess, sys, urllib.request, urllib.error

DEPL0Y_HOST = os.environ.get("DEPL0Y_HOST", "__DEPL0Y_HOST__")
AGENT_TOKEN = os.environ.get("AGENT_TOKEN", "")
AGENT_VERSION = "__AGENT_VERSION__"
API_URL = DEPL0Y_HOST + "/api/v1/vm-agent"
REPORT_URL = API_URL + "/report"
MAX_RESULT_JSON = __MAX_RESULT_JSON__
MAX_ACTION_OUTPUT = __MAX_ACTION_OUTPUT__
LOCK_FILE = "/opt/depl0y-agent/.lock"

SIMPLE_ACTIONS = ("apply_security_updates", "apply_all_updates", "reboot_if_required")
UNIT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,99}")
NON_SERVICE_SUFFIXES = (".socket", ".target", ".timer", ".mount", ".automount", ".path",
                        ".slice", ".scope", ".device", ".swap")
DEB_PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.-]{0,127}")
APT_ENV = {"DEBIAN_FRONTEND": "noninteractive", "NEEDRESTART_MODE": "a"}
APT_UPGRADE_OPTS = ["-y", "-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold"]


class Refused(Exception):
    pass


# Run a command as an argument list (no shell). Returns (exit code, output);
# exit code -1 when it could not be run or timed out.
def execute(argv, timeout=120, env=None, merge_stderr=False):
    full_env = None
    if env:
        full_env = dict(os.environ)
        full_env.update(env)
    try:
        r = subprocess.run(argv, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
                           timeout=timeout, env=full_env)
    except subprocess.TimeoutExpired:
        return -1, "timed out after %ds" % timeout
    except Exception as e:
        return -1, str(e)
    return r.returncode, (r.stdout or b"").decode("utf-8", "replace")


# Stdout of a command that succeeded, else None.
def run(argv):
    rc, out = execute(argv)
    return out.strip() if rc == 0 else None


def have(cmd):
    return shutil.which(cmd) is not None


def path_exists(path):
    return os.path.exists(path)


def os_pretty_name():
    try:
        with open("/etc/os-release") as f:
            for line in f:
                if line.startswith("PRETTY_NAME="):
                    return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return ""


# ---------------------------------------------------------------- packages

def detect_pm():
    for pm, cmd in (("apt", "apt-get"), ("dnf", "dnf"), ("yum", "yum"), ("zypper", "zypper")):
        if have(cmd):
            return pm
    return None


def apt_updates():
    rc, out = execute(["apt", "list", "--upgradable"], timeout=300)
    if rc != 0:
        return None
    pkgs, sec = [], []
    for line in out.splitlines():
        line = line.strip()
        if not line or line.startswith("Listing") or "/" not in line:
            continue
        name, rest = line.split("/", 1)
        pkgs.append(line)
        if "-security" in rest.split(" ", 1)[0]:
            sec.append(name)
    return pkgs, sec


def _rpm_lines(out):
    pkgs = []
    for line in out.splitlines():
        if line.startswith("Obsoleting"):
            break
        parts = line.split()
        if len(parts) == 3 and "." in parts[0] and not line.startswith(("Last ", "Security:")):
            pkgs.append(" ".join(parts))
    return pkgs


def rpm_updates(pm):
    rc, out = execute([pm, "-q", "check-update"], timeout=600)
    if rc not in (0, 100):  # 100: updates available
        return None
    pkgs = _rpm_lines(out)
    sec_cmd = [pm, "-q", "updateinfo", "list", "--security"] if pm == "dnf" else \
        [pm, "-q", "updateinfo", "list", "security"]
    rc, out = execute(sec_cmd, timeout=600)
    sec = None
    if rc == 0:
        sec = sorted({p[2] for p in (l.split() for l in out.splitlines())
                      if len(p) == 3 and "/Sec" in p[1]})
    return pkgs, sec


def _zypper_rows(out):
    rows = []
    for line in out.splitlines():
        if "|" not in line or set(line.strip()) <= set("-+|"):
            continue
        rows.append([c.strip() for c in line.split("|")])
    return rows


def zypper_updates():
    rc, out = execute(["zypper", "--non-interactive", "--quiet", "list-updates"], timeout=600)
    if rc not in (0, 100, 101):
        return None
    pkgs = ["%s %s -> %s" % (r[2], r[3], r[4]) for r in _zypper_rows(out) if len(r) >= 5 and r[0] == "v"]
    rc, out = execute(["zypper", "--non-interactive", "--quiet", "list-patches", "--category", "security"],
                      timeout=600)
    sec = None
    if rc in (0, 100, 101):
        sec = [r[1] for r in _zypper_rows(out)
               if len(r) >= 6 and "security" in [c.lower() for c in r] and "needed" in [c.lower() for c in r]]
    return pkgs, sec


def check_updates(pm):
    if pm == "apt":
        return apt_updates()
    if pm in ("dnf", "yum"):
        return rpm_updates(pm)
    if pm == "zypper":
        return zypper_updates()
    return None


def reboot_required(pm):
    if pm == "apt":
        return path_exists("/var/run/reboot-required")
    if pm in ("dnf", "yum"):
        argv = ["needs-restarting", "-r"] if have("needs-restarting") else \
            (["dnf", "needs-restarting", "-r"] if pm == "dnf" else None)
        if argv is None:
            return None
        rc, _ = execute(argv)
        return {0: False, 1: True}.get(rc)
    if pm == "zypper":
        rc, _ = execute(["zypper", "needs-rebooting"])
        return {0: False, 102: True}.get(rc)
    return None


def scan_os_updates():
    pm = detect_pm()
    if pm is None:
        return {"scan_type": "os_updates", "status": "completed",
                "result_json": json.dumps({"package_manager": None, "count": 0, "packages": []}),
                "summary": "No supported package manager found (apt, dnf, yum, zypper)",
                "severity": "info"}
    res = check_updates(pm)
    if res is None:
        return {"scan_type": "os_updates", "status": "failed",
                "result_json": json.dumps({"package_manager": pm}),
                "summary": "Update check with %s failed" % pm, "severity": "warning"}
    pkgs, sec = res
    reboot = reboot_required(pm)
    data = {"package_manager": pm, "count": len(pkgs), "packages": pkgs[:50],
            "security_count": None if sec is None else len(sec),
            "security_unit": "patches" if pm == "zypper" else "packages",
            "security_packages": (sec or [])[:50], "reboot_required": reboot}
    summary = "%d package(s) available for update" % len(pkgs)
    if sec is not None:
        summary += ", %d security %s" % (len(sec), data["security_unit"])
    if reboot:
        summary += "; reboot required"
    return {"scan_type": "os_updates", "status": "completed",
            "result_json": json.dumps(data)[:MAX_RESULT_JSON], "summary": summary[:2000],
            "severity": "critical" if sec else ("warning" if pkgs or reboot else "info")}


# ---------------------------------------------------------------- security

def ssh_settings():
    out = run(["sshd", "-T"]) or ""
    want = ("permitrootlogin", "passwordauthentication", "permitemptypasswords")
    found = {}
    for line in out.splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2 and parts[0].lower() in want:
            found[parts[0].lower()] = parts[1].strip().lower()
    return found


def firewall_status():
    if have("ufw"):
        out = run(["ufw", "status"]) or ""
        if "Status: active" in out:
            return "ufw"
    if have("firewall-cmd") and (run(["firewall-cmd", "--state"]) or "") == "running":
        return "firewalld"
    if have("nft"):
        out = run(["nft", "list", "ruleset"]) or ""
        if "hook input" in out:
            return "nftables"
    if have("iptables"):
        out = run(["iptables", "-S", "INPUT"]) or ""
        if "-P INPUT DROP" in out or "-j DROP" in out or "-j REJECT" in out:
            return "iptables"
    return None


def failed_units():
    out = run(["systemctl", "--failed", "--no-legend", "--plain"]) or ""
    units = []
    for line in out.splitlines():
        parts = line.split()
        if parts:
            units.append(parts[0])
    return units[:50]


def scan_security():
    ports = run(["ss", "-tlnp"]) or ""
    ssh = ssh_settings()
    fw = firewall_status()
    failed = failed_units()
    pm = detect_pm()
    reboot = reboot_required(pm) if pm else None
    findings = []
    if ssh.get("permitrootlogin") == "yes":
        findings.append({"check": "ssh_root_login", "severity": "warning",
                         "detail": "sshd permits root login (PermitRootLogin yes)"})
    if ssh.get("permitemptypasswords") == "yes":
        findings.append({"check": "ssh_empty_passwords", "severity": "critical",
                         "detail": "sshd allows empty passwords"})
    if ssh.get("passwordauthentication") == "yes":
        findings.append({"check": "ssh_password_auth", "severity": "info",
                         "detail": "sshd accepts password authentication"})
    if fw is None:
        findings.append({"check": "firewall", "severity": "warning",
                         "detail": "No active host firewall found (ufw, firewalld, nftables, iptables)"})
    if failed:
        findings.append({"check": "failed_units", "severity": "warning",
                         "detail": "%d failed systemd unit(s): %s" % (len(failed), ", ".join(failed[:10]))})
    if reboot:
        findings.append({"check": "reboot_required", "severity": "warning",
                         "detail": "A reboot is required to finish installing updates"})
    checks = {
        "open_ports": "\n".join(ports.splitlines()[1:200]),
        "failed_logins": run(["lastb", "-n", "10"]) or "N/A",
        "ssh": ssh, "firewall": fw, "failed_units": failed, "reboot_required": reboot,
        "findings": findings,
    }
    order = {"info": 0, "warning": 1, "critical": 2}
    severity = max([f["severity"] for f in findings] or ["info"], key=order.get)
    summary = "%d finding(s)" % len(findings) if findings else "No security findings"
    return {
        "scan_type": "security", "status": "completed",
        "result_json": json.dumps(checks)[:MAX_RESULT_JSON],
        "summary": summary, "severity": severity,
    }


def scan_dependencies():
    out = run(["pip3", "list", "--outdated", "--format=json"]) or "[]"
    if len(out) > MAX_RESULT_JSON:
        out = json.dumps({"truncated": True})
    return {
        "scan_type": "dependencies", "status": "completed",
        "result_json": out,
        "summary": "Dependency scan completed",
        "severity": "info",
    }


# ---------------------------------------------------------------- server

def api_request(method, path, body=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        API_URL + path, data=data, method=method,
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + AGENT_TOKEN},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(1024 * 1024)
        return json.loads(raw.decode() or "null")


def report(scans):
    data = {
        "hostname": (run(["hostname"]) or "")[:253],
        "os_info": os_pretty_name()[:255],
        "agent_version": AGENT_VERSION,
        "scans": scans,
    }
    try:
        api_request("POST", "/report", data)
        print("Reported %d scan(s)" % len(scans))
    except (urllib.error.URLError, ValueError) as e:
        print("Report failed: %s" % e)


# ---------------------------------------------------------------- remediation

# Map a server-supplied action to what it means here; raises Refused for
# anything that is not on the allow-list.
def check_action(action):
    if not isinstance(action, str):
        raise Refused("action is not on the agent's allow-list")
    if action in SIMPLE_ACTIONS:
        return action, None
    prefix = "restart_service:"
    if action.startswith(prefix):
        name = action[len(prefix):]
        if UNIT_NAME.fullmatch(name) and ".." not in name and not name.endswith(NON_SERVICE_SUFFIXES):
            return "restart_service", name if name.endswith(".service") else name + ".service"
    raise Refused("action is not on the agent's allow-list")


# Commands for an update action: a list of (argv, env, timeout, ok exit codes).
def update_steps(kind, pm):
    if pm == "apt":
        refresh = (["apt-get", "update"], APT_ENV, 900, (0,))
        if kind == "all":
            return [refresh, (["apt-get"] + APT_UPGRADE_OPTS + ["upgrade"], APT_ENV, 3600, (0,))]
        return [refresh, "apt-security"]  # package list is worked out after the refresh
    if pm == "dnf":
        argv = ["dnf", "-y", "upgrade"] + (["--security"] if kind == "security" else [])
        return [(argv, None, 3600, (0,))]
    if pm == "yum":
        argv = ["yum", "-y", "update"] + (["--security"] if kind == "security" else [])
        return [(argv, None, 3600, (0,))]
    if pm == "zypper":
        argv = ["zypper", "--non-interactive", "patch", "--category", "security"] if kind == "security" \
            else ["zypper", "--non-interactive", "update"]
        return [(argv, None, 3600, (0, 102))]  # 102: installed, reboot needed
    raise Refused("no supported package manager found (apt, dnf, yum, zypper)")


def _step(log, argv, env, timeout, ok):
    rc, out = execute(argv, timeout=timeout, env=env, merge_stderr=True)
    log.append("$ " + " ".join(argv) + "\n" + out)
    return rc, rc in ok


def run_action(action):
    """Returns (status, exit_code, output); status is succeeded, failed or rejected."""
    if os.environ.get("DEPL0Y_REMEDIATION", "on").lower() in ("off", "0", "false", "no"):
        return "rejected", None, "remediation is disabled on this VM (DEPL0Y_REMEDIATION=off)"
    log = []
    try:
        kind, name = check_action(action)
        if kind == "restart_service":
            rc, ok = _step(log, ["systemctl", "restart", name], None, 300, (0,))
            return ("succeeded" if ok else "failed"), rc, "\n".join(log)
        pm = detect_pm()
        if kind == "reboot_if_required":
            needed = reboot_required(pm)
            if needed is None:
                return "failed", None, "could not tell whether a reboot is required"
            if not needed:
                return "succeeded", 0, "no reboot required"
            rc, ok = _step(log, ["shutdown", "-r", "+1", "Depl0y: reboot to finish updates"], None, 60, (0,))
            return ("succeeded" if ok else "failed"), rc, "reboot scheduled in 1 minute\n" + "\n".join(log)
        steps = update_steps("security" if kind == "apply_security_updates" else "all", pm)
        rc = 0
        for step in steps:
            if step == "apt-security":
                res = apt_updates()
                if res is None:
                    return "failed", None, "\n".join(log + ["could not list upgradable packages"])
                pkgs = sorted({p for p in res[1] if DEB_PACKAGE.fullmatch(p)})
                if not pkgs:
                    log.append("no security updates to install")
                    continue
                step = (["apt-get"] + APT_UPGRADE_OPTS + ["install", "--only-upgrade"] + pkgs, APT_ENV, 3600, (0,))
            rc, ok = _step(log, *step)
            if not ok:
                return "failed", rc, "\n".join(log)
        return "succeeded", rc, "\n".join(log)
    except Refused as e:
        return "rejected", None, str(e)


def poll():
    if os.environ.get("DEPL0Y_REMEDIATION", "on").lower() in ("off", "0", "false", "no"):
        print("Remediation is disabled on this VM")
        return
    try:
        data = api_request("GET", "/actions/pending")
    except urllib.error.HTTPError as e:
        print("Poll failed: HTTP %d" % e.code)
        return
    except (urllib.error.URLError, ValueError) as e:
        print("Poll failed: %s" % e)
        return
    for item in (data or {}).get("actions") or []:
        action_id = item.get("id")
        if not isinstance(action_id, int):
            continue
        status, code, output = run_action(item.get("action"))
        body = {"action_id": action_id, "status": status, "exit_code": code,
                "output": (output or "")[-MAX_ACTION_OUTPUT:]}
        try:
            api_request("POST", "/actions/result", body)
            print("Action %d (%s): %s" % (action_id, item.get("action"), status))
        except (urllib.error.URLError, ValueError) as e:
            print("Could not report result of action %d: %s" % (action_id, e))
        if status == "succeeded" and item.get("action") in ("apply_security_updates", "apply_all_updates"):
            report([scan_os_updates()])


def main(args):
    try:
        lock = open(LOCK_FILE, "w")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("Another depl0y-agent run is in progress")
        return 0
    if "--poll" in args:
        poll()
    else:
        report([scan_os_updates(), scan_security(), scan_dependencies()])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''


def _agent_py(depl0y_host: str) -> str:
    return (_AGENT_SRC.replace("__DEPL0Y_HOST__", depl0y_host)
            .replace("__AGENT_VERSION__", AGENT_VERSION)
            .replace("__MAX_RESULT_JSON__", str(MAX_RESULT_JSON))
            .replace("__MAX_ACTION_OUTPUT__", str(AGENT_MAX_ACTION_OUTPUT)))


def _install_script(depl0y_host: str) -> str:
    # The VM trades its one-time enrollment token (first argument) for an agent token.
    get_token = _REGISTER_SNIPPET.replace("__AGENT_VERSION__", AGENT_VERSION)
    return f"""#!/bin/bash
set -e
umask 077
DEPL0Y_HOST="{depl0y_host}"
AGENT_SCRIPT="/opt/depl0y-agent/agent.py"

echo "Installing Depl0y VM Agent..."
{get_token}
mkdir -p /opt/depl0y-agent

cat > "$AGENT_SCRIPT" << 'AGENT_SCRIPT_EOF'
{_agent_py(depl0y_host)}AGENT_SCRIPT_EOF

chmod 700 "$AGENT_SCRIPT"

cat > /etc/systemd/system/depl0y-agent.service << 'SERVICE_EOF'
[Unit]
Description=Depl0y VM Agent
After=network.target

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /opt/depl0y-agent/agent.py
EnvironmentFile=/opt/depl0y-agent/env
StandardOutput=journal
StandardError=journal
SERVICE_EOF

cat > /etc/systemd/system/depl0y-agent.timer << 'TIMER_EOF'
[Unit]
Description=Run Depl0y VM Agent every 12 hours

[Timer]
OnBootSec=5min
OnUnitActiveSec=12h

[Install]
WantedBy=timers.target
TIMER_EOF

# Remediation: a short, cheap check for a queued action. It only runs an
# action when an administrator queued one for this agent.
cat > /etc/systemd/system/depl0y-agent-poll.service << 'SERVICE_EOF'
[Unit]
Description=Depl0y VM Agent remediation check
After=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /opt/depl0y-agent/agent.py --poll
EnvironmentFile=/opt/depl0y-agent/env
StandardOutput=journal
StandardError=journal
SERVICE_EOF

cat > /etc/systemd/system/depl0y-agent-poll.timer << 'TIMER_EOF'
[Unit]
Description=Check Depl0y for queued remediation actions every {POLL_INTERVAL_MIN} minutes

[Timer]
OnBootSec=3min
OnActiveSec=2min
OnUnitInactiveSec={POLL_INTERVAL_MIN}min
RandomizedDelaySec=60

[Install]
WantedBy=timers.target
TIMER_EOF
chmod 644 /etc/systemd/system/depl0y-agent.service /etc/systemd/system/depl0y-agent.timer \\
  /etc/systemd/system/depl0y-agent-poll.service /etc/systemd/system/depl0y-agent-poll.timer

printf 'DEPL0Y_HOST=%s\\nAGENT_TOKEN=%s\\n' "$DEPL0Y_HOST" "$AGENT_TOKEN" > /opt/depl0y-agent/env
chmod 600 /opt/depl0y-agent/env

systemctl daemon-reload
systemctl enable depl0y-agent.timer depl0y-agent-poll.timer
systemctl start depl0y-agent.timer depl0y-agent-poll.timer

echo "Running initial scan..."
DEPL0Y_HOST="$DEPL0Y_HOST" AGENT_TOKEN="$AGENT_TOKEN" python3 "$AGENT_SCRIPT"
echo "Depl0y agent installed successfully."
"""


@router.get("/install.sh", response_class=PlainTextResponse)
def get_install_script(db: Session = Depends(get_db)):
    """The agent install script. It contains no secret: it takes the enrollment token as its
    first argument, so no token appears in a URL or in the web server's log."""
    _require_feature(db)
    return PlainTextResponse(_install_script(_get_depl0y_host()), media_type="text/plain")


# ---------------------------------------------------------------------------
# Admin / management endpoints
# ---------------------------------------------------------------------------

@router.get("/", response_model=List[AgentResponse])
def list_agents(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """List registered agents (admin only; scoped by host if access is ever widened)."""
    q = db.query(VmAgent).outerjoin(VirtualMachine, VmAgent.vm_id == VirtualMachine.id)
    agents = scope_to_hosts(q, VirtualMachine.proxmox_host_id, current_user, db).all()
    return [_agent_out(a) for a in agents]


@router.get("/settings/linux-agent")
def get_linux_agent_settings(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Get Linux VM agent feature settings."""
    enabled_s = db.query(SystemSettings).filter(SystemSettings.key == "linux_vm_agent_enabled").first()
    ai_s = db.query(SystemSettings).filter(SystemSettings.key == "linux_vm_agent_ai_enabled").first()
    return {
        "enabled": (enabled_s.value == "true") if enabled_s else False,
        "ai_enabled": (ai_s.value == "true") if ai_s else False,
    }


@router.put("/settings/linux-agent")
def update_linux_agent_settings(
    payload: LinuxAgentSettings,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Toggle Linux VM agent feature on/off."""
    for key, value in [
        ("linux_vm_agent_enabled", str(payload.enabled).lower()),
        ("linux_vm_agent_ai_enabled", str(payload.ai_enabled).lower()),
    ]:
        setting = db.query(SystemSettings).filter(SystemSettings.key == key).first()
        if setting:
            setting.value = value
        else:
            db.add(SystemSettings(key=key, value=value))
    db.commit()
    return {"enabled": payload.enabled, "ai_enabled": payload.ai_enabled}


@router.get("/{agent_id}", response_model=AgentResponse)
def get_agent(
    agent_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Get agent status for a specific agent."""
    return _agent_out(_agent_for_user(agent_id, current_user, db))


@router.get("/{agent_id}/scans", response_model=List[ScanResultResponse])
def get_agent_scans(
    agent_id: int,
    limit: int = 50,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Get scan results for a specific agent."""
    _agent_for_user(agent_id, current_user, db)
    limit = max(1, min(limit, MAX_STORED_SCANS_PER_AGENT))
    scans = (
        db.query(VmScanResult)
        .filter(VmScanResult.vm_agent_id == agent_id)
        .order_by(VmScanResult.scanned_at.desc())
        .limit(limit)
        .all()
    )
    return [
        ScanResultResponse(
            id=s.id, vm_agent_id=s.vm_agent_id, scan_type=s.scan_type.value,
            status=s.status.value, result_json=s.result_json, summary=s.summary,
            severity=s.severity.value, scanned_at=s.scanned_at,
        )
        for s in scans
    ]


@router.delete("/{agent_id}", status_code=200)
def delete_agent(
    agent_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Remove an agent registration."""
    agent = db.query(VmAgent).filter(VmAgent.id == agent_id).first()
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")
    db.delete(agent)
    db.commit()
    return {"deleted": agent_id}


REINSTALL_TTL_MINUTES = 60


@router.post("/{agent_id}/install-command")
def create_install_command(
    agent_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """A command that installs this agent again. It holds a single-use token that is valid for an
    hour; the agent's current token works until the command has run."""
    _require_feature(db)
    agent = db.query(VmAgent).filter(VmAgent.id == agent_id).first()
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")
    if not agent.vm_id:
        raise HTTPException(status_code=409, detail="This agent is not linked to a VM. Remove it and enroll the VM again")
    e, _, command = _issue_enrollment(db, request, current_user, agent.vm_id, REINSTALL_TTL_MINUTES, agent_id=agent.id)
    return {"command": command, "expires_at": e.expires_at}


# ---------------------------------------------------------------------------
# Remediation: management (enable and queue: admin only; history: scoped)
# ---------------------------------------------------------------------------

@router.put("/{agent_id}/remediation")
def set_remediation(
    agent_id: int,
    payload: RemediationSettingsRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Enable or disable remediation for one agent. Disabling cancels its queued actions."""
    agent = _agent_for_user(agent_id, current_user, db)
    agent.remediation_enabled = payload.enabled
    cancelled = 0
    if not payload.enabled:
        cancelled = (db.query(VmAgentAction)
                     .filter(VmAgentAction.agent_id == agent.id, VmAgentAction.status == "queued")
                     .update({"status": "cancelled", "completed_at": utcnow()},
                             synchronize_session=False))
    db.commit()
    _audit(db, "vm_agent_remediation_enabled" if payload.enabled else "vm_agent_remediation_disabled",
           request, user_id=current_user.id, resource_id=agent.id, vm_id=agent.vm_id,
           cancelled_actions=cancelled)
    return {"agent_id": agent.id, "remediation_enabled": payload.enabled, "cancelled_actions": cancelled}


@router.post("/{agent_id}/actions", response_model=ActionResponse, status_code=201)
def queue_action(
    agent_id: int,
    payload: ActionCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Queue one allow-listed action for the agent to pull on its next check-in."""
    _require_feature(db)
    agent = _agent_for_user(agent_id, current_user, db)
    try:
        action = validate_action(payload.action)
    except ValueError as e:
        _audit(db, "vm_agent_action_refused", request, user_id=current_user.id, resource_id=agent.id,
               agent_action=payload.action[:160], reason=str(e))
        raise api_error(422, 'Request failed: queue action', e)
    if not agent.enabled:
        raise HTTPException(status_code=409, detail="Agent is disabled")
    if not agent.remediation_enabled:
        raise HTTPException(status_code=409, detail="Remediation is not enabled for this agent")
    now = utcnow()
    queued = db.query(VmAgentAction).filter(VmAgentAction.agent_id == agent.id, VmAgentAction.status == "queued",
                                            VmAgentAction.expires_at > now).count()
    if queued >= MAX_QUEUED_ACTIONS_PER_AGENT:
        raise HTTPException(status_code=409, detail="Too many actions already queued for this agent")
    a = VmAgentAction(agent_id=agent.id, action=action, status="queued", created_by=current_user.id,
                      created_at=now, expires_at=now + timedelta(hours=payload.ttl_hours))
    db.add(a)
    db.flush()
    # Keep each agent's action history bounded (only finished actions are dropped).
    keep = (db.query(VmAgentAction.id).filter(VmAgentAction.agent_id == agent.id)
            .order_by(VmAgentAction.created_at.desc(), VmAgentAction.id.desc())
            .limit(MAX_STORED_ACTIONS_PER_AGENT))
    db.query(VmAgentAction).filter(
        VmAgentAction.agent_id == agent.id, VmAgentAction.status.notin_(("queued", "dispatched")),
        VmAgentAction.id.notin_(keep.scalar_subquery()),
    ).delete(synchronize_session=False)
    db.commit()
    db.refresh(a)
    _audit(db, "vm_agent_action_queued", request, user_id=current_user.id, resource_id=agent.id,
           action_id=a.id, agent_action=action, vm_id=agent.vm_id, expires_at=a.expires_at.isoformat())
    return _action_out(a, db)


@router.get("/{agent_id}/actions", response_model=List[ActionResponse])
def list_actions(
    agent_id: int,
    limit: int = 50,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Remediation actions and their results for one agent."""
    agent = _agent_for_user(agent_id, current_user, db)
    limit = max(1, min(limit, MAX_STORED_ACTIONS_PER_AGENT))
    rows = (db.query(VmAgentAction).filter(VmAgentAction.agent_id == agent.id)
            .order_by(VmAgentAction.created_at.desc(), VmAgentAction.id.desc()).limit(limit).all())
    return [_action_out(a, db) for a in rows]


@router.post("/{agent_id}/actions/{action_id}/cancel", response_model=ActionResponse)
def cancel_action(
    agent_id: int,
    action_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Cancel an action the agent has not picked up yet."""
    agent = _agent_for_user(agent_id, current_user, db)
    a = db.query(VmAgentAction).filter(VmAgentAction.id == action_id, VmAgentAction.agent_id == agent.id).first()
    if not a:
        raise HTTPException(status_code=404, detail="Action not found")
    done = db.execute(
        update(VmAgentAction)
        .where(VmAgentAction.id == a.id, VmAgentAction.status == "queued")
        .values(status="cancelled", completed_at=utcnow())
        .execution_options(synchronize_session=False)
    ).rowcount
    db.commit()
    if done != 1:
        raise HTTPException(status_code=409, detail="Only queued actions can be cancelled")
    _audit(db, "vm_agent_action_cancelled", request, user_id=current_user.id, resource_id=agent.id,
           action_id=a.id, agent_action=a.action)
    db.refresh(a)
    return _action_out(a, db)

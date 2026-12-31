"""Main FastAPI application"""
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from app.core.config import settings
from app.core.database import init_db
from app.services import tls_trust

# Every requests call made with verify=False (Proxmox, PBS, BMC) checks the
# server's certificate against the pinned one from here on.
tls_trust.install()
from app.api import auth, users, proxmox, vms, isos, cloud_images, updates, dashboard, bug_report, logs, docs, setup, system_updates, ha, system, llm, vm_agent, ssh_host_keys, security, idrac, pbs, audit, notifications
from app.api import vm_config, node as pve_node, console as pve_console, pbs_mgmt, pve_firewall, cluster as pve_cluster, sdn
from app.api import vm_groups, vm_import
from app.api import pve_access
from app.api import tls_certificates
from app.api import tasks as task_api
from app.api import bulk_ops
from app.api import ha_wizard
from app.api import hazfs_wizard
from app.api import integrations
from app.api import oidc as oidc_api
from app.api import alerts as alerts_api
from app.api import analysis as analysis_api
from app.api import ai_reports as ai_reports_api
from app.api import updates_mgmt
from app.api import topology as topology_api
from app.api import time_sync as time_sync_api
from app.api import power_cost as power_cost_api
from app.middleware.security import SecurityHeadersMiddleware
from app.middleware.rate_limit import RateLimitMiddleware
from app.middleware.ip_filter import IPFilterMiddleware
import logging
from contextlib import asynccontextmanager
from logging.handlers import RotatingFileHandler

from app.core.logsafe import ControlCharFilter
import os
import stat
import time

# Global request counter for metrics
_request_counter = 0
_app_start_time = time.time()

# Configure logging
os.makedirs(os.path.dirname(settings.LOG_FILE), exist_ok=True)
_log_handlers = [
    RotatingFileHandler(settings.LOG_FILE, maxBytes=10485760, backupCount=5),
    logging.StreamHandler(),
]
for _h in _log_handlers:
    # Escape CR/LF in every record (defence in depth; call sites use log_safe()).
    _h.addFilter(ControlCharFilter())
logging.basicConfig(
    level=settings.LOG_LEVEL,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=_log_handlers,
)

logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(_app):
    """Startup work (formerly @app.on_event("startup"), deprecated in FastAPI)."""
    await startup_event()
    yield


# Create FastAPI app
app = FastAPI(
    lifespan=lifespan,
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description=(
        "**Depl0y** is an open-source Proxmox VE management platform providing automated VM "
        "deployment, LXC container management, backup orchestration, security monitoring, "
        "and full infrastructure lifecycle management via a clean REST API.\n\n"
        "## Authentication\n"
        "All endpoints require authentication via **Bearer JWT token** (obtained from `/api/v1/auth/login`) "
        "or an **X-API-Key header** (`dk_...` prefix, created in your profile).\n\n"
        "## Rate Limits\n"
        "General API: 100 requests/minute per IP. Login endpoint: 5 requests/minute per IP."
    ),
    contact={
        "name": "Depl0y Project",
        "url": "https://github.com/agit8or1/Depl0y",
    },
    license_info={
        "name": "MIT License",
        "url": "https://opensource.org/licenses/MIT",
    },
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
)

# Configure CORS — explicit method + header allowlist (wildcard + credentials is an
# invalid combo per the CORS spec and several browsers silently reject it).
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.BACKEND_CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Requested-With", "Accept", "Accept-Language"],
)

# Add security headers middleware
app.add_middleware(SecurityHeadersMiddleware)

# Cap request bodies on the VM-agent endpoints, which take data without a user login.
from app.middleware.body_limit import BodySizeLimitMiddleware
from app.api.vm_agent import ACTION_RESULT_BODY_LIMIT, REGISTER_BODY_LIMIT, REPORT_BODY_LIMIT
app.add_middleware(BodySizeLimitMiddleware, limits={
    f"{settings.API_V1_PREFIX}/vm-agent/register": REGISTER_BODY_LIMIT,
    f"{settings.API_V1_PREFIX}/vm-agent/report": REPORT_BODY_LIMIT,
    f"{settings.API_V1_PREFIX}/vm-agent/actions/result": ACTION_RESULT_BODY_LIMIT,
})

# Add rate limiting middleware (default rpm driven by config)
app.add_middleware(RateLimitMiddleware, requests_per_minute=settings.RATE_LIMIT_DEFAULT)

# Add IP filter + GeoIP middleware (runs after rate limiting)
app.add_middleware(IPFilterMiddleware)


# Request counter middleware
@app.middleware("http")
async def count_requests(request: Request, call_next):
    global _request_counter
    _request_counter += 1
    response = await call_next(request)
    return response


# Audit middleware — logs mutating requests for authenticated users
@app.middleware("http")
async def audit_middleware(request: Request, call_next):
    import time as _time
    start = _time.time()
    # Filled in by get_current_user (JWT or X-API-Key) once auth succeeds.
    auth_ctx: dict = {}
    request.scope["depl0y_auth"] = auth_ctx
    response = await call_next(request)
    duration_ms = int((_time.time() - start) * 1000)

    method = request.method
    path = request.url.path

    # Only audit mutating requests to API endpoints (not static/health)
    if method not in ("POST", "PUT", "PATCH", "DELETE"):
        return response
    if not path.startswith(settings.API_V1_PREFIX):
        return response

    # Skip certain noisy/login endpoints (those handle their own audit entries)
    skip_suffixes = ("/auth/refresh", "/auth/login", "/auth/2fa/login",
                     "/auth/logout", "/notifications/in-app/mark-read",
                     "/auth/me/password", "/auth/totp/verify", "/auth/totp/disable",
                     "/auth/api-keys")
    if any(path.endswith(s) for s in skip_suffixes):
        return response
    # Also skip user creation/deletion which are logged explicitly
    import re as _re
    if _re.search(r'/users/\d+$', path) and method in ("DELETE", "PUT", "PATCH"):
        return response
    if path.endswith("/users/") and method == "POST":
        return response

    # Try to identify the user from the request
    try:
        from app.core.database import SessionLocal
        from app.models.database import AuditLog

        user_id = auth_ctx.get("user_id")
        auth_method = auth_ctx.get("method")
        api_key_id = auth_ctx.get("api_key_id")

        # Determine action from method + path
        action = "api_call"
        p = path.lower()
        if method == "DELETE":
            action = "delete"
        elif method == "POST":
            action = "create"
            if "start" in p:
                action = "vm_start"
            elif "stop" in p or "shutdown" in p:
                action = "vm_stop"
            elif "reboot" in p or "restart" in p:
                action = "vm_reboot"
            elif "backup" in p or "vzdump" in p:
                action = "backup"
            elif "snapshot" in p:
                action = "snapshot_create"
            elif "migrate" in p:
                action = "vm_migrate"
            elif "clone" in p:
                action = "vm_clone"
        elif method in ("PUT", "PATCH"):
            action = "modify"

        # Determine resource type
        resource_type = None
        if "/vms/" in p or "/qemu/" in p or "/pve-vm/" in p:
            resource_type = "vm"
        elif "/lxc/" in p:
            resource_type = "lxc"
        elif "/users/" in p:
            resource_type = "user"
        elif "/proxmox/" in p or "/pve-node/" in p:
            resource_type = "node"
        elif "/pbs" in p:
            resource_type = "storage"
        elif "/auth/" in p:
            resource_type = "system"
        elif "/security/" in p:
            resource_type = "system"

        success = response.status_code < 400

        if user_id is not None:
            _db = SessionLocal()
            try:
                client_ip = request.client.host if request.client else None
                user_agent = request.headers.get("user-agent", "")
                entry = AuditLog(
                    user_id=user_id,
                    action=action,
                    resource_type=resource_type,
                    details={
                        "path": path,
                        "method": method,
                        "auth": auth_method,
                        **({"api_key_id": api_key_id} if api_key_id is not None else {}),
                    },
                    ip_address=client_ip,
                    user_agent=user_agent[:500] if user_agent else None,
                    http_method=method,
                    request_path=path,
                    response_status=response.status_code,
                    duration_ms=duration_ms,
                    success=success,
                )
                _db.add(entry)
                _db.commit()
            except Exception:
                _db.rollback()
            finally:
                _db.close()
    except Exception:
        pass

    return response


# Add validation error handler for debugging
@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """Log validation errors and return a JSON-serialisable 422.

    Two things have to be scrubbed before these errors can be handed to
    ``JSONResponse`` or the log:

    * Pydantic-v2 errors may carry a raw ``Exception`` under ``ctx.error``, and
      the ``input`` field is the raw request body as ``bytes`` whenever the body
      could not be parsed at all (e.g. a form-encoded POST to a JSON endpoint).
      Neither is JSON-serialisable, so the handler itself used to raise
      ``TypeError: Object of type bytes is not JSON serializable`` and the
      client got a 500 instead of a 422.

    * ``input`` echoes whatever the caller submitted. On endpoints like
      /auth/login that is the plaintext password, so it must not be returned to
      the client or written to the log. We drop ``input`` entirely and keep
      ``loc``/``msg``/``type``, which is what makes a 422 actionable anyway.
    """
    safe_errors = []
    for e in exc.errors():
        e = dict(e)
        # Never echo caller-supplied values back or into the log.
        e.pop("input", None)
        ctx = e.get("ctx")
        if isinstance(ctx, dict):
            e["ctx"] = {k: str(v) for k, v in ctx.items()}
        # Belt and braces: loc may hold non-str keys, everything else is scalar.
        e["loc"] = [str(part) for part in e.get("loc", ())]
        safe_errors.append(e)

    logger.error(f"Validation error on {request.method} {request.url.path}")
    logger.error(f"Validation errors: {safe_errors}")
    # Deliberately NOT logging the request body: it carries credentials on the
    # auth and host-registration endpoints. Content-Type plus the field paths
    # above are enough to diagnose a malformed request.
    logger.error(
        f"Request content-type: {request.headers.get('content-type', '(none)')}, "
        f"content-length: {request.headers.get('content-length', '(none)')}"
    )
    return JSONResponse(status_code=422, content={"detail": safe_errors})


STATE_DIRS = ("/var/lib/depl0y", "/var/log/depl0y")


def restrict_state_dirs() -> None:
    """Keep other local accounts out of the database and the logs.

    The installer and the updater do this too, but an update is carried out by the
    previous updater, which left both directories readable by everyone.
    """
    for path in STATE_DIRS:
        try:
            info = os.stat(path)
            if info.st_uid == os.geteuid() and info.st_mode & 0o007:
                os.chmod(path, stat.S_IMODE(info.st_mode) & ~0o007)
        except FileNotFoundError:
            continue
        except OSError as e:
            logger.warning(f"Could not restrict {path}: {e}")


async def startup_event():
    """Initialize database on startup"""
    logger.info(f"Starting {settings.APP_NAME} v{settings.APP_VERSION}")
    restrict_state_dirs()
    init_db()
    logger.info("Database initialized")

    # Existing installs get catalogue changes (new releases, retired ones) on upgrade.
    try:
        from app.api.cloud_images import sync_cloud_image_catalogue
        from app.core.database import SessionLocal as _SL
        _db = _SL()
        try:
            sync_cloud_image_catalogue(_db)
        finally:
            _db.close()
    except Exception as e:  # never block startup on the catalogue
        logger.warning(f"Cloud image catalogue sync failed: {e}")

    # Start background scheduler for auto-checks
    from app.core.database import SessionLocal
    from app.models import SystemSettings
    from app.services.scheduler import start_scheduler
    db = SessionLocal()
    try:
        def _get(key, default):
            row = db.query(SystemSettings).filter(SystemSettings.key == key).first()
            try:
                return int(row.value) if row else default
            except (TypeError, ValueError):
                return default
        update_h = _get("auto_update_check_interval_hours", 24)
        scan_h = _get("auto_security_scan_interval_hours", 24)
    finally:
        db.close()
    start_scheduler(update_h, scan_h)
    logger.info("Background scheduler started")

    # Start alert engine
    from app.services.alert_engine import alert_engine
    alert_engine.start()
    logger.info("Alert engine started")

    # Start analysis engine
    from app.services.analysis_engine import analysis_engine
    analysis_engine.start()
    logger.info("Analysis engine started")


@app.get("/")
async def root():
    """Root endpoint"""
    return {
        "name": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "status": "running",
    }


@app.get("/health")
async def health_check():
    """Health check endpoint"""
    return {"status": "healthy"}


@app.get(f"{settings.API_V1_PREFIX}/openapi-summary", tags=["Developer Tools"])
async def openapi_summary(current_user=Depends(auth.get_current_user)):
    """Return a simplified list of all API routes with method, path, tag, and summary."""
    result = []
    for route in app.routes:
        # Only include APIRoutes (not websocket, mount, etc.)
        from fastapi.routing import APIRoute
        if isinstance(route, APIRoute):
            for method in route.methods or []:
                tags = list(route.tags) if route.tags else ["Untagged"]
                result.append({
                    "method": method,
                    "path": route.path,
                    "tag": tags[0] if tags else "Untagged",
                    "summary": route.summary or route.name or "",
                    "description": (route.description or "").strip()[:200] if route.description else "",
                })
    # Sort by tag then path
    result.sort(key=lambda x: (x["tag"], x["path"]))
    return result


# Include routers
app.include_router(auth.router, prefix=f"{settings.API_V1_PREFIX}/auth", tags=["Authentication"])
app.include_router(oidc_api.router, prefix=f"{settings.API_V1_PREFIX}/auth/oidc", tags=["Authentication"])
app.include_router(users.router, prefix=f"{settings.API_V1_PREFIX}/users", tags=["Users"])
app.include_router(proxmox.router, prefix=f"{settings.API_V1_PREFIX}/proxmox", tags=["Proxmox"])
app.include_router(vms.router, prefix=f"{settings.API_V1_PREFIX}/vms", tags=["Virtual Machines"])
app.include_router(isos.router, prefix=f"{settings.API_V1_PREFIX}/isos", tags=["ISO Images"])
app.include_router(cloud_images.router, prefix=f"{settings.API_V1_PREFIX}/cloud-images", tags=["Cloud Images"])
app.include_router(updates.router, prefix=f"{settings.API_V1_PREFIX}/updates", tags=["Updates"])
app.include_router(dashboard.router, prefix=f"{settings.API_V1_PREFIX}/dashboard", tags=["Dashboard"])
app.include_router(bug_report.router, prefix=f"{settings.API_V1_PREFIX}/bug-report", tags=["Bug Report"])
app.include_router(logs.router, prefix=f"{settings.API_V1_PREFIX}/logs", tags=["System Logs"])
app.include_router(docs.router, prefix=f"{settings.API_V1_PREFIX}/docs", tags=["Documentation"])
app.include_router(setup.router, prefix=f"{settings.API_V1_PREFIX}/setup", tags=["Setup"])
app.include_router(system_updates.router, prefix=f"{settings.API_V1_PREFIX}/system-updates", tags=["System Updates"])
app.include_router(ha.router, prefix=f"{settings.API_V1_PREFIX}/ha", tags=["High Availability"])
app.include_router(ha_wizard.router, prefix=f"{settings.API_V1_PREFIX}/ha-wizard", tags=["High Availability"])
app.include_router(hazfs_wizard.router, prefix=f"{settings.API_V1_PREFIX}/ha-zfs-wizard", tags=["High Availability"])
app.include_router(system.router, prefix=f"{settings.API_V1_PREFIX}/system", tags=["System"])
app.include_router(llm.router, prefix=f"{settings.API_V1_PREFIX}/llm", tags=["LLM Deployment"])
app.include_router(vm_agent.router, prefix=f"{settings.API_V1_PREFIX}/vm-agent", tags=["VM Agent"])
app.include_router(ssh_host_keys.router, prefix=f"{settings.API_V1_PREFIX}/ssh-host-keys", tags=["SSH Host Keys"])
app.include_router(tls_certificates.router, prefix=f"{settings.API_V1_PREFIX}/tls-certificates", tags=["TLS Certificates"])
app.include_router(security.router, prefix=f"{settings.API_V1_PREFIX}/security", tags=["Security"])
app.include_router(idrac.router, prefix=f"{settings.API_V1_PREFIX}/idrac", tags=["iDRAC/iLO"])
app.include_router(pbs.router, prefix=f"{settings.API_V1_PREFIX}/pbs", tags=["PBS Servers"])
app.include_router(vm_config.router, prefix=f"{settings.API_V1_PREFIX}/pve-vm", tags=["PVE VM Control"])
app.include_router(pve_node.router, prefix=f"{settings.API_V1_PREFIX}/pve-node", tags=["PVE Node/Cluster"])
app.include_router(pve_console.router, prefix=f"{settings.API_V1_PREFIX}/pve-console", tags=["PVE Console"])
app.include_router(pbs_mgmt.router, prefix=f"{settings.API_V1_PREFIX}/pbs-mgmt", tags=["PBS Management"])
app.include_router(audit.router, prefix=f"{settings.API_V1_PREFIX}/audit", tags=["Audit Log"])
app.include_router(notifications.router, prefix=f"{settings.API_V1_PREFIX}/notifications", tags=["Notifications"])
app.include_router(pve_firewall.router, prefix=f"{settings.API_V1_PREFIX}/pve-firewall", tags=["PVE Firewall"])
app.include_router(pve_cluster.router, prefix=f"{settings.API_V1_PREFIX}/cluster", tags=["Cluster Operations"])
app.include_router(sdn.router, prefix=f"{settings.API_V1_PREFIX}", tags=["SDN"])
app.include_router(vm_groups.router, prefix=f"{settings.API_V1_PREFIX}/vm-groups", tags=["VM Groups"])
app.include_router(vm_import.router, prefix=f"{settings.API_V1_PREFIX}/vm-import", tags=["VM Import"])
app.include_router(task_api.router, prefix=f"{settings.API_V1_PREFIX}/tasks", tags=["Task Queue"])
app.include_router(bulk_ops.router, prefix=f"{settings.API_V1_PREFIX}/pve-vm", tags=["Bulk Operations"])
app.include_router(integrations.router, prefix=f"{settings.API_V1_PREFIX}/integrations", tags=["Integrations"])
app.include_router(alerts_api.router, prefix=f"{settings.API_V1_PREFIX}/alerts", tags=["Alerts"])
app.include_router(analysis_api.router, prefix=f"{settings.API_V1_PREFIX}/analysis", tags=["Analysis"])
app.include_router(pve_access.router, prefix=f"{settings.API_V1_PREFIX}/pve-access", tags=["PVE Access Control"])
app.include_router(ai_reports_api.router, prefix=f"{settings.API_V1_PREFIX}/ai-reports", tags=["AI Reports"])
app.include_router(updates_mgmt.router, prefix=f"{settings.API_V1_PREFIX}/updates-mgmt", tags=["System Updates Manager"])
app.include_router(topology_api.router, prefix=f"{settings.API_V1_PREFIX}/topology", tags=["Topology"])
app.include_router(time_sync_api.router, prefix=f"{settings.API_V1_PREFIX}/time-sync", tags=["Time Sync"])
app.include_router(power_cost_api.router, prefix=f"{settings.API_V1_PREFIX}/power-cost", tags=["Power & Energy Cost"])


if __name__ == "__main__":
    import uvicorn

    # Development entry point only; the service unit runs uvicorn on 127.0.0.1 behind nginx.
    uvicorn.run(
        "app.main:app",
        host="127.0.0.1",
        port=8000,
        reload=settings.DEBUG,
    )

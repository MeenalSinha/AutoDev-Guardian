"""Public liveness/readiness & authenticated infrastructure health endpoints (Phase 17)."""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from api.dependencies import require_operator
from api.schemas.phase17 import HealthComponentStatus, InfrastructureHealthResponse
from core.auth import UserPublic
from core.config import Settings, get_settings
from core.database import check_database_health, get_db_session
from core.models import ValidationRun
from core.path_manager import PathManager
from worker.celery_app import get_worker_health

health_router = APIRouter(tags=["health"])


def _cfg(request: Request) -> Settings:
    return getattr(request.app.state, "settings", None) or get_settings()


@health_router.get("/health")
@health_router.get("/health/live")
def health_live(request: Request):
    """Public liveness probe exposing no infrastructure details or secrets."""
    cfg = _cfg(request)
    return {
        "status": "ok",
        "service": cfg.app_name,
        "version": cfg.app_version,
    }


@health_router.get("/health/ready")
def health_ready(request: Request):
    """Public database readiness probe."""
    db_manager = getattr(request.app.state, "db_manager", None)
    db_status = db_manager.health() if db_manager is not None else check_database_health()
    if not db_status["ok"]:
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "database": "unavailable"},
        )
    return {"status": "ready", "database": "ok"}


@health_router.get("/health/infrastructure", response_model=InfrastructureHealthResponse)
def health_infrastructure(
    request: Request,
    _current_user: UserPublic = Depends(require_operator),
    db: Session = Depends(get_db_session),
):
    """
    Authenticated operator/admin dependency health check.

    FastAPI never connects directly to Docker socket; Harbor/container runtime telemetry
    is derived safely from worker heartbeats & persisted ValidationRun cleanup state.
    """
    cfg = _cfg(request)
    components: dict[str, HealthComponentStatus] = {}

    # 1. Database
    t0 = time.perf_counter()
    db_manager = getattr(request.app.state, "db_manager", None)
    db_info = db_manager.health() if db_manager is not None else check_database_health()
    db_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    components["database"] = HealthComponentStatus(
        status="HEALTHY" if db_info.get("ok") else "UNHEALTHY",
        detail="Database reachable." if db_info.get("ok") else "Database connection failed.",
        latency_ms=db_ms,
    )

    # 2. Redis broker & Celery workers
    t1 = time.perf_counter()
    worker_info = get_worker_health(cfg)
    w_ms = round((time.perf_counter() - t1) * 1000.0, 2)
    broker_ok = bool(worker_info.get("broker_ok"))
    worker_up = bool(worker_info.get("worker_reachable"))
    components["redis"] = HealthComponentStatus(
        status="HEALTHY" if broker_ok else "UNHEALTHY",
        detail="Redis broker reachable." if broker_ok else "Redis broker unreachable.",
        latency_ms=w_ms,
    )
    if not broker_ok:
        components["celery_worker"] = HealthComponentStatus(
            status="UNHEALTHY", detail="Broker down; workers unreachable."
        )
    elif worker_up:
        cnt = int(worker_info.get("active_worker_count", 0))
        components["celery_worker"] = HealthComponentStatus(
            status="HEALTHY", detail=f"{cnt} active Celery worker(s) responding.", latency_ms=w_ms
        )
    else:
        components["celery_worker"] = HealthComponentStatus(
            status="DEGRADED", detail="Broker online, but zero active workers responded to ping.", latency_ms=w_ms
        )

    # 3. Artifact Storage writability
    try:
        pm = PathManager.from_settings(cfg)
        pm.artifact_storage_root.mkdir(parents=True, exist_ok=True)
        probe = pm.artifact_storage_root / ".health_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        components["artifact_storage"] = HealthComponentStatus(
            status="HEALTHY", detail="Artifact storage root writable."
        )
    except Exception as exc:
        components["artifact_storage"] = HealthComponentStatus(
            status="UNHEALTHY", detail=f"Artifact storage error: {type(exc).__name__}"
        )

    # 4. Worker-only container/Harbor telemetry (no Docker socket access in API process)
    latest_vr = db.scalar(select(ValidationRun).order_by(desc(ValidationRun.executed_at)).limit(1))
    if latest_vr is None:
        components["harbor_runner_telemetry"] = HealthComponentStatus(
            status="UNKNOWN" if not worker_up else "HEALTHY",
            detail=(
                "No recent Harbor validation telemetry yet (Docker managed exclusively by workers)."
                if not worker_up
                else "Worker online; awaiting first Harbor validation run."
            ),
        )
    elif latest_vr.cleanup_status in ("ALREADY_REMOVED", "REMOVED_BY_FALLBACK", "NO_CONTAINER_SPAWNED"):
        components["harbor_runner_telemetry"] = HealthComponentStatus(
            status="HEALTHY",
            detail=f"Latest Harbor run '{latest_vr.mode}' status={latest_vr.status}, cleanup={latest_vr.cleanup_status}.",
        )
    else:
        components["harbor_runner_telemetry"] = HealthComponentStatus(
            status="DEGRADED",
            detail=f"Latest Harbor run cleanup_status='{latest_vr.cleanup_status}'.",
        )

    all_statuses = {c.status for c in components.values()}
    if "UNHEALTHY" in all_statuses:
        overall = "UNHEALTHY"
    elif "DEGRADED" in all_statuses or "UNKNOWN" in all_statuses:
        overall = "DEGRADED"
    else:
        overall = "HEALTHY"

    return InfrastructureHealthResponse(status=overall, components=components)

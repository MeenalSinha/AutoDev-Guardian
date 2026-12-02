"""Harbor task validation trigger, mutation report & package download routes (Phase 17)."""
from __future__ import annotations

import json

from fastapi import APIRouter, Body, Depends, HTTPException, Request, status
from fastapi.responses import Response
from sqlalchemy.orm import Session

from api.dependencies import authorize_harbor_task, require_active_user, require_operator
from api.schemas.phase17 import HarborTaskValidateRequest
from core.artifacts import ArtifactError, ArtifactStore
from core.audit import AuditService
from core.auth import UserPublic
from core.config import Settings, get_settings
from core.database import get_db_session
from core.rate_limit import current_rate_limit_settings, limiter
from core.repositories import TaskRepository
from worker.celery_app import build_celery_app, celery_app as default_celery_app, check_redis_health

task_router = APIRouter(tags=["harbor-tasks"])


def _cfg(request: Request) -> Settings:
    return getattr(request.app.state, "settings", None) or get_settings()


def _rate_validate() -> str:
    return current_rate_limit_settings().rate_limit_harbor_validate


@task_router.post(
    "/jobs/{job_id}/harbor-tasks/{task_id}/validate",
    status_code=status.HTTP_202_ACCEPTED,
)
@limiter.limit(_rate_validate)
def enqueue_harbor_task_validation(
    job_id: str,
    task_id: str,
    request: Request,
    req: HarborTaskValidateRequest = Body(default_factory=HarborTaskValidateRequest),
    current_user: UserPublic = Depends(require_operator),
    db: Session = Depends(get_db_session),
):
    cfg = _cfg(request)
    task = authorize_harbor_task(db, job_id=job_id, task_id=task_id, actor=current_user, request=request)
    redis_status = check_redis_health(cfg)
    if not redis_status.get("ok"):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "detail": "Validation queue dispatch failed: Redis broker unavailable",
                "classification": "INFRASTRUCTURE_ERROR",
            },
        )
    app_ref = build_celery_app(cfg) if getattr(request.app.state, "settings", None) else default_celery_app
    async_res = app_ref.send_task(
        "worker.validate_harbor_task",
        kwargs={"job_id": str(job_id), "harbor_task_id": str(task.id), "mode": req.mode},
        queue=cfg.celery_validation_queue,
        retry=False,
    )
    AuditService.record(
        db,
        actor_user_id=current_user.id,
        action="harbor_task.validation_queued",
        resource_type="harbor_task",
        resource_id=str(task.id),
        outcome="success",
        request=request,
        details={"job_id": str(job_id), "mode": req.mode, "celery_task_id": str(async_res.id)},
    )
    db.commit()
    return {
        "queued": True,
        "job_id": str(job_id),
        "harbor_task_id": str(task.id),
        "mode": req.mode,
        "queue": cfg.celery_validation_queue,
        "celery_task_id": str(async_res.id),
    }


@task_router.get("/jobs/{job_id}/harbor-tasks/{task_id}/mutation-report")
def get_harbor_task_mutation_report(
    job_id: str,
    task_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    task = authorize_harbor_task(db, job_id=job_id, task_id=task_id, actor=current_user, request=request)
    reports = TaskRepository.list_quality_reports_for_job(db, job_id)
    qr = next((r for r in reports if str(r.harbor_task_id) == str(task.id)), None)
    if qr is None:
        raise HTTPException(status_code=404, detail="Mutation / quality report not found for this task.")
    detailed = None
    if qr.mutation_report_artifact_id:
        store = ArtifactStore.from_settings(_cfg(request))
        try:
            _, raw = store.retrieve_bytes(
                db,
                str(qr.mutation_report_artifact_id),
                actor_user_id=current_user.id,
                is_admin=(current_user.role == "admin"),
            )
            detailed = json.loads(raw.decode("utf-8"))
        except ArtifactError:
            detailed = None
    return {
        "harbor_task_id": str(task.id),
        "task_slug": task.task_slug,
        "mutation_threshold_version": qr.mutation_threshold_version,
        "mutation_threshold": float(qr.mutation_threshold),
        "mutation_kill_rate": qr.mutation_kill_rate,
        "counts": {
            "total": int(qr.mutation_total),
            "valid": int(qr.mutation_valid),
            "killed": int(qr.mutation_killed),
            "survived": int(qr.mutation_survived),
            "invalid": int(qr.mutation_invalid),
            "equivalent": int(qr.mutation_equivalent),
            "timed_out": int(qr.mutation_timed_out),
            "infra_error": int(qr.mutation_infra_error),
            "unresolved": int(qr.mutation_unresolved),
        },
        "report": detailed,
    }


@task_router.get("/jobs/{job_id}/harbor-tasks/{task_id}/package/download")
def download_harbor_task_package(
    job_id: str,
    task_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    task = authorize_harbor_task(db, job_id=job_id, task_id=task_id, actor=current_user, request=request)
    if not task.package_artifact_id:
        raise HTTPException(status_code=404, detail="Harbor task package archive unavailable.")
    store = ArtifactStore.from_settings(_cfg(request))
    try:
        art, raw = store.retrieve_bytes(
            db,
            str(task.package_artifact_id),
            actor_user_id=current_user.id,
            is_admin=(current_user.role == "admin"),
        )
    except ArtifactError as exc:
        raise HTTPException(status_code=404, detail="Harbor package artifact unavailable.") from exc
    filename = f"{task.task_slug}_v{task.task_version}.tar.gz"
    return Response(
        content=raw,
        media_type="application/gzip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Package-SHA256": art.sha256,
        },
    )

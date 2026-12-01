"""
RepoTask Forge Ownership-Aware Core API Routes (Repositories, Projects, Jobs,
Tasks, Artifacts, and Admin Management).
"""
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from api.dependencies import (
    authorize_artifact,
    authorize_harbor_task,
    authorize_job,
    authorize_project,
    require_active_user,
    require_admin,
    require_operator,
)
from core.artifacts import (
    ArtifactAccessDeniedError,
    ArtifactError,
    ArtifactIntegrityError,
    ArtifactNotFoundError,
    ArtifactSizeLimitError,
    ArtifactStore,
)
from core.audit import AuditService
from core.auth import UserPublic
from core.config import Settings, get_settings
from core.database import get_db_session
from core.models import ARTIFACT_TYPES, USER_ROLES, User
from core.path_manager import PathSecurityError
from core.repo_allowlist import (
    AllowlistError,
    get_repository_allowlist,
    validate_repository_identity,
)
from core.repositories import (
    AuditLogRepository,
    JobLogRepository,
    JobRepository,
    OutboxRepository,
    ProjectRepository,
    RepositoryRegistry,
    UserRepository,
)
from worker.cancellation import signal_redis_cancellation
from worker.celery_app import get_worker_health
from worker.dag import STAGE_BY_ID, ordered_stage_ids
from worker.outbox import OutboxDispatchError, publish_outbox_entry

forge_router = APIRouter(tags=["forge"])


def _req_settings(request: Request) -> Settings:
    return getattr(request.app.state, "settings", None) or get_settings()


class ProjectCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=2, max_length=128)
    repository: str = Field(..., min_length=3, max_length=256)
    description: str = Field("", max_length=2000)
    target_task_count: int = Field(5, ge=1, le=20)
    config_overrides: dict[str, Any] = Field(default_factory=dict)


class ProjectUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: Optional[str] = Field(None, max_length=2000)
    target_task_count: Optional[int] = Field(None, ge=1, le=20)


class JobCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snapshot_id: Optional[str] = None
    config_snapshot: dict[str, Any] = Field(default_factory=dict)

    @field_validator("config_snapshot")
    @classmethod
    def _reject_internal_fixture_keys(cls, v: dict[str, Any]) -> dict[str, Any]:
        forbidden = {"local_fixture_path", "allow_local_fixture"}
        present = forbidden.intersection(v.keys())
        if present:
            raise ValueError(
                f"Internal fixture override keys are forbidden via API: {sorted(present)}."
            )
        return v


class ArtifactUploadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    logical_name: str = Field(..., min_length=1, max_length=255)
    artifact_type: str = Field(..., min_length=1, max_length=64)
    content: str = Field(...)
    media_type: str = Field("text/plain; charset=utf-8", max_length=128)
    job_id: Optional[str] = None


class RoleUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["admin", "operator", "viewer"]


class JobCancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Optional[str] = Field(None, max_length=500)


def _serialize_project(project) -> dict[str, Any]:
    return {
        "id": str(project.id),
        "owner_id": str(project.owner_id),
        "repository_id": str(project.repository_id),
        "name": project.name,
        "description": project.description,
        "target_task_count": project.target_task_count,
        "status": project.status,
        "created_at": project.created_at.isoformat() if project.created_at else None,
    }


def _serialize_stage(stage) -> dict[str, Any]:
    return {
        "id": str(stage.id),
        "stage_name": stage.stage_name,
        "stage_order": stage.stage_order,
        "status": stage.status,
        "attempt_count": stage.attempt_count,
        "max_retries": stage.max_retries,
        "failure_classification": stage.failure_classification,
        "error_message": stage.error_message,
        "output_artifact_id": str(stage.output_artifact_id) if stage.output_artifact_id else None,
        "metrics": stage.metrics_json,
        "started_at": stage.started_at.isoformat() if stage.started_at else None,
        "finished_at": stage.finished_at.isoformat() if stage.finished_at else None,
    }


def _serialize_job(job, stages: Optional[list[Any]] = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": str(job.id),
        "project_id": str(job.project_id),
        "owner_id": str(job.owner_id),
        "snapshot_id": str(job.snapshot_id) if job.snapshot_id else None,
        "status": job.status,
        "celery_task_id": job.celery_task_id,
        "cancel_requested": bool(job.cancel_requested),
        "recovery_count": int(job.recovery_count or 0),
        "error_message": job.error_message,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "created_at": job.created_at.isoformat() if job.created_at else None,
    }
    if stages is not None:
        payload["stages"] = [_serialize_stage(s) for s in stages]
    return payload


# ── Allowlisted Repositories ──────────────────────────────────────────────────

@forge_router.get("/repositories")
def list_allowlisted_repositories(
    request: Request,
    _current_user: UserPublic = Depends(require_active_user),
):
    allowlist = get_repository_allowlist(_req_settings(request).repo_allowlist_path)
    return {
        "default_repository": allowlist.default_repository,
        "repositories": [r.model_dump() for r in allowlist.repositories],
    }


# ── Projects ──────────────────────────────────────────────────────────────────

@forge_router.post("/projects", status_code=status.HTTP_201_CREATED)
def create_project(
    request: Request,
    req: ProjectCreateRequest,
    current_user: UserPublic = Depends(require_operator),
    db: Session = Depends(get_db_session),
):
    allowlist = get_repository_allowlist(_req_settings(request).repo_allowlist_path)
    try:
        repo_cfg = validate_repository_identity(req.repository, allowlist=allowlist)
    except AllowlistError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    repo_row = RepositoryRegistry.upsert_allowlisted(
        db,
        slug=repo_cfg.slug,
        owner_name=repo_cfg.owner,
        repo_name=repo_cfg.name,
        remote_url=repo_cfg.canonical_url,
        language=repo_cfg.language,
        package_manager=repo_cfg.package_identity,
        test_runner=repo_cfg.test_framework,
        license_spdx=repo_cfg.expected_license_spdx,
        is_allowlisted=True,
    )
    existing = [
        p
        for p in ProjectRepository.list_for_owner(db, current_user.id)
        if p.name == req.name
    ]
    if existing:
        raise HTTPException(status_code=409, detail="Project name already exists")

    project = ProjectRepository.create(
        db,
        owner_id=current_user.id,
        repository_id=repo_row.id,
        name=req.name,
        description=req.description,
        target_task_count=req.target_task_count,
        config_overrides_json=req.config_overrides,
    )
    AuditService.record(
        db,
        actor_user_id=current_user.id,
        action="project.created",
        resource_type="project",
        resource_id=project.id,
        outcome="success",
        request=request,
        details={"repository": repo_cfg.slug, "name": project.name},
    )
    return _serialize_project(project)


@forge_router.get("/projects")
def list_projects(
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    rows = (
        ProjectRepository.list_all(db)
        if current_user.role == "admin"
        else ProjectRepository.list_for_owner(db, current_user.id)
    )
    return {"projects": [_serialize_project(p) for p in rows]}


@forge_router.get("/projects/{project_id}")
def get_project(
    project_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    project = authorize_project(db, project_id=project_id, actor=current_user, request=request)
    return _serialize_project(project)


@forge_router.patch("/projects/{project_id}")
def update_project(
    project_id: str,
    request: Request,
    req: ProjectUpdateRequest,
    current_user: UserPublic = Depends(require_operator),
    db: Session = Depends(get_db_session),
):
    project = authorize_project(db, project_id=project_id, actor=current_user, request=request)
    if req.description is not None:
        project.description = req.description
    if req.target_task_count is not None:
        project.target_task_count = req.target_task_count
    db.flush()
    AuditService.record(
        db,
        actor_user_id=current_user.id,
        action="project.updated",
        resource_type="project",
        resource_id=project.id,
        outcome="success",
        request=request,
    )
    return _serialize_project(project)


@forge_router.delete("/projects/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project(
    project_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_operator),
    db: Session = Depends(get_db_session),
):
    project = authorize_project(db, project_id=project_id, actor=current_user, request=request)
    AuditService.record(
        db,
        actor_user_id=current_user.id,
        action="project.deleted",
        resource_type="project",
        resource_id=project.id,
        outcome="success",
        request=request,
        details={"name": project.name},
    )
    db.delete(project)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ── Generation Jobs & Nested Tasks ────────────────────────────────────────────

@forge_router.post("/projects/{project_id}/jobs", status_code=status.HTTP_201_CREATED)
def create_generation_job(
    project_id: str,
    request: Request,
    req: JobCreateRequest,
    current_user: UserPublic = Depends(require_operator),
    db: Session = Depends(get_db_session),
):
    cfg = _req_settings(request)
    project = authorize_project(db, project_id=project_id, actor=current_user, request=request)
    allowlist = get_repository_allowlist(cfg.repo_allowlist_path)
    repo_cfg = validate_repository_identity(project.repository.slug, allowlist=allowlist)

    config_snapshot = {
        **(req.config_snapshot or {}),
        "repository_slug": repo_cfg.slug,
        "language": repo_cfg.language,
        "test_framework": repo_cfg.test_framework,
        "target_task_count": project.target_task_count,
    }
    stage_names = ordered_stage_ids()
    stage_retries = {sid: STAGE_BY_ID[sid].max_retries for sid in stage_names}

    job, outbox = JobRepository.create_with_outbox(
        db,
        project_id=project.id,
        owner_id=project.owner_id,
        snapshot_id=req.snapshot_id,
        config_snapshot_json=config_snapshot,
        stage_names=stage_names,
        stage_max_retries=stage_retries,
        task_name="worker.run_generation_job",
        queue_name=cfg.celery_default_queue,
    )
    AuditService.record(
        db,
        actor_user_id=current_user.id,
        action="job.created",
        resource_type="generation_job",
        resource_id=job.id,
        outcome="success",
        request=request,
        details={"project_id": str(project.id), "stage_count": len(stage_names)},
    )
    db.commit()

    try:
        publish_outbox_entry(db, outbox.id, settings=cfg)
        db.commit()
    except OutboxDispatchError as exc:
        JobRepository.transition_status(
            db,
            job.id,
            "failed",
            error_message=f"INFRASTRUCTURE_ERROR: {exc}",
        )
        AuditService.record(
            db,
            actor_user_id=current_user.id,
            action="job.dispatch_failed",
            resource_type="generation_job",
            resource_id=job.id,
            outcome="failure",
            request=request,
            details={"classification": "INFRASTRUCTURE_ERROR", "reason": str(exc)},
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "detail": "Generation job dispatch failed: Redis broker unavailable",
                "classification": "INFRASTRUCTURE_ERROR",
                "job_id": str(job.id),
            },
        ) from exc

    stages = JobRepository.list_stages(db, job.id)
    return _serialize_job(job, stages=stages)


@forge_router.get("/jobs/{job_id}")
def get_generation_job(
    job_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    job = authorize_job(db, job_id=job_id, actor=current_user, request=request)
    stages = JobRepository.list_stages(db, job.id)
    return _serialize_job(job, stages=stages)


@forge_router.get("/jobs/{job_id}/stages")
def list_job_stages(
    job_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    job = authorize_job(db, job_id=job_id, actor=current_user, request=request)
    stages = JobRepository.list_stages(db, job.id)
    return {"job_id": str(job.id), "stages": [_serialize_stage(s) for s in stages]}


@forge_router.get("/jobs/{job_id}/stages/{stage_name}")
def get_job_stage(
    job_id: str,
    stage_name: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    job = authorize_job(db, job_id=job_id, actor=current_user, request=request)
    stage = JobRepository.get_stage(db, job.id, stage_name)
    if not stage:
        raise HTTPException(status_code=404, detail="Stage not found")
    return _serialize_stage(stage)


@forge_router.post("/jobs/{job_id}/cancel")
def cancel_generation_job(
    job_id: str,
    request: Request,
    req: Optional[JobCancelRequest] = None,
    current_user: UserPublic = Depends(require_operator),
    db: Session = Depends(get_db_session),
):
    cfg = _req_settings(request)
    job = authorize_job(db, job_id=job_id, actor=current_user, request=request)
    if job.status in ("completed", "failed", "cancelled"):
        return {
            "job_id": str(job.id),
            "status": job.status,
            "cancel_requested": bool(job.cancel_requested),
        }
    reason = (req.reason if req else None) or "User requested job cancellation"
    updated = JobRepository.request_cancel(db, job.id, reason=reason)
    redis_signalled = signal_redis_cancellation(job.id, reason=reason, settings=cfg)
    JobLogRepository.append(
        db,
        job_id=job.id,
        level="WARNING",
        source="api",
        message="Cancellation requested by authorized operator.",
        details_json={"redis_signalled": redis_signalled},
    )
    AuditService.record(
        db,
        actor_user_id=current_user.id,
        action="job.cancelled",
        resource_type="generation_job",
        resource_id=job.id,
        outcome="success",
        request=request,
        details={"redis_signalled": redis_signalled},
    )
    return {
        "job_id": str(updated.id),
        "status": updated.status,
        "cancel_requested": bool(updated.cancel_requested),
        "redis_signalled": redis_signalled,
    }


@forge_router.post("/jobs/{job_id}/stages/{stage_name}/retry")
def retry_failed_stage(
    job_id: str,
    stage_name: str,
    request: Request,
    current_user: UserPublic = Depends(require_operator),
    db: Session = Depends(get_db_session),
):
    cfg = _req_settings(request)
    job = authorize_job(db, job_id=job_id, actor=current_user, request=request)
    stage = JobRepository.get_stage(db, job.id, stage_name)
    if not stage:
        raise HTTPException(status_code=404, detail="Stage not found")
    if stage.status != "failed":
        raise HTTPException(
            status_code=409,
            detail=f"Stage '{stage_name}' is '{stage.status}'; only failed stages can be retried.",
        )

    stage.status = "pending"
    stage.error_message = None
    stage.failure_classification = None
    stage.lease_expires_at = None
    stage.max_retries = max(stage.max_retries, stage.attempt_count + 1)

    if job.status in ("failed", "interrupted"):
        JobRepository.transition_status(db, job.id, "queued")

    outbox = OutboxRepository.enqueue_message(
        db,
        job_id=job.id,
        task_name="worker.run_generation_job",
        queue_name=cfg.celery_default_queue,
        idempotency_key=f"job:{job.id}:retry:{stage_name}:{stage.attempt_count}",
        payload_json={"job_id": str(job.id), "project_id": str(job.project_id)},
    )
    AuditService.record(
        db,
        actor_user_id=current_user.id,
        action="job.stage_retried",
        resource_type="generation_job",
        resource_id=job.id,
        outcome="success",
        request=request,
        details={"stage_name": stage_name},
    )
    db.commit()

    try:
        publish_outbox_entry(db, outbox.id, settings=cfg)
        db.commit()
    except OutboxDispatchError as exc:
        raise HTTPException(
            status_code=503,
            detail="Retry persisted but Redis broker unavailable",
        ) from exc

    return {"job_id": str(job.id), "stage_name": stage_name, "status": "queued"}


@forge_router.get("/jobs/{job_id}/logs")
def get_job_logs(
    job_id: str,
    request: Request,
    since_id: int = 0,
    limit: int = 200,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    job = authorize_job(db, job_id=job_id, actor=current_user, request=request)
    safe_limit = max(1, min(limit, 500))
    rows = JobLogRepository.list_for_job(db, job.id, since_id=since_id, limit=safe_limit)
    return {
        "job_id": str(job.id),
        "logs": [
            {
                "id": row.id,
                "stage_name": row.stage_name,
                "level": row.level,
                "source": row.source,
                "message": row.message,
                "details": row.details_json,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in rows
        ],
    }


@forge_router.get("/workers/health")
def worker_health(
    request: Request,
    _current_user: UserPublic = Depends(require_active_user),
):
    return get_worker_health(_req_settings(request))


@forge_router.get("/jobs/{job_id}/tasks/{task_id}")
def get_harbor_task(
    job_id: str,
    task_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    task = authorize_harbor_task(
        db, job_id=job_id, task_id=task_id, actor=current_user, request=request
    )
    return {
        "id": str(task.id),
        "job_id": str(task.job_id),
        "task_slug": task.task_slug,
        "task_version": task.task_version,
        "base_commit": task.base_commit,
        "lint_passed": task.lint_passed,
    }


# ── Artifacts ─────────────────────────────────────────────────────────────────

@forge_router.post("/projects/{project_id}/artifacts", status_code=status.HTTP_201_CREATED)
def upload_project_artifact(
    project_id: str,
    request: Request,
    req: ArtifactUploadRequest,
    current_user: UserPublic = Depends(require_operator),
    db: Session = Depends(get_db_session),
):
    if req.artifact_type not in ARTIFACT_TYPES:
        raise HTTPException(status_code=422, detail="Unsupported artifact_type")
    project = authorize_project(db, project_id=project_id, actor=current_user, request=request)
    if req.job_id is not None:
        job = authorize_job(db, job_id=req.job_id, actor=current_user, request=request)
        if str(job.project_id) != str(project.id):
            raise HTTPException(
                status_code=422, detail="Job does not belong to target project"
            )

    store = ArtifactStore.from_settings(_req_settings(request))
    try:
        art = store.store_text(
            db,
            text=req.content,
            logical_name=req.logical_name,
            artifact_type=req.artifact_type,
            owner_id=project.owner_id,
            media_type=req.media_type,
            project_id=project.id,
            job_id=req.job_id,
        )
    except ArtifactSizeLimitError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except (ValueError, TypeError, PathSecurityError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid artifact: {exc}") from exc
    except ArtifactError as exc:
        raise HTTPException(status_code=500, detail="Artifact storage error") from exc

    AuditService.record(
        db,
        actor_user_id=current_user.id,
        action="artifact.created",
        resource_type="artifact",
        resource_id=art.id,
        outcome="success",
        request=request,
        details={"sha256": art.sha256, "artifact_type": art.artifact_type},
    )
    return {
        "id": str(art.id),
        "sha256": art.sha256,
        "size_bytes": art.size_bytes,
        "logical_name": art.logical_name,
        "artifact_type": art.artifact_type,
    }


@forge_router.get("/artifacts/{artifact_id}")
def download_artifact(
    artifact_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    art_row = authorize_artifact(
        db, artifact_id=artifact_id, actor=current_user, request=request
    )
    store = ArtifactStore.from_settings(_req_settings(request))
    try:
        record, data = store.retrieve_bytes(
            db,
            art_row.id,
            actor_user_id=current_user.id,
            is_admin=(current_user.role == "admin"),
        )
    except ArtifactAccessDeniedError as exc:
        raise HTTPException(status_code=404, detail="Artifact not found") from exc
    except ArtifactNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Artifact not found") from exc
    except ArtifactIntegrityError as exc:
        raise HTTPException(status_code=500, detail="Artifact integrity check failed") from exc

    AuditService.record(
        db,
        actor_user_id=current_user.id,
        action="artifact.accessed",
        resource_type="artifact",
        resource_id=record.id,
        outcome="success",
        request=request,
    )
    return Response(
        content=data,
        media_type=record.media_type,
        headers={
            "X-Artifact-SHA256": record.sha256,
            "Content-Disposition": f'attachment; filename="{record.logical_name}"',
        },
    )


@forge_router.delete("/artifacts/{artifact_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_artifact(
    artifact_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_operator),
    db: Session = Depends(get_db_session),
):
    art_row = authorize_artifact(
        db, artifact_id=artifact_id, actor=current_user, request=request
    )
    store = ArtifactStore.from_settings(_req_settings(request))
    store.delete_artifact(
        db,
        art_row.id,
        actor_user_id=current_user.id,
        is_admin=(current_user.role == "admin"),
    )
    AuditService.record(
        db,
        actor_user_id=current_user.id,
        action="artifact.deleted",
        resource_type="artifact",
        resource_id=artifact_id,
        outcome="success",
        request=request,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ── Admin Management & Audit Logs ─────────────────────────────────────────────

@forge_router.get("/admin/users")
def admin_list_users(
    _admin: UserPublic = Depends(require_admin),
    db: Session = Depends(get_db_session),
):
    users = UserRepository.list_all(db)
    return {
        "users": [
            {
                "id": str(u.id),
                "username": u.username,
                "email": u.email,
                "role": u.role,
                "is_active": u.is_active,
            }
            for u in users
        ]
    }


@forge_router.patch("/admin/users/{user_id}/role")
def admin_update_user_role(
    user_id: str,
    request: Request,
    req: RoleUpdateRequest,
    admin: UserPublic = Depends(require_admin),
    db: Session = Depends(get_db_session),
):
    if req.role not in USER_ROLES:
        raise HTTPException(status_code=422, detail="Invalid role")
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    old_role = target.role
    target.role = req.role
    db.flush()
    AuditService.record(
        db,
        actor_user_id=admin.id,
        action="admin.role_changed",
        resource_type="user",
        resource_id=target.id,
        outcome="success",
        request=request,
        details={"old_role": old_role, "new_role": req.role},
    )
    return {
        "id": str(target.id),
        "username": target.username,
        "role": target.role,
        "is_active": target.is_active,
    }


@forge_router.get("/admin/audit-logs")
def admin_list_audit_logs(
    limit: int = 100,
    _admin: UserPublic = Depends(require_admin),
    db: Session = Depends(get_db_session),
):
    safe_limit = max(1, min(limit, 500))
    rows = AuditLogRepository.list_recent(db, limit=safe_limit)
    return {
        "audit_logs": [
            {
                "id": r.id,
                "actor_user_id": str(r.actor_user_id) if r.actor_user_id else None,
                "action": r.action,
                "resource_type": r.resource_type,
                "resource_id": r.resource_id,
                "outcome": r.outcome,
                "request_id": r.request_id,
                "details": r.details_json,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
    }

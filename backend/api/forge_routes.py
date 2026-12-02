"""
RepoTask Forge Ownership-Aware Core API Routes (Repositories, Projects, Jobs,
Tasks, Artifacts, and Admin Management).
"""
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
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
from core.redaction import redact_string
from core.repo_allowlist import (
    AllowlistError,
    get_repository_allowlist,
    validate_repository_identity,
)
from core.repositories import (
    AuditLogRepository,
    JobLogRepository,
    JobRepository,
    LLMCallLogRepository,
    OutboxRepository,
    ProjectRepository,
    RepositoryIndexRepository,
    RepositoryRegistry,
    TaskRepository,
    UserRepository,
)
from services.repo_intelligence.indexer import RepositoryIntelligenceService
from services.repo_intelligence.query import RepoIntelligenceQuery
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


# ── Phase 7 Repository Intelligence Query Endpoints ───────────────────────────

def _load_job_repo_query(
    db: Session,
    *,
    job_id: str,
    actor_id: str,
    settings: Settings,
) -> RepoIntelligenceQuery:
    job = JobRepository.get(db, job_id)
    if not job or not job.snapshot_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Job does not have an indexed snapshot yet.",
        )
    svc = RepositoryIntelligenceService(settings=settings)
    snap = svc.load_cached_index(db=db, snapshot_id=str(job.snapshot_id), owner_id=actor_id)
    if snap is None:
        idx = RepositoryIndexRepository.get_latest_for_snapshot(db, str(job.snapshot_id))
        if idx is None or not idx.index_artifact_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Repository intelligence index not built for this job.",
            )
        snap = svc.load_cached_index(
            db=db,
            snapshot_id=str(job.snapshot_id),
            owner_id=actor_id,
            parser_version=idx.parser_version,
            chunking_version=idx.chunking_version,
        )
    if snap is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Repository intelligence artifact unavailable.",
        )
    return RepoIntelligenceQuery(snap, settings=settings)


@forge_router.get("/jobs/{job_id}/repository-index")
def get_job_repository_index(
    job_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    job = authorize_job(db, job_id=job_id, actor=current_user, request=request)
    if not job.snapshot_id:
        raise HTTPException(status_code=404, detail="Job has no snapshot yet.")
    row = RepositoryIndexRepository.get_latest_for_snapshot(db, str(job.snapshot_id))
    if row is None:
        raise HTTPException(status_code=404, detail="Repository index not found.")
    return {
        "index_id": str(row.id),
        "snapshot_id": str(row.snapshot_id),
        "parser_version": row.parser_version,
        "chunking_version": row.chunking_version,
        "status": row.status,
        "embedding_provider": row.embedding_provider,
        "embedding_model": row.embedding_model,
        "embedding_dimensions": row.embedding_dimensions,
        "embedding_complete": row.embedding_complete,
        "file_count": row.file_count,
        "symbol_count": row.symbol_count,
        "doc_count": row.doc_count,
        "chunk_count": row.chunk_count,
        "test_mapping_count": row.test_mapping_count,
        "supported_languages": row.supported_languages_json,
        "unsupported_files": row.unsupported_files_json,
        "subsystems": row.subsystems_json,
        "index_artifact_id": str(row.index_artifact_id) if row.index_artifact_id else None,
        "checksum_sha256": row.checksum_sha256,
    }


@forge_router.get("/jobs/{job_id}/repository-index/search")
def search_job_repository_index(
    job_id: str,
    request: Request,
    q: str = Query(..., min_length=1, max_length=1000),
    top_k: int = Query(default=10, ge=1, le=50),
    subsystem: Optional[str] = Query(default=None, max_length=128),
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    authorize_job(db, job_id=job_id, actor=current_user, request=request)
    query_svc = _load_job_repo_query(
        db,
        job_id=job_id,
        actor_id=current_user.id,
        settings=_req_settings(request),
    )
    results = query_svc.search(q, top_k=max(1, min(top_k, 50)), subsystem=subsystem)
    return {
        "job_id": job_id,
        "query": q,
        "embedding_complete": query_svc.snapshot.embedding_complete,
        "results": [r.model_dump() for r in results],
    }


@forge_router.get("/jobs/{job_id}/repository-index/impact")
def get_job_symbol_impact(
    job_id: str,
    target: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    authorize_job(db, job_id=job_id, actor=current_user, request=request)
    query_svc = _load_job_repo_query(
        db,
        job_id=job_id,
        actor_id=current_user.id,
        settings=_req_settings(request),
    )
    impact = query_svc.impact_radius(target)
    tests = query_svc.get_tests_for_symbol(target)
    if not tests:
        tests = query_svc.get_tests_for_file(target)
    return {
        "job_id": job_id,
        "impact": impact,
        "related_tests": [t.model_dump() for t in tests[:25]],
    }


@forge_router.get("/jobs/{job_id}/llm-usage")
def get_job_llm_usage(
    job_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    authorize_job(db, job_id=job_id, actor=current_user, request=request)
    return LLMCallLogRepository.get_job_usage_summary(db, job_id)


# ── Phase 9 & 10 Feature Candidates & Specifications Endpoints ────────────────

def _serialize_candidate(c) -> dict[str, Any]:
    return {
        "id": str(c.id),
        "job_id": str(c.job_id),
        "snapshot_id": str(c.snapshot_id) if c.snapshot_id else None,
        "candidate_key": c.candidate_key,
        "title": c.title,
        "target_subsystem": c.target_subsystem,
        "target_files": c.target_files_json,
        "proposal_summary": c.proposal_summary,
        "rationale": c.rationale,
        "acceptance_criteria_outline": c.acceptance_criteria_outline_json,
        "task_type": c.task_type,
        "novelty_status": c.novelty_status,
        "novelty_evidence": c.novelty_evidence_json,
        "verification_checks": c.verification_checks_json,
        "score_breakdown": c.score_breakdown_json,
        "rank_score": c.rank_score,
        "selected_for_generation": bool(c.selected_for_generation),
        "created_at": c.created_at.isoformat() if c.created_at else None,
    }


@forge_router.get("/jobs/{job_id}/candidates")
def list_job_candidates(
    job_id: str,
    request: Request,
    novelty_status: Optional[str] = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    authorize_job(db, job_id=job_id, actor=current_user, request=request)
    rows = TaskRepository.list_candidates_for_job(db, job_id)
    if novelty_status:
        rows = [r for r in rows if r.novelty_status == novelty_status]
    total = len(rows)
    sliced = rows[offset : offset + limit]
    return {
        "job_id": job_id,
        "count": len(sliced),
        "total": total,
        "limit": limit,
        "offset": offset,
        "candidates": [_serialize_candidate(r) for r in sliced],
    }


@forge_router.get("/jobs/{job_id}/candidates/{candidate_id}")
def get_job_candidate(
    job_id: str,
    candidate_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    authorize_job(db, job_id=job_id, actor=current_user, request=request)
    rows = TaskRepository.list_candidates_for_job(db, job_id)
    match = next((r for r in rows if str(r.id) == candidate_id), None)
    if match is None:
        raise HTTPException(status_code=404, detail="Feature candidate not found.")
    return _serialize_candidate(match)


def _serialize_specification(s) -> dict[str, Any]:
    return {
        "id": str(s.id),
        "candidate_id": str(s.candidate_id),
        "version": s.version,
        "instruction_md_artifact_id": str(s.instruction_md_artifact_id)
        if s.instruction_md_artifact_id
        else None,
        "spec_json_artifact_id": str(s.spec_json_artifact_id) if s.spec_json_artifact_id else None,
        "leakage_check_passed": bool(s.leakage_check_passed),
        "lint_status": s.lint_status,
        "lint_findings": s.lint_findings_json,
        "clarity_score": s.clarity_score,
        "clarity_breakdown": s.clarity_breakdown_json,
        "repair_attempts": int(s.repair_attempts or 0),
        "immutable_locked": bool(s.immutable_locked),
        "content_sha256": s.content_sha256,
        "created_at": s.created_at.isoformat() if s.created_at else None,
    }


@forge_router.get("/jobs/{job_id}/specifications")
def list_job_specifications(
    job_id: str,
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    authorize_job(db, job_id=job_id, actor=current_user, request=request)
    rows = TaskRepository.list_specifications_for_job(db, job_id)
    total = len(rows)
    sliced = rows[offset : offset + limit]
    return {
        "job_id": job_id,
        "count": len(sliced),
        "total": total,
        "limit": limit,
        "offset": offset,
        "specifications": [_serialize_specification(r) for r in sliced],
    }


@forge_router.get("/jobs/{job_id}/specifications/{spec_id}/instruction")
def get_job_specification_instruction(
    job_id: str,
    spec_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    authorize_job(db, job_id=job_id, actor=current_user, request=request)
    rows = TaskRepository.list_specifications_for_job(db, job_id)
    spec = next((r for r in rows if str(r.id) == spec_id), None)
    if spec is None or not spec.instruction_md_artifact_id:
        raise HTTPException(status_code=404, detail="Specification instruction artifact not found.")
    store = ArtifactStore.from_settings(_req_settings(request))
    _art, raw = store.retrieve_bytes(
        db,
        str(spec.instruction_md_artifact_id),
        actor_user_id=current_user.id,
        is_admin=(current_user.role == "admin"),
    )
    return {
        "spec_id": spec_id,
        "version": spec.version,
        "content_sha256": spec.content_sha256,
        "instruction_md": raw.decode("utf-8"),
    }


def _serialize_reference_patch(p) -> dict[str, Any]:
    return {
        "id": str(p.id),
        "spec_id": str(p.spec_id),
        "snapshot_id": str(p.snapshot_id) if p.snapshot_id else None,
        "version": p.version,
        "base_commit": p.base_commit,
        "plan_artifact_id": str(p.plan_artifact_id) if p.plan_artifact_id else None,
        "patch_artifact_id": str(p.patch_artifact_id) if p.patch_artifact_id else None,
        "solve_sh_artifact_id": str(p.solve_sh_artifact_id) if p.solve_sh_artifact_id else None,
        "patch_sha256": p.patch_sha256,
        "files_changed": list(p.files_changed_json or []),
        "lines_added": int(p.lines_added or 0),
        "lines_removed": int(p.lines_removed or 0),
        "git_apply_clean": bool(p.git_apply_clean),
        "sast_passed": bool(p.sast_passed),
        "verification_status": p.verification_status,
        "verification_report": dict(p.verification_report_json or {}),
        "repair_attempts": int(p.repair_attempts or 0),
        "provider": p.provider,
        "model": p.model,
        "llm_cost_usd": p.llm_cost_usd,
        "created_at": p.created_at.isoformat() if p.created_at else None,
    }


@forge_router.get("/jobs/{job_id}/patches")
def list_job_patches(
    job_id: str,
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    authorize_job(db, job_id=job_id, actor=current_user, request=request)
    rows = TaskRepository.list_patches_for_job(db, job_id)
    total = len(rows)
    sliced = rows[offset : offset + limit]
    return {
        "job_id": job_id,
        "count": len(sliced),
        "total": total,
        "limit": limit,
        "offset": offset,
        "patches": [_serialize_reference_patch(r) for r in sliced],
    }


@forge_router.get("/jobs/{job_id}/patches/{patch_id}")
def get_job_patch(
    job_id: str,
    patch_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    authorize_job(db, job_id=job_id, actor=current_user, request=request)
    rows = TaskRepository.list_patches_for_job(db, job_id)
    patch = next((r for r in rows if str(r.id) == patch_id), None)
    if patch is None:
        raise HTTPException(status_code=404, detail="Reference patch not found.")
    data = _serialize_reference_patch(patch)
    if patch.patch_artifact_id:
        store = ArtifactStore.from_settings(_req_settings(request))
        _, raw = store.retrieve_bytes(
            db,
            str(patch.patch_artifact_id),
            actor_user_id=current_user.id,
            is_admin=(current_user.role == "admin"),
        )
        data["unified_diff"] = raw.decode("utf-8", errors="replace")
    return data


def _serialize_test_suite(s) -> dict[str, Any]:
    return {
        "id": str(s.id),
        "patch_id": str(s.patch_id),
        "version": s.version,
        "fail_to_pass": list(s.fail_to_pass_json or []),
        "pass_to_pass": list(s.pass_to_pass_json or []),
        "test_files_artifact_id": str(s.test_files_artifact_id)
        if s.test_files_artifact_id
        else None,
        "test_sh_artifact_id": str(s.test_sh_artifact_id) if s.test_sh_artifact_id else None,
        "test_suite_sha256": s.test_suite_sha256,
        "offline_policy_passed": bool(s.offline_policy_passed),
        "differential_status": s.differential_status,
        "criteria_mapping": dict(s.criteria_mapping_json or {}),
        "baseline_execution": dict(s.baseline_execution_json or {}),
        "patched_execution": dict(s.patched_execution_json or {}),
        "selection_report": dict(s.selection_report_json or {}),
        "provider": s.provider,
        "model": s.model,
        "created_at": s.created_at.isoformat() if s.created_at else None,
    }


@forge_router.get("/jobs/{job_id}/test-suites")
def list_job_test_suites(
    job_id: str,
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    authorize_job(db, job_id=job_id, actor=current_user, request=request)
    rows = TaskRepository.list_test_suites_for_job(db, job_id)
    total = len(rows)
    sliced = rows[offset : offset + limit]
    return {
        "job_id": job_id,
        "count": len(sliced),
        "total": total,
        "limit": limit,
        "offset": offset,
        "test_suites": [_serialize_test_suite(r) for r in sliced],
    }


@forge_router.get("/jobs/{job_id}/test-suites/{suite_id}")
def get_job_test_suite(
    job_id: str,
    suite_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    authorize_job(db, job_id=job_id, actor=current_user, request=request)
    rows = TaskRepository.list_test_suites_for_job(db, job_id)
    suite = next((r for r in rows if str(r.id) == suite_id), None)
    if suite is None:
        raise HTTPException(status_code=404, detail="Test suite not found.")
    data = _serialize_test_suite(suite)
    store = ArtifactStore.from_settings(_req_settings(request))
    if suite.test_files_artifact_id:
        _, raw = store.retrieve_bytes(
            db,
            str(suite.test_files_artifact_id),
            actor_user_id=current_user.id,
            is_admin=(current_user.role == "admin"),
        )
        data["test_bundle"] = raw.decode("utf-8", errors="replace")
    if suite.test_sh_artifact_id:
        _, sh_raw = store.retrieve_bytes(
            db,
            str(suite.test_sh_artifact_id),
            actor_user_id=current_user.id,
            is_admin=(current_user.role == "admin"),
        )
        data["test_sh"] = sh_raw.decode("utf-8", errors="replace")
    return data


def _serialize_harbor_task(t) -> dict[str, Any]:
    return {
        "id": str(t.id),
        "job_id": str(t.job_id),
        "candidate_id": str(t.candidate_id) if t.candidate_id else None,
        "test_suite_id": str(t.test_suite_id) if t.test_suite_id else None,
        "task_slug": t.task_slug,
        "task_version": t.task_version,
        "base_commit": t.base_commit,
        "harbor_schema_version": t.harbor_schema_version,
        "harbor_version": t.harbor_version,
        "package_dir": t.package_dir,
        "status": t.status,
        "lint_passed": bool(t.lint_passed),
        "lint_report": dict(t.lint_report_json or {}),
        "manifest": dict(t.manifest_json or {}),
        "package_checksum_sha256": t.package_checksum_sha256,
        "package_artifact_id": str(t.package_artifact_id) if t.package_artifact_id else None,
        "is_final_selected": bool(t.is_final_selected),
        "created_at": t.created_at.isoformat() if t.created_at else None,
    }


@forge_router.get("/jobs/{job_id}/harbor-tasks")
def list_job_harbor_tasks(
    job_id: str,
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    authorize_job(db, job_id=job_id, actor=current_user, request=request)
    rows = TaskRepository.list_harbor_tasks_for_job(db, job_id)
    total = len(rows)
    sliced = rows[offset : offset + limit]
    return {
        "job_id": job_id,
        "count": len(sliced),
        "total": total,
        "limit": limit,
        "offset": offset,
        "harbor_tasks": [_serialize_harbor_task(r) for r in sliced],
    }


@forge_router.get("/jobs/{job_id}/harbor-tasks/{task_id}")
def get_job_harbor_task(
    job_id: str,
    task_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    authorize_job(db, job_id=job_id, actor=current_user, request=request)
    rows = TaskRepository.list_harbor_tasks_for_job(db, job_id)
    task = next((r for r in rows if str(r.id) == task_id), None)
    if task is None:
        raise HTTPException(status_code=404, detail="Harbor task not found.")
    return _serialize_harbor_task(task)


def _serialize_validation_run(v) -> dict[str, Any]:
    meta = dict(v.validation_metadata_json or {})
    meta.pop("host_env", None)
    return {
        "id": str(v.id),
        "harbor_task_id": str(v.harbor_task_id),
        "job_id": str(v.job_id) if v.job_id else None,
        "mode": v.mode,
        "harbor_version": v.harbor_version,
        "harbor_run_id": v.harbor_run_id,
        "harbor_trial_id": v.harbor_trial_id,
        "attempt_number": int(v.attempt_number or 1),
        "cli_command": redact_string(v.cli_command or ""),
        "exit_code": v.exit_code,
        "status": v.status,
        "reward": v.reward,
        "exception_type": v.exception_type,
        "cleanup_status": v.cleanup_status,
        "container_ids": list(v.container_ids_json or []),
        "duration_sec": float(v.duration_sec or 0.0),
        "result_json_artifact_id": str(v.result_json_artifact_id) if v.result_json_artifact_id else None,
        "stdout_artifact_id": str(v.stdout_artifact_id) if v.stdout_artifact_id else None,
        "stderr_artifact_id": str(v.stderr_artifact_id) if v.stderr_artifact_id else None,
        "test_stdout_artifact_id": str(v.test_stdout_artifact_id) if v.test_stdout_artifact_id else None,
        "validation_metadata": meta,
        "executed_at": v.executed_at.isoformat() if v.executed_at else None,
    }


def _read_bounded_artifact_preview(
    db: Session,
    store: ArtifactStore,
    artifact_id: Optional[str],
    *,
    current_user: UserPublic,
    max_bytes: int = 8192,
) -> Optional[dict[str, Any]]:
    if not artifact_id:
        return None
    try:
        art, raw = store.retrieve_bytes(
            db,
            str(artifact_id),
            actor_user_id=current_user.id,
            is_admin=(current_user.role == "admin"),
        )
    except ArtifactError:
        return None
    truncated = len(raw) > max_bytes
    text = redact_string(raw[:max_bytes].decode("utf-8", errors="replace"))
    return {
        "artifact_id": str(art.id),
        "sha256": art.sha256,
        "size_bytes": len(raw),
        "truncated": truncated,
        "preview": text,
    }


@forge_router.get("/jobs/{job_id}/harbor-tasks/{task_id}/validations")
def list_harbor_task_validations(
    job_id: str,
    task_id: str,
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    ht = authorize_harbor_task(db, job_id=job_id, task_id=task_id, actor=current_user, request=request)
    runs = TaskRepository.list_validation_runs_for_task(db, str(ht.id))
    total = len(runs)
    sliced = runs[offset : offset + limit]
    return {
        "job_id": job_id,
        "harbor_task_id": str(ht.id),
        "task_slug": ht.task_slug,
        "task_version": ht.task_version,
        "count": len(sliced),
        "total": total,
        "limit": limit,
        "offset": offset,
        "validations": [_serialize_validation_run(r) for r in sliced],
    }


@forge_router.get("/jobs/{job_id}/harbor-tasks/{task_id}/validations/{validation_id}")
def get_harbor_task_validation_detail(
    job_id: str,
    task_id: str,
    validation_id: str,
    request: Request,
    include_logs: bool = Query(default=True),
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    ht = authorize_harbor_task(db, job_id=job_id, task_id=task_id, actor=current_user, request=request)
    vrun = TaskRepository.get_validation_run(db, validation_id)
    if vrun is None or str(vrun.harbor_task_id) != str(ht.id):
        raise HTTPException(status_code=404, detail="Validation run not found.")

    data = _serialize_validation_run(vrun)
    if include_logs:
        store = ArtifactStore.from_settings(get_settings())
        data["logs"] = {
            "cli_stdout": _read_bounded_artifact_preview(
                db, store, vrun.stdout_artifact_id, current_user=current_user
            ),
            "cli_stderr": _read_bounded_artifact_preview(
                db, store, vrun.stderr_artifact_id, current_user=current_user
            ),
            "result_json": _read_bounded_artifact_preview(
                db, store, vrun.result_json_artifact_id, current_user=current_user
            ),
            "test_stdout": _read_bounded_artifact_preview(
                db, store, vrun.test_stdout_artifact_id, current_user=current_user
            ),
        }
    return data


@forge_router.get("/jobs/{job_id}/validation-summary")
def get_job_validation_summary(
    job_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    authorize_job(db, job_id=job_id, actor=current_user, request=request)
    tasks = TaskRepository.list_harbor_tasks_for_job(db, job_id)
    latest_by_slug: dict[str, Any] = {}
    for t in tasks:
        if t.task_slug not in latest_by_slug:
            latest_by_slug[t.task_slug] = t

    runs = TaskRepository.list_validation_runs_for_job(db, job_id)
    runs_by_task: dict[str, list[Any]] = {}
    for r in runs:
        runs_by_task.setdefault(str(r.harbor_task_id), []).append(r)

    task_summaries: list[dict[str, Any]] = []
    nop_passed = 0
    oracle_passed = 0
    crashed = 0
    cleanup_pending_or_failed = 0

    for slug in sorted(latest_by_slug):
        ht = latest_by_slug[slug]
        truns = runs_by_task.get(str(ht.id), [])
        latest_nop = next((r for r in reversed(truns) if r.mode == "nop"), None)
        latest_oracle = next((r for r in reversed(truns) if r.mode == "oracle"), None)
        nop_ok = bool(latest_nop and latest_nop.status == "passed" and latest_nop.reward == 0.0)
        oracle_ok = bool(
            latest_oracle and latest_oracle.status == "passed" and latest_oracle.reward == 1.0
        )
        if nop_ok:
            nop_passed += 1
        if oracle_ok:
            oracle_passed += 1
        if (latest_nop and latest_nop.status == "crashed") or (
            latest_oracle and latest_oracle.status == "crashed"
        ):
            crashed += 1
        for r in truns:
            if r.cleanup_status not in ("CLEANED", "ALREADY_REMOVED"):
                cleanup_pending_or_failed += 1
        task_summaries.append(
            {
                "harbor_task_id": str(ht.id),
                "task_slug": ht.task_slug,
                "task_version": ht.task_version,
                "nop": _serialize_validation_run(latest_nop) if latest_nop else None,
                "oracle": _serialize_validation_run(latest_oracle) if latest_oracle else None,
                "validated": nop_ok and oracle_ok,
            }
        )

    return {
        "job_id": job_id,
        "latest_task_count": len(latest_by_slug),
        "total_harbor_task_versions": len(tasks),
        "total_validation_runs": len(runs),
        "nop_passed_count": nop_passed,
        "oracle_passed_count": oracle_passed,
        "crashed_count": crashed,
        "cleanup_pending_or_failed_count": cleanup_pending_or_failed,
        "tasks": task_summaries,
    }

"""
Centralized FastAPI authorization dependencies and service-layer ownership checks.

Cross-user access policy:
- Missing resources AND unauthorized cross-user access attempts return 404
  ("Resource not found") to prevent IDOR resource enumeration, while recording
  a persistent `access.denied` AuditLog entry.
- Authenticated users lacking the required role for an operation receive 403
  ("Insufficient permissions"), with `rbac.denied` logged.
- Administrative overrides on another user's resource are permitted ONLY for
  `admin` role and recorded as `admin.override_access` in `AuditLog`.
"""
from __future__ import annotations

from typing import Any, Callable

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from core.audit import AuditService
from core.auth import UserPublic, require_user
from core.database import get_db_session
from core.models import (
    USER_ROLES,
    Artifact,
    GenerationJob,
    HarborTask,
    PipelineModel,
    Project,
    ResearchSessionModel,
)
from core.repositories import PipelineRepository


def require_active_user(
    current_user: UserPublic = Depends(require_user),
) -> UserPublic:
    """Ensure the authenticated user account is active."""
    if not current_user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return current_user


def require_role(*allowed_roles: str) -> Callable[[UserPublic, Request, Session], UserPublic]:
    """Dependency factory enforcing validated RBAC roles."""
    for role in allowed_roles:
        if role not in USER_ROLES:
            raise ValueError(f"Unknown role in require_role: '{role}'")

    def _checker(
        request: Request,
        current_user: UserPublic = Depends(require_active_user),
        db: Session = Depends(get_db_session),
    ) -> UserPublic:
        if current_user.role not in allowed_roles:
            AuditService.record_isolated(
                actor_user_id=current_user.id,
                action="rbac.denied",
                resource_type="endpoint",
                resource_id=request.url.path,
                outcome="denied",
                request=request,
                details={
                    "user_role": current_user.role,
                    "required_roles": list(allowed_roles),
                },
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions",
            )
        return current_user

    return _checker


require_admin = require_role("admin")
require_operator = require_role("admin", "operator")


def _check_ownership(
    db: Session,
    *,
    actor: UserPublic,
    owner_id: str | None,
    resource_type: str,
    resource_id: str,
    request: Request | None = None,
) -> None:
    """Enforce ownership or audited administrative override at service/query layer."""
    if owner_id is not None and str(owner_id) == str(actor.id):
        return
    if actor.role == "admin":
        AuditService.record(
            db,
            actor_user_id=actor.id,
            action="admin.override_access",
            resource_type=resource_type,
            resource_id=resource_id,
            outcome="success",
            request=request,
            details={"target_owner_id": str(owner_id) if owner_id else None},
        )
        return
    AuditService.record_isolated(
        actor_user_id=actor.id,
        action="access.denied",
        resource_type=resource_type,
        resource_id=resource_id,
        outcome="denied",
        request=request,
        details={"actor_role": actor.role},
    )
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"{resource_type.replace('_', ' ').title()} not found",
    )


def authorize_project(
    db: Session,
    *,
    project_id: str,
    actor: UserPublic,
    request: Request | None = None,
) -> Project:
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    _check_ownership(
        db,
        actor=actor,
        owner_id=project.owner_id,
        resource_type="project",
        resource_id=project_id,
        request=request,
    )
    return project


def authorize_job(
    db: Session,
    *,
    job_id: str,
    actor: UserPublic,
    request: Request | None = None,
) -> GenerationJob:
    job = db.get(GenerationJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Generation job not found")
    effective_owner = job.owner_id or (job.project.owner_id if job.project else None)
    _check_ownership(
        db,
        actor=actor,
        owner_id=effective_owner,
        resource_type="generation_job",
        resource_id=job_id,
        request=request,
    )
    return job


def authorize_harbor_task(
    db: Session,
    *,
    job_id: str,
    task_id: str,
    actor: UserPublic,
    request: Request | None = None,
) -> HarborTask:
    job = authorize_job(db, job_id=job_id, actor=actor, request=request)
    task = db.get(HarborTask, task_id)
    if not task or str(task.job_id) != str(job.id):
        raise HTTPException(status_code=404, detail="Harbor task not found")
    return task


def authorize_artifact(
    db: Session,
    *,
    artifact_id: str,
    actor: UserPublic,
    request: Request | None = None,
) -> Artifact:
    artifact = db.get(Artifact, artifact_id)
    if not artifact:
        raise HTTPException(status_code=404, detail="Artifact not found")
    effective_owner = artifact.owner_id
    if effective_owner is None and artifact.project is not None:
        effective_owner = artifact.project.owner_id
    _check_ownership(
        db,
        actor=actor,
        owner_id=effective_owner,
        resource_type="artifact",
        resource_id=artifact_id,
        request=request,
    )
    return artifact


def authorize_pipeline(
    db: Session,
    *,
    pipeline_id: str,
    actor: UserPublic,
    request: Request | None = None,
) -> dict[str, Any]:
    row = db.get(PipelineModel, pipeline_id)
    if not row:
        raise HTTPException(status_code=404, detail="Pipeline not found")
    _check_ownership(
        db,
        actor=actor,
        owner_id=row.owner_id,
        resource_type="pipeline",
        resource_id=pipeline_id,
        request=request,
    )
    return row.to_dict()


def authorize_research_session(
    db: Session,
    *,
    session_id: str,
    actor: UserPublic,
    request: Request | None = None,
) -> dict[str, Any]:
    sess = db.get(ResearchSessionModel, session_id)
    if not sess:
        raise HTTPException(status_code=404, detail="Research session not found")
    parent_pipeline = db.get(PipelineModel, sess.pipeline_id)
    owner_id = parent_pipeline.owner_id if parent_pipeline else None
    _check_ownership(
        db,
        actor=actor,
        owner_id=owner_id,
        resource_type="research_session",
        resource_id=session_id,
        request=request,
    )
    return sess.to_dict()


def require_project_owner(
    project_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
) -> Project:
    """Reusable FastAPI dependency verifying ownership of `{project_id}`."""
    return authorize_project(db, project_id=project_id, actor=current_user, request=request)


def require_resource_owner(
    resource_type: str,
) -> Callable[..., Any]:
    """Dependency factory verifying ownership of project/job/artifact/pipeline resources."""

    def _guard(
        request: Request,
        current_user: UserPublic = Depends(require_active_user),
        db: Session = Depends(get_db_session),
    ) -> Any:
        params = request.path_params
        if resource_type == "project":
            return authorize_project(
                db, project_id=params["project_id"], actor=current_user, request=request
            )
        if resource_type == "job":
            return authorize_job(
                db, job_id=params["job_id"], actor=current_user, request=request
            )
        if resource_type == "artifact":
            return authorize_artifact(
                db, artifact_id=params["artifact_id"], actor=current_user, request=request
            )
        if resource_type == "pipeline":
            return authorize_pipeline(
                db, pipeline_id=params["pipeline_id"], actor=current_user, request=request
            )
        raise ValueError(f"Unsupported resource_type '{resource_type}'")

    return _guard

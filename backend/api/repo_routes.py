"""Repository acquisition and snapshot listing API routes (Phase 17)."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from api.dependencies import require_active_user, require_operator
from api.schemas.phase17 import RepoAcquireRequest, RepoAcquireResponse
from core.audit import AuditService
from core.auth import UserPublic
from core.config import Settings, get_settings
from core.database import get_db_session
from core.models import Repository, RepositorySnapshot
from core.rate_limit import current_rate_limit_settings, limiter
from core.redaction import redact_string
from core.repo_allowlist import AllowlistError, get_repository_allowlist, validate_repository_identity
from core.repositories import RepositoryRegistry, SnapshotRepository
from services.repo_service import (
    CleanRepoVerifier,
    CommitSelector,
    RepoAcquirer,
    RepoServiceError,
    RepositoryIdentityVerifier,
)

repo_router = APIRouter(tags=["repositories"])


def _cfg(request: Request) -> Settings:
    return getattr(request.app.state, "settings", None) or get_settings()


def _rate_acquire() -> str:
    return current_rate_limit_settings().rate_limit_repo_acquire


@repo_router.post(
    "/repositories/{owner}/{repo}/acquire",
    response_model=RepoAcquireResponse,
    status_code=status.HTTP_201_CREATED,
)
@limiter.limit(_rate_acquire)
def acquire_repository_snapshot(
    owner: str,
    repo: str,
    request: Request,
    req: RepoAcquireRequest = Body(default_factory=RepoAcquireRequest),
    current_user: UserPublic = Depends(require_operator),
    db: Session = Depends(get_db_session),
):
    cfg = _cfg(request)
    slug = f"{owner}/{repo}"
    allowlist = get_repository_allowlist(cfg.repo_allowlist_path)
    try:
        allowed_cfg = validate_repository_identity(slug, allowlist=allowlist)
    except AllowlistError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    repo_row = RepositoryRegistry.upsert_allowlisted(
        db,
        slug=allowed_cfg.slug,
        owner_name=allowed_cfg.owner,
        repo_name=allowed_cfg.name,
        remote_url=allowed_cfg.canonical_url,
        language=allowed_cfg.language,
        package_manager=allowed_cfg.package_identity,
        test_runner=allowed_cfg.test_framework,
        license_spdx=allowed_cfg.expected_license_spdx,
        is_allowlisted=True,
    )

    try:
        acquirer = RepoAcquirer(settings=cfg, allowlist=allowlist)
        acquired = acquirer.acquire(
            allowed_cfg.slug,
            workspace_scope=f"api_{uuid.uuid4().hex[:12]}",
        )
        CleanRepoVerifier(settings=cfg).verify(acquired.local_path, allowed_cfg)
        selected = CommitSelector(settings=cfg).select_and_checkout(
            acquired.local_path, requested_ref=req.git_ref
        )
        identity = RepositoryIdentityVerifier().verify(acquired.local_path, allowed_cfg)
    except RepoServiceError as exc:
        raise HTTPException(status_code=422, detail=redact_string(str(exc))) from exc

    existing = SnapshotRepository.get_by_repo_and_sha(db, str(repo_row.id), selected.commit_sha)
    if existing is None:
        snap = SnapshotRepository.create(
            db,
            repository_id=str(repo_row.id),
            git_ref=selected.git_ref,
            commit_sha=selected.commit_sha,
            tag_object_sha=selected.tag_object_sha,
            commit_timestamp=selected.commit_timestamp,
            package_version=identity.package_version,
            license_spdx=identity.license_spdx,
            is_clean=True,
            verification_json={"checks": identity.checks, "source": "api_acquire"},
        )
    else:
        snap = existing

    AuditService.record(
        db,
        actor_user_id=current_user.id,
        action="repository.acquired",
        resource_type="repository_snapshot",
        resource_id=str(snap.id),
        outcome="success",
        request=request,
        details={"slug": allowed_cfg.slug, "commit_sha": snap.commit_sha},
    )
    db.commit()

    return RepoAcquireResponse(
        repository_id=str(repo_row.id),
        snapshot_id=str(snap.id),
        slug=allowed_cfg.slug,
        git_ref=snap.git_ref,
        commit_sha=snap.commit_sha,
        license_spdx=snap.license_spdx or allowed_cfg.expected_license_spdx,
        is_clean=bool(snap.is_clean),
    )


@repo_router.get("/repositories/{owner}/{repo}/snapshots")
def list_repository_snapshots(
    owner: str,
    repo: str,
    request: Request,
    limit: int = Query(default=50, ge=1),
    offset: int = Query(default=0, ge=0),
    _current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    cfg = _cfg(request)
    safe_limit = min(limit, int(cfg.api_max_page_limit))
    slug = f"{owner}/{repo}"
    try:
        validate_repository_identity(slug, allowlist=get_repository_allowlist(cfg.repo_allowlist_path))
    except AllowlistError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    repo_row = db.scalar(select(Repository).where(Repository.slug == slug))
    if repo_row is None:
        return {"repository": slug, "limit": safe_limit, "offset": offset, "snapshots": []}

    rows = list(
        db.scalars(
            select(RepositorySnapshot)
            .where(RepositorySnapshot.repository_id == str(repo_row.id))
            .order_by(RepositorySnapshot.verified_at.desc())
            .offset(offset)
            .limit(safe_limit)
        ).all()
    )
    return {
        "repository": slug,
        "limit": safe_limit,
        "offset": offset,
        "snapshots": [
            {
                "id": str(s.id),
                "git_ref": s.git_ref,
                "commit_sha": s.commit_sha,
                "package_version": s.package_version,
                "license_spdx": s.license_spdx,
                "is_clean": bool(s.is_clean),
                "verified_at": s.verified_at.isoformat() if s.verified_at else None,
            }
            for s in rows
        ],
    }

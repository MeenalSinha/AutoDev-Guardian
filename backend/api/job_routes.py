"""Paginated job listing, quality/diversity inspection & evidence bundle API routes (Phase 17)."""
from __future__ import annotations

import json
from typing import Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from api.dependencies import authorize_job, require_active_user, require_operator
from api.schemas.phase17 import (
    EvidenceBundleExportRequest,
    EvidenceBundleSummaryResponse,
    JobListItemResponse,
    PaginatedJobsResponse,
    QualityReportSummaryResponse,
)
from core.artifacts import ArtifactError, ArtifactStore
from core.audit import AuditService
from core.auth import UserPublic
from core.config import Settings, get_settings
from core.database import get_db_session
from core.models import GenerationJob
from core.rate_limit import current_rate_limit_settings, limiter
from core.repositories import EvidenceBundleRepository, TaskRepository
from services.bundle_exporter import BundleExporter, BundleExportError
from services.evidence_reporter import EvidenceCompletenessError
from services.metrics import METRICS
from services.secret_scanner import SecretScanBlockedError

job_router = APIRouter(tags=["jobs", "evidence"])


def _cfg(request: Request) -> Settings:
    return getattr(request.app.state, "settings", None) or get_settings()


def _rate_export() -> str:
    return current_rate_limit_settings().rate_limit_evidence_export


def _serialize_bundle(b) -> EvidenceBundleSummaryResponse:
    return EvidenceBundleSummaryResponse(
        id=str(b.id),
        job_id=str(b.job_id),
        version=int(b.version),
        export_profile=b.export_profile,
        status=b.status,
        schema_version=b.schema_version,
        exporter_version=b.exporter_version,
        base_commit=b.base_commit,
        selected_task_ids=list(b.selected_task_ids_json or []),
        bundle_artifact_id=str(b.bundle_artifact_id) if b.bundle_artifact_id else None,
        job_evidence_artifact_id=str(b.job_evidence_artifact_id) if b.job_evidence_artifact_id else None,
        validation_report_artifact_id=(
            str(b.validation_report_artifact_id) if b.validation_report_artifact_id else None
        ),
        manifest_artifact_id=str(b.manifest_artifact_id) if b.manifest_artifact_id else None,
        archive_sha256=b.archive_sha256,
        archive_size_bytes=int(b.archive_size_bytes or 0),
        secret_scan_report=dict(b.secret_scan_report_json or {}),
        created_at=b.created_at.isoformat() if b.created_at else None,
    )


@job_router.get("/jobs", response_model=PaginatedJobsResponse)
def list_generation_jobs(
    request: Request,
    status_filter: Optional[str] = Query(default=None, alias="status"),
    limit: Optional[int] = Query(default=None, ge=1),
    offset: int = Query(default=0, ge=0),
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    cfg = _cfg(request)
    eff_limit = min(limit if limit is not None else int(cfg.api_default_page_limit), int(cfg.api_max_page_limit))
    base_stmt = select(GenerationJob)
    cnt_stmt = select(func.count(GenerationJob.id))
    if current_user.role != "admin":
        base_stmt = base_stmt.where(GenerationJob.owner_id == current_user.id)
        cnt_stmt = cnt_stmt.where(GenerationJob.owner_id == current_user.id)
    if status_filter:
        base_stmt = base_stmt.where(GenerationJob.status == status_filter)
        cnt_stmt = cnt_stmt.where(GenerationJob.status == status_filter)

    total = int(db.scalar(cnt_stmt) or 0)
    rows = list(
        db.scalars(
            base_stmt.order_by(GenerationJob.created_at.desc()).offset(offset).limit(eff_limit)
        ).all()
    )
    return PaginatedJobsResponse(
        total=total,
        limit=eff_limit,
        offset=offset,
        jobs=[
            JobListItemResponse(
                id=str(j.id),
                project_id=str(j.project_id),
                owner_id=str(j.owner_id),
                snapshot_id=str(j.snapshot_id) if j.snapshot_id else None,
                status=j.status,
                cancel_requested=bool(j.cancel_requested),
                llm_tokens_in=int(j.llm_tokens_in or 0),
                llm_tokens_out=int(j.llm_tokens_out or 0),
                llm_cost_usd=float(j.llm_cost_usd or 0.0),
                created_at=j.created_at.isoformat() if j.created_at else None,
                started_at=j.started_at.isoformat() if j.started_at else None,
                finished_at=j.finished_at.isoformat() if j.finished_at else None,
            )
            for j in rows
        ],
    )


@job_router.get("/jobs/{job_id}/quality-reports")
def list_job_quality_reports(
    job_id: str,
    request: Request,
    limit: Optional[int] = Query(default=None, ge=1),
    offset: int = Query(default=0, ge=0),
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    authorize_job(db, job_id=job_id, actor=current_user, request=request)
    cfg = _cfg(request)
    eff_limit = min(limit if limit is not None else int(cfg.api_default_page_limit), int(cfg.api_max_page_limit))
    rows = TaskRepository.list_quality_reports_for_job(db, job_id)
    sliced = rows[offset : offset + eff_limit]
    return {
        "job_id": job_id,
        "total": len(rows),
        "limit": eff_limit,
        "offset": offset,
        "quality_reports": [
            QualityReportSummaryResponse(
                id=str(r.id),
                harbor_task_id=str(r.harbor_task_id),
                rubric_version=r.rubric_version,
                mutation_threshold_version=r.mutation_threshold_version,
                mutation_threshold=float(r.mutation_threshold),
                mutation_total=int(r.mutation_total),
                mutation_valid=int(r.mutation_valid),
                mutation_killed=int(r.mutation_killed),
                mutation_survived=int(r.mutation_survived),
                mutation_kill_rate=r.mutation_kill_rate,
                overall_score=float(r.overall_score),
                verdict=r.verdict,
                selection_status=r.selection_status,
                similarity_max=r.similarity_max,
                rationale=r.rationale,
            ).model_dump()
            for r in sliced
        ],
    }


@job_router.get("/jobs/{job_id}/diversity-report")
def get_job_diversity_report(
    job_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    authorize_job(db, job_id=job_id, actor=current_user, request=request)
    reports = TaskRepository.list_quality_reports_for_job(db, job_id)
    art_id = next((r.diversity_report_artifact_id for r in reports if r.diversity_report_artifact_id), None)
    if not art_id:
        raise HTTPException(status_code=404, detail="Diversity report not yet available for this job.")
    store = ArtifactStore.from_settings(_cfg(request))
    try:
        _, raw = store.retrieve_bytes(
            db, str(art_id), actor_user_id=current_user.id, is_admin=(current_user.role == "admin")
        )
    except ArtifactError as exc:
        raise HTTPException(status_code=404, detail="Diversity report artifact unavailable.") from exc
    return json.loads(raw.decode("utf-8"))


@job_router.post(
    "/jobs/{job_id}/evidence/export",
    response_model=EvidenceBundleSummaryResponse,
    status_code=status.HTTP_201_CREATED,
)
@limiter.limit(_rate_export)
def export_job_evidence_bundle(
    job_id: str,
    request: Request,
    req: EvidenceBundleExportRequest = Body(default_factory=EvidenceBundleExportRequest),
    current_user: UserPublic = Depends(require_operator),
    db: Session = Depends(get_db_session),
):
    authorize_job(db, job_id=job_id, actor=current_user, request=request)
    cfg = _cfg(request)
    exporter = BundleExporter(settings=cfg)
    try:
        outcome = exporter.export_job_bundle(
            db,
            job_id=job_id,
            export_profile=req.export_profile,
            allow_incomplete_diagnostic=req.allow_incomplete_diagnostic,
        )
    except (EvidenceCompletenessError, SecretScanBlockedError, BundleExportError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    AuditService.record(
        db,
        actor_user_id=current_user.id,
        action="evidence_bundle.exported",
        resource_type="evidence_bundle",
        resource_id=str(outcome.bundle.id),
        outcome="success",
        request=request,
        details={
            "job_id": job_id,
            "version": outcome.bundle.version,
            "export_profile": outcome.bundle.export_profile,
            "archive_sha256": outcome.archive_sha256,
        },
    )
    db.commit()
    METRICS.record_bundle_export(outcome.bundle.export_profile, outcome.bundle.status)
    return _serialize_bundle(outcome.bundle)


@job_router.get("/jobs/{job_id}/evidence")
def list_job_evidence_bundles(
    job_id: str,
    request: Request,
    limit: Optional[int] = Query(default=None, ge=1),
    offset: int = Query(default=0, ge=0),
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    authorize_job(db, job_id=job_id, actor=current_user, request=request)
    cfg = _cfg(request)
    eff_limit = min(limit if limit is not None else int(cfg.api_default_page_limit), int(cfg.api_max_page_limit))
    rows = EvidenceBundleRepository.list_for_job(db, job_id)
    sliced = rows[offset : offset + eff_limit]
    return {
        "job_id": job_id,
        "total": len(rows),
        "limit": eff_limit,
        "offset": offset,
        "bundles": [_serialize_bundle(b).model_dump() for b in sliced],
    }


@job_router.get("/jobs/{job_id}/evidence/{bundle_id}/download")
def download_job_evidence_bundle(
    job_id: str,
    bundle_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    authorize_job(db, job_id=job_id, actor=current_user, request=request)
    bundle = EvidenceBundleRepository.get(db, bundle_id)
    if bundle is None or str(bundle.job_id) != str(job_id) or not bundle.bundle_artifact_id:
        raise HTTPException(status_code=404, detail="Evidence bundle not found")

    store = ArtifactStore.from_settings(_cfg(request))
    try:
        art, raw = store.retrieve_bytes(
            db,
            str(bundle.bundle_artifact_id),
            actor_user_id=current_user.id,
            is_admin=(current_user.role == "admin"),
        )
    except ArtifactError as exc:
        raise HTTPException(status_code=404, detail="Evidence bundle artifact unavailable.") from exc

    AuditService.record(
        db,
        actor_user_id=current_user.id,
        action="evidence_bundle.downloaded",
        resource_type="evidence_bundle",
        resource_id=str(bundle.id),
        outcome="success",
        request=request,
        details={"job_id": job_id, "sha256": art.sha256},
    )
    filename = f"evidence_bundle_{bundle.export_profile}_v{bundle.version}.zip"
    return Response(
        content=raw,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Bundle-SHA256": art.sha256,
        },
    )

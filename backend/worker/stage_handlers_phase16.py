"""Phase 16 DAG stage handlers (Stage 17 validated_package_assembly & Stage 18 evidence_reports_generation)."""
from __future__ import annotations

import json
from typing import Any, Optional

from core.artifacts import ArtifactStore
from core.repositories import JobRepository
from services.bundle_exporter import BundleExporter, BundleExportError
from services.evidence_reporter import EvidenceCompletenessError, EvidenceReporter
from services.secret_scanner import SecretScanBlockedError
from worker.coordinator import (
    StageExecutionContext,
    StageExecutionOutcome,
    StageHandlerRegistry,
)


def handle_validated_package_assembly(
    ctx: StageExecutionContext,
    *,
    reporter: Optional[EvidenceReporter] = None,
) -> StageExecutionOutcome:
    """Stage 17: Verify complete causal lineage & assemble the 5 final Harbor packages manifest."""
    if ctx.is_cancelled():
        return StageExecutionOutcome(
            classification="CANCELLED",
            error_message="Cancelled before validated package assembly.",
        )

    rep = reporter or EvidenceReporter(settings=ctx.settings)
    store = ArtifactStore.from_settings(ctx.settings)

    try:
        with ctx.session_factory() as db:
            div_stage = JobRepository.get_stage(db, ctx.job_id, "diversity_verification")
            if div_stage is None or div_stage.status != "completed":
                return StageExecutionOutcome(
                    classification="FAILED",
                    retryable=False,
                    error_message="Stage 17 requires completed Stage 16 (diversity_verification).",
                )
            job = JobRepository.get(db, ctx.job_id)
            if job is None:
                return StageExecutionOutcome(
                    classification="FAILED",
                    retryable=False,
                    error_message=f"Job '{ctx.job_id}' not found.",
                )

            res = rep.build_and_persist(
                db,
                job_id=ctx.job_id,
                export_profile=ctx.settings.evidence_export_profile,
                allow_incomplete_diagnostic=False,
                persist_artifacts=False,
            )
            doc = res.document
            manifest = {
                "job_id": doc.job_id,
                "project_id": doc.project_id,
                "base_commit": doc.repository.commit_sha if doc.repository else None,
                "selected_count": doc.selected_task_count,
                "target_count": doc.target_task_count,
                "checked_artifact_count": doc.integrity.checked_artifact_count,
                "packages": [
                    {
                        "harbor_task_id": t.harbor_task_id,
                        "task_slug": t.task_slug,
                        "subsystem": t.subsystem,
                        "package_checksum_sha256": t.package_checksum_sha256,
                        "nop_reward": t.nop_validation.reward if t.nop_validation else None,
                        "oracle_reward": t.oracle_validation.reward if t.oracle_validation else None,
                        "mutation_kill_rate": t.mutation_kill_rate,
                        "overall_quality_score": t.overall_quality_score,
                    }
                    for t in doc.selected_tasks
                ],
            }
            art = store.store_bytes(
                db,
                owner_id=str(job.owner_id),
                artifact_type="evidence_bundle",
                logical_name="VALIDATED_PACKAGES_MANIFEST.json",
                data=(json.dumps(manifest, indent=2) + "\n").encode("utf-8"),
                media_type="application/json; charset=utf-8",
                project_id=str(job.project_id),
                job_id=str(job.id),
            )
            db.commit()
            metrics: dict[str, Any] = {
                "selected_count": doc.selected_task_count,
                "checked_artifact_count": doc.integrity.checked_artifact_count,
                "manifest_artifact_id": str(art.id),
                "selected_slugs": [t.task_slug for t in doc.selected_tasks],
            }
            return StageExecutionOutcome(
                classification="SUCCESS",
                output_artifact_id=str(art.id),
                metrics=metrics,
            )
    except EvidenceCompletenessError as exc:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=str(exc),
        )


def handle_evidence_reports_generation(
    ctx: StageExecutionContext,
    *,
    exporter: Optional[BundleExporter] = None,
) -> StageExecutionOutcome:
    """Stage 18: Generate JOB_EVIDENCE.json, VALIDATION_REPORT.md, secret-scanned ZIP & SHA256SUMS."""
    if ctx.is_cancelled():
        return StageExecutionOutcome(
            classification="CANCELLED",
            error_message="Cancelled before evidence reports generation.",
        )

    exp = exporter or BundleExporter(settings=ctx.settings)

    try:
        with ctx.session_factory() as db:
            asm_stage = JobRepository.get_stage(db, ctx.job_id, "validated_package_assembly")
            if asm_stage is None or asm_stage.status != "completed":
                return StageExecutionOutcome(
                    classification="FAILED",
                    retryable=False,
                    error_message="Stage 18 requires completed Stage 17 (validated_package_assembly).",
                )
            outcome = exp.export_job_bundle(
                db,
                job_id=ctx.job_id,
                export_profile=ctx.settings.evidence_export_profile,
                allow_incomplete_diagnostic=False,
            )
            db.commit()
            return StageExecutionOutcome(
                classification="SUCCESS",
                output_artifact_id=outcome.bundle.bundle_artifact_id,
                metrics={
                    "bundle_id": str(outcome.bundle.id),
                    "bundle_version": int(outcome.bundle.version),
                    "export_profile": outcome.bundle.export_profile,
                    "status": outcome.bundle.status,
                    "archive_sha256": outcome.archive_sha256,
                    "archive_size_bytes": outcome.archive_size_bytes,
                    "file_count": outcome.file_count,
                    "round_trip_verified": outcome.round_trip_verified,
                    "secret_scan_passed": outcome.secret_scan.passed,
                    "bundle_artifact_id": outcome.bundle.bundle_artifact_id,
                    "job_evidence_artifact_id": outcome.bundle.job_evidence_artifact_id,
                    "validation_report_artifact_id": outcome.bundle.validation_report_artifact_id,
                    "manifest_artifact_id": outcome.bundle.manifest_artifact_id,
                },
            )
    except (EvidenceCompletenessError, SecretScanBlockedError, BundleExportError) as exc:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=str(exc),
        )


def register_phase16_handlers(
    registry: StageHandlerRegistry,
    *,
    reporter: Optional[EvidenceReporter] = None,
    exporter: Optional[BundleExporter] = None,
) -> None:
    registry.register(
        "validated_package_assembly",
        lambda ctx: handle_validated_package_assembly(ctx, reporter=reporter),
    )
    registry.register(
        "evidence_reports_generation",
        lambda ctx: handle_evidence_reports_generation(ctx, exporter=exporter),
    )

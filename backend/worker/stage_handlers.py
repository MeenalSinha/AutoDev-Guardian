"""
Phase 5 + Phase 6 Stage Handlers for Stages 1-4 of the 18-Stage Pipeline:
1. repo_acquisition
2. identity_verification
3. stable_commit_selection
4. baseline_test_verification

All untrusted build and test commands execute exclusively inside the hardened
Docker `ExecutionRunner` (Phase 6), never on the host.
"""
from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
from typing import Any, Optional

from core.repo_allowlist import validate_repository_identity
from core.repositories import JobRepository, ProjectRepository, RepositoryRegistry
from services.baseline_service import BaselineRunner
from services.execution_runner import ExecutionRunner
from services.repo_service import (
    CleanRepoVerifier,
    CommitSelector,
    RepoAcquirer,
    RepoServiceError,
    RepositoryIdentityVerifier,
    archive_commit_to_artifact,
    persist_verified_snapshot,
)
from worker.coordinator import (
    StageExecutionContext,
    StageExecutionOutcome,
    StageHandlerRegistry,
)


def _load_stage_metrics(ctx: StageExecutionContext, stage_name: str) -> dict[str, Any]:
    with ctx.session_factory() as db:
        st = JobRepository.get_stage(db, ctx.job_id, stage_name)
        if st is None:
            raise RuntimeError(f"Required upstream stage '{stage_name}' not found on job '{ctx.job_id}'.")
        return dict(st.metrics_json or {})


def handle_repo_acquisition(ctx: StageExecutionContext) -> StageExecutionOutcome:
    """Stage 1: Acquire an allowlisted repository cleanly into isolated storage."""
    if ctx.is_cancelled():
        return StageExecutionOutcome(classification="CANCELLED", error_message="Cancelled before repo acquisition.")

    with ctx.session_factory() as db:
        project = ProjectRepository.get(db, ctx.project_id)
        if project is None:
            return StageExecutionOutcome(
                classification="FAILED",
                error_message=f"Project '{ctx.project_id}' not found.",
            )
        repo_slug = project.repository.slug
        requested_ref = (
            ctx.config_snapshot.get("git_ref")
            or (project.config_overrides_json or {}).get("git_ref")
        )

    allowed_cfg = validate_repository_identity(repo_slug)
    local_fixture = ctx.config_snapshot.get("local_fixture_path")
    allow_fixture = bool(ctx.config_snapshot.get("allow_local_fixture", False))

    try:
        acquired = RepoAcquirer(settings=ctx.settings).acquire(
            allowed_cfg.slug,
            workspace_scope=f"job_{ctx.job_id}",
            local_mirror_override=Path(local_fixture) if local_fixture else None,
            allow_local_fixture=allow_fixture,
        )
    except RepoServiceError as exc:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=True,
            error_message=str(exc),
        )

    manifest = {
        "slug": acquired.slug,
        "canonical_url": acquired.canonical_url,
        "origin_url": acquired.origin_url,
        "local_path": str(acquired.local_path),
        "repo_size_bytes": acquired.repo_size_bytes,
        "used_local_fixture": acquired.used_local_fixture,
        "requested_ref": requested_ref,
    }
    ctx.log(
        f"Acquired repository '{acquired.slug}' ({acquired.repo_size_bytes} bytes).",
        details={"origin_url": acquired.origin_url, "used_local_fixture": acquired.used_local_fixture},
    )
    return StageExecutionOutcome(
        classification="SUCCESS",
        output_bytes=json.dumps(manifest, indent=2).encode("utf-8"),
        output_logical_name=f"stage1_repo_acquisition_{ctx.job_id[:8]}.json",
        output_media_type="application/json; charset=utf-8",
        metrics=manifest,
    )


def handle_identity_verification(ctx: StageExecutionContext) -> StageExecutionOutcome:
    """Stage 2: Verify repository cleanliness, origin remote, fsck integrity, and package identity."""
    if ctx.is_cancelled():
        return StageExecutionOutcome(classification="CANCELLED", error_message="Cancelled before identity verification.")

    acq = _load_stage_metrics(ctx, "repo_acquisition")
    repo_path = Path(acq["local_path"])
    allowed_cfg = validate_repository_identity(acq["slug"])
    expected_origin = acq["origin_url"] if acq.get("used_local_fixture") else allowed_cfg.canonical_url

    try:
        clean_res = CleanRepoVerifier(settings=ctx.settings).verify(
            repo_path,
            allowed_cfg,
            expected_origin_url=expected_origin,
        )
        id_res = RepositoryIdentityVerifier().verify(repo_path, allowed_cfg)
    except RepoServiceError as exc:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=str(exc),
        )

    report = {
        "clean_verification": asdict(clean_res),
        "identity_verification": asdict(id_res),
    }
    ctx.log(
        f"Verified repository identity '{id_res.package_identity}' ({id_res.license_spdx}, "
        f"head={clean_res.head_commit_sha[:12]})."
    )
    return StageExecutionOutcome(
        classification="SUCCESS",
        output_bytes=json.dumps(report, indent=2).encode("utf-8"),
        output_logical_name=f"stage2_identity_{ctx.job_id[:8]}.json",
        output_media_type="application/json; charset=utf-8",
        metrics=report,
    )


def handle_stable_commit_selection(ctx: StageExecutionContext) -> StageExecutionOutcome:
    """Stage 3: Dynamically resolve stable release commit SHA, re-verify cleanly, archive, and record snapshot."""
    if ctx.is_cancelled():
        return StageExecutionOutcome(classification="CANCELLED", error_message="Cancelled before commit selection.")

    acq = _load_stage_metrics(ctx, "repo_acquisition")
    repo_path = Path(acq["local_path"])
    allowed_cfg = validate_repository_identity(acq["slug"])
    expected_origin = acq["origin_url"] if acq.get("used_local_fixture") else allowed_cfg.canonical_url
    requested_ref = acq.get("requested_ref")

    try:
        selected = CommitSelector(settings=ctx.settings).select_and_checkout(
            repo_path,
            requested_ref=requested_ref,
        )
        clean_res = CleanRepoVerifier(settings=ctx.settings).verify(
            repo_path,
            allowed_cfg,
            expected_origin_url=expected_origin,
        )
        id_res = RepositoryIdentityVerifier().verify(repo_path, allowed_cfg)
    except RepoServiceError as exc:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=str(exc),
        )

    with ctx.session_factory() as db:
        repo_row = RepositoryRegistry.get_by_slug(db, allowed_cfg.slug)
        if repo_row is None:
            return StageExecutionOutcome(
                classification="FAILED",
                error_message=f"Allowlisted repository '{allowed_cfg.slug}' missing from database.",
            )
        from core.artifacts import ArtifactStore

        store = ArtifactStore.from_settings(ctx.settings)
        arch_art = archive_commit_to_artifact(
            db,
            store=store,
            repo_path=repo_path,
            commit_sha=selected.commit_sha,
            owner_id=ctx.owner_id,
            project_id=ctx.project_id,
            job_id=ctx.job_id,
            repo_slug=allowed_cfg.slug,
            settings=ctx.settings,
        )
        snap = persist_verified_snapshot(
            db,
            repository_id=repo_row.id,
            selected=selected,
            clean_result=clean_res,
            identity_result=id_res,
            mirror_artifact_id=arch_art.id,
        )
        job = JobRepository.get(db, ctx.job_id)
        if job is not None:
            job.snapshot_id = snap.id
            db.flush()

        snapshot_metrics = {
            "snapshot_id": snap.id,
            "mirror_artifact_id": arch_art.id,
            "git_ref": selected.git_ref,
            "commit_sha": selected.commit_sha,
            "tag_object_sha": selected.tag_object_sha,
            "commit_timestamp": selected.commit_timestamp.isoformat(),
            "package_version": id_res.package_version,
            "license_spdx": id_res.license_spdx,
        }

    ctx.log(
        f"Selected stable commit {selected.git_ref} ({selected.commit_sha}) -> snapshot {snapshot_metrics['snapshot_id']}.",
        details=snapshot_metrics,
    )
    return StageExecutionOutcome(
        classification="SUCCESS",
        output_artifact_id=snapshot_metrics["mirror_artifact_id"],
        metrics=snapshot_metrics,
    )


def handle_baseline_test_verification(ctx: StageExecutionContext) -> StageExecutionOutcome:
    """Stage 4: Execute repository install & tests exclusively inside hardened Docker ExecutionRunner."""
    if ctx.is_cancelled():
        return StageExecutionOutcome(classification="CANCELLED", error_message="Cancelled before baseline verification.")

    acq = _load_stage_metrics(ctx, "repo_acquisition")
    sel = _load_stage_metrics(ctx, "stable_commit_selection")
    repo_path = Path(acq["local_path"])
    allowed_cfg = validate_repository_identity(acq["slug"])

    exec_runner = ExecutionRunner(settings=ctx.settings)
    baseline_runner = BaselineRunner(settings=ctx.settings, execution_runner=exec_runner)

    with ctx.session_factory() as db:
        outcome = baseline_runner.verify_baseline(
            db,
            snapshot_id=sel["snapshot_id"],
            repo_path=repo_path,
            allowed_cfg=allowed_cfg,
            git_ref=sel["git_ref"],
            commit_sha=sel["commit_sha"],
            owner_id=ctx.owner_id,
            project_id=ctx.project_id,
            job_id=ctx.job_id,
            tag_object_sha=sel.get("tag_object_sha"),
            package_version=sel.get("package_version"),
            heartbeat_callback=ctx.heartbeat,
        )
        metrics = {
            "status": outcome.status,
            "snapshot_id": sel["snapshot_id"],
            "execution_run_id": outcome.execution_run_id,
            "baseline_verification_id": str(outcome.verification_record.id)
            if outcome.verification_record
            else None,
            "total_collected": outcome.counts.total_collected,
            "passed": outcome.counts.passed,
            "failed": outcome.counts.failed,
            "skipped": outcome.counts.skipped,
            "xfailed": outcome.counts.xfailed,
            "deselected": outcome.counts.deselected,
            "duration_sec": outcome.counts.duration_sec,
            "nodeids_artifact_id": outcome.nodeids_artifact_id,
            "report_artifact_id": outcome.report_artifact_id,
        }

    if outcome.status == "passed":
        ctx.log(
            f"Baseline verification passed in isolated container: "
            f"{outcome.counts.passed} passed, {outcome.counts.skipped} skipped, "
            f"{outcome.counts.xfailed} xfailed.",
            details=metrics,
        )
        return StageExecutionOutcome(
            classification="SUCCESS",
            output_artifact_id=outcome.report_artifact_id,
            metrics=metrics,
        )

    return StageExecutionOutcome(
        classification=outcome.failure_classification or "FAILED",
        retryable=False,
        error_message=outcome.failure_details or f"Baseline status={outcome.status}",
        metrics=metrics,
    )


def register_phase5_6_handlers(registry: StageHandlerRegistry) -> None:
    """Bind deterministic Phase 5 & 6 handlers for Stages 1-4 into `registry`."""
    registry.register("repo_acquisition", handle_repo_acquisition)
    registry.register("identity_verification", handle_identity_verification)
    registry.register("stable_commit_selection", handle_stable_commit_selection)
    registry.register("baseline_test_verification", handle_baseline_test_verification)

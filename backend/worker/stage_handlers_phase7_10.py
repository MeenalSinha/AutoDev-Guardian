"""Phase 7-10 DAG stage handlers (Stages 5, 6, 7, and 8)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from core.artifacts import ArtifactStore
from core.repositories import JobRepository, TaskRepository
from services.discovery_service import DiscoveryService
from services.llm import LLMGateway, LLMGatewayError
from services.novelty_verifier import VERIFIED_NOVEL, NoveltyVerifier
from services.repo_intelligence.indexer import (
    RepoIntelligenceError,
    RepositoryIntelligenceService,
)
from services.repo_intelligence.query import RepoIntelligenceQuery
from services.spec_generator import SpecGenerationError, SpecGenerator
from worker.coordinator import (
    StageExecutionContext,
    StageExecutionOutcome,
    StageHandlerRegistry,
)


def _load_stage_metrics(ctx: StageExecutionContext, stage_name: str) -> dict[str, Any]:
    with ctx.session_factory() as db:
        st = JobRepository.get_stage(db, ctx.job_id, stage_name)
        if st is None:
            raise RuntimeError(
                f"Required upstream stage '{stage_name}' not found on job '{ctx.job_id}'."
            )
        return dict(st.metrics_json or {})


def handle_repository_intelligence(ctx: StageExecutionContext) -> StageExecutionOutcome:
    """Stage 5: Build or reuse static AST, symbol graph, docs, test-map & search index."""
    if ctx.is_cancelled():
        return StageExecutionOutcome(
            classification="CANCELLED",
            error_message="Cancelled before repository intelligence analysis.",
        )

    acq = _load_stage_metrics(ctx, "repo_acquisition")
    ident = _load_stage_metrics(ctx, "identity_verification")
    sel = _load_stage_metrics(ctx, "stable_commit_selection")
    repo_path = Path(acq["local_path"])
    repo_slug = str(acq.get("repo_slug") or ident.get("repo_slug") or "pallets/click")
    commit_sha = str(sel["commit_sha"])
    snapshot_id = str(sel["snapshot_id"])

    ctx.heartbeat()
    svc = RepositoryIntelligenceService(settings=ctx.settings)
    try:
        with ctx.session_factory() as db:
            snap = svc.build_snapshot_index(
                repo_path=repo_path,
                repo_slug=repo_slug,
                commit_sha=commit_sha,
                db=db,
                snapshot_id=snapshot_id,
                project_id=ctx.project_id,
                job_id=ctx.job_id,
                owner_id=ctx.owner_id,
            )
            db.commit()
    except RepoIntelligenceError as exc:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=str(exc),
        )
    except Exception as exc:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=True,
            error_message=f"Repository intelligence indexing failed: {exc}",
        )

    from core.repositories import RepositoryIndexRepository

    output_artifact_id = None
    with ctx.session_factory() as db:
        idx_row = RepositoryIndexRepository.get_by_snapshot_and_versions(
            db,
            snapshot_id,
            parser_version=snap.parser_version,
            chunking_version=snap.chunking_version,
        )
        if idx_row is not None and idx_row.index_artifact_id:
            output_artifact_id = str(idx_row.index_artifact_id)

    metrics = {
        "index_id": snap.index_id,
        "snapshot_id": snapshot_id,
        "commit_sha": commit_sha,
        "status": snap.status,
        "embedding_provider": snap.embedding_provider,
        "embedding_model": snap.embedding_model,
        "embedding_complete": snap.embedding_complete,
        "file_count": snap.file_count,
        "symbol_count": len(snap.symbols),
        "edge_count": len(snap.edges),
        "doc_count": len(snap.docs),
        "chunk_count": len(snap.chunks),
        "test_mapping_count": len(snap.test_mappings),
        "subsystem_count": len([s for s in snap.subsystems if s.name != "tests"]),
        "supported_languages": snap.supported_languages,
        "unsupported_file_count": len(snap.unsupported_files),
        "diagnostic_count": len(snap.diagnostics),
        "index_artifact_id": output_artifact_id,
    }
    ctx.log(
        f"Repository intelligence built ({snap.status}): {metrics['file_count']} files, "
        f"{metrics['symbol_count']} symbols, {metrics['doc_count']} docs, "
        f"{metrics['test_mapping_count']} test links.",
        details=metrics,
    )
    return StageExecutionOutcome(
        classification="SUCCESS",
        output_artifact_id=output_artifact_id,
        metrics=metrics,
    )


def handle_feature_opportunity_discovery(
    ctx: StageExecutionContext,
    *,
    gateway: Optional[LLMGateway] = None,
) -> StageExecutionOutcome:
    """Stage 6: Discover oversampled, subsystem-diverse, index-grounded feature candidates."""
    if ctx.is_cancelled():
        return StageExecutionOutcome(
            classification="CANCELLED",
            error_message="Cancelled before feature opportunity discovery.",
        )

    sel = _load_stage_metrics(ctx, "stable_commit_selection")
    intel_m = _load_stage_metrics(ctx, "repository_intelligence")
    snapshot_id = str(sel["snapshot_id"])
    release_ref = str(sel.get("git_ref") or "")

    ctx.heartbeat()
    svc_idx = RepositoryIntelligenceService(settings=ctx.settings)
    try:
        active_gw = gateway or LLMGateway(settings=ctx.settings)
        discovery = DiscoveryService(gateway=active_gw, settings=ctx.settings)
        with ctx.session_factory() as db:
            snap = svc_idx.load_cached_index(
                db=db,
                snapshot_id=snapshot_id,
                owner_id=ctx.owner_id,
            )
            if snap is None:
                return StageExecutionOutcome(
                    classification="FAILED",
                    retryable=False,
                    error_message="Cached repository intelligence snapshot not found for Stage 6.",
                )
            repo_query = RepoIntelligenceQuery(snap, settings=ctx.settings)
            candidates = discovery.discover_candidates(
                db=db,
                job_id=ctx.job_id,
                project_id=ctx.project_id,
                owner_id=ctx.owner_id,
                snapshot_id=snapshot_id,
                release_ref=release_ref,
                repo_query=repo_query,
            )
            report_payload = json.dumps(
                {
                    "job_id": ctx.job_id,
                    "snapshot_id": snapshot_id,
                    "index_id": intel_m.get("index_id"),
                    "candidate_count": len(candidates),
                    "candidates": [
                        {
                            "id": str(c.id),
                            "title": c.title,
                            "target_subsystem": c.target_subsystem,
                            "task_type": c.task_type,
                            "novelty_status": c.novelty_status,
                            "rank_score": c.rank_score,
                            "score_breakdown": c.score_breakdown_json,
                        }
                        for c in candidates
                    ],
                },
                indent=2,
            ).encode("utf-8")
            art = ArtifactStore.from_settings(ctx.settings).store_bytes(
                db,
                owner_id=ctx.owner_id,
                artifact_type="analysis_report",
                logical_name="stage6_feature_discovery.json",
                data=report_payload,
                media_type="application/json",
                project_id=ctx.project_id,
                job_id=ctx.job_id,
            )
            db.commit()
    except LLMGatewayError as exc:
        return StageExecutionOutcome(
            classification="FAILED" if not exc.retryable else "RETRYING",
            retryable=exc.retryable,
            error_message=str(exc),
        )
    except Exception as exc:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=f"Feature discovery failed: {exc}",
        )

    pre_rejected = sum(1 for c in candidates if c.novelty_status != "pending")
    metrics = {
        "candidate_count": len(candidates),
        "pending_for_novelty_count": len(candidates) - pre_rejected,
        "pre_filtered_non_feature_count": pre_rejected,
        "subsystems": sorted({c.target_subsystem for c in candidates}),
        "report_artifact_id": str(art.id),
    }
    ctx.log(
        f"Discovered {metrics['candidate_count']} feature candidates "
        f"({metrics['pending_for_novelty_count']} passed non-feature pre-filter).",
        details=metrics,
    )
    return StageExecutionOutcome(
        classification="SUCCESS",
        output_artifact_id=str(art.id),
        metrics=metrics,
    )


def handle_novelty_verification(
    ctx: StageExecutionContext,
    *,
    gateway: Optional[LLMGateway] = None,
) -> StageExecutionOutcome:
    """Stage 7: Deterministically verify candidate novelty and select >=5 diverse tasks."""
    if ctx.is_cancelled():
        return StageExecutionOutcome(
            classification="CANCELLED",
            error_message="Cancelled before novelty verification.",
        )

    acq = _load_stage_metrics(ctx, "repo_acquisition")
    sel = _load_stage_metrics(ctx, "stable_commit_selection")
    repo_path = Path(acq["local_path"]) if acq.get("local_path") else None
    snapshot_id = str(sel["snapshot_id"])

    ctx.heartbeat()
    svc_idx = RepositoryIntelligenceService(settings=ctx.settings)
    try:
        active_gw = gateway
        if active_gw is None and ctx.settings.ai_provider not in ("none", "demo"):
            active_gw = LLMGateway(settings=ctx.settings)
        verifier = NoveltyVerifier(settings=ctx.settings, gateway=active_gw)

        with ctx.session_factory() as db:
            snap = svc_idx.load_cached_index(
                db=db,
                snapshot_id=snapshot_id,
                owner_id=ctx.owner_id,
            )
            if snap is None:
                return StageExecutionOutcome(
                    classification="FAILED",
                    retryable=False,
                    error_message="Cached repository intelligence snapshot not found for Stage 7.",
                )
            candidates = TaskRepository.list_candidates_for_job(db, ctx.job_id)
            if not candidates:
                return StageExecutionOutcome(
                    classification="FAILED",
                    retryable=False,
                    error_message="No feature candidates exist from Stage 6.",
                )
            repo_query = RepoIntelligenceQuery(snap, settings=ctx.settings)
            updated = verifier.verify_candidates(
                db=db,
                candidates=candidates,
                repo_query=repo_query,
                repo_path=repo_path,
                job_id=ctx.job_id,
                project_id=ctx.project_id,
                owner_id=ctx.owner_id,
            )
            status_counts: dict[str, int] = {}
            for c in updated:
                status_counts[c.novelty_status] = status_counts.get(c.novelty_status, 0) + 1
            verified_count = status_counts.get(VERIFIED_NOVEL, 0)
            selected_count = sum(1 for c in updated if c.selected_for_generation)

            report_payload = json.dumps(
                {
                    "job_id": ctx.job_id,
                    "snapshot_id": snapshot_id,
                    "status_counts": status_counts,
                    "verified_novel_count": verified_count,
                    "selected_count": selected_count,
                    "candidates": [
                        {
                            "id": str(c.id),
                            "title": c.title,
                            "target_subsystem": c.target_subsystem,
                            "novelty_status": c.novelty_status,
                            "selected_for_generation": c.selected_for_generation,
                            "rank_score": c.rank_score,
                            "verification_checks": c.verification_checks_json,
                            "evidence": c.novelty_evidence_json,
                        }
                        for c in updated
                    ],
                },
                indent=2,
            ).encode("utf-8")
            art = ArtifactStore.from_settings(ctx.settings).store_bytes(
                db,
                owner_id=ctx.owner_id,
                artifact_type="analysis_report",
                logical_name="stage7_novelty_verification.json",
                data=report_payload,
                media_type="application/json",
                project_id=ctx.project_id,
                job_id=ctx.job_id,
            )
            db.commit()
    except LLMGatewayError as exc:
        return StageExecutionOutcome(
            classification="FAILED" if not exc.retryable else "RETRYING",
            retryable=exc.retryable,
            error_message=str(exc),
        )
    except Exception as exc:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=f"Novelty verification failed: {exc}",
        )

    target_k = int(ctx.settings.discovery_target_task_count)
    metrics = {
        "total_candidates": len(updated),
        "verified_novel_count": verified_count,
        "selected_count": selected_count,
        "target_task_count": target_k,
        "status_counts": status_counts,
        "report_artifact_id": str(art.id),
    }
    if selected_count < target_k:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            output_artifact_id=str(art.id),
            error_message=(
                f"Insufficient VERIFIED_NOVEL candidates: {selected_count} selected "
                f"< required {target_k}."
            ),
            metrics=metrics,
        )

    ctx.log(
        f"Novelty verification complete: {verified_count} VERIFIED_NOVEL, {selected_count} selected.",
        details=metrics,
    )
    return StageExecutionOutcome(
        classification="SUCCESS",
        output_artifact_id=str(art.id),
        metrics=metrics,
    )


def handle_feature_spec_generation(
    ctx: StageExecutionContext,
    *,
    gateway: Optional[LLMGateway] = None,
) -> StageExecutionOutcome:
    """Stage 8: Generate, lint, repair, and lock Harbor-ready `instruction.md` specs."""
    if ctx.is_cancelled():
        return StageExecutionOutcome(
            classification="CANCELLED",
            error_message="Cancelled before specification generation.",
        )

    sel = _load_stage_metrics(ctx, "stable_commit_selection")
    snapshot_id = str(sel["snapshot_id"])
    target_k = int(ctx.settings.discovery_target_task_count)

    ctx.heartbeat()
    svc_idx = RepositoryIntelligenceService(settings=ctx.settings)
    try:
        active_gw = gateway or LLMGateway(settings=ctx.settings)
        generator = SpecGenerator(gateway=active_gw, settings=ctx.settings)
        with ctx.session_factory() as db:
            snap = svc_idx.load_cached_index(
                db=db,
                snapshot_id=snapshot_id,
                owner_id=ctx.owner_id,
            )
            if snap is None:
                return StageExecutionOutcome(
                    classification="FAILED",
                    retryable=False,
                    error_message="Cached repository intelligence snapshot not found for Stage 8.",
                )
            repo_query = RepoIntelligenceQuery(snap, settings=ctx.settings)
            all_cands = TaskRepository.list_candidates_for_job(db, ctx.job_id)
            chosen = [
                c
                for c in all_cands
                if c.novelty_status == VERIFIED_NOVEL and c.selected_for_generation
            ]
            if not chosen:
                chosen = [c for c in all_cands if c.novelty_status == VERIFIED_NOVEL][:target_k]
            chosen_ids = [str(c.id) for c in chosen[:target_k]]

        if len(chosen_ids) < target_k:
            return StageExecutionOutcome(
                classification="FAILED",
                retryable=False,
                error_message=(
                    f"Need at least {target_k} VERIFIED_NOVEL candidates for Stage 8, "
                    f"found {len(chosen_ids)}."
                ),
            )

        spec_summaries: list[dict[str, Any]] = []
        for cand_id in chosen_ids:
            if ctx.is_cancelled():
                return StageExecutionOutcome(
                    classification="CANCELLED",
                    error_message="Cancelled during specification generation.",
                )
            ctx.heartbeat()
            with ctx.session_factory() as db:
                all_cands = TaskRepository.list_candidates_for_job(db, ctx.job_id)
                cand = next((c for c in all_cands if str(c.id) == cand_id), None)
                if cand is None:
                    raise SpecGenerationError(f"FeatureCandidate '{cand_id}' not found during Stage 8.")
                spec_row = generator.generate_for_candidate(
                    db=db,
                    candidate=cand,
                    repo_query=repo_query,
                    job_id=ctx.job_id,
                    project_id=ctx.project_id,
                    owner_id=ctx.owner_id,
                )
                spec_summaries.append(
                    {
                        "id": str(spec_row.id),
                        "candidate_id": str(spec_row.candidate_id),
                        "version": spec_row.version,
                        "lint_status": spec_row.lint_status,
                        "leakage_check_passed": bool(spec_row.leakage_check_passed),
                        "clarity_score": spec_row.clarity_score,
                        "instruction_md_artifact_id": str(spec_row.instruction_md_artifact_id)
                        if spec_row.instruction_md_artifact_id
                        else None,
                        "immutable_locked": bool(spec_row.immutable_locked),
                        "content_sha256": spec_row.content_sha256,
                    }
                )
                db.commit()

        passed_specs = [s for s in spec_summaries if s["lint_status"] == "passed"]
        summary_payload = json.dumps(
            {
                "job_id": ctx.job_id,
                "snapshot_id": snapshot_id,
                "total_specs": len(spec_summaries),
                "passed_specs": len(passed_specs),
                "specifications": spec_summaries,
            },
            indent=2,
        ).encode("utf-8")
        with ctx.session_factory() as db:
            art = ArtifactStore.from_settings(ctx.settings).store_bytes(
                db,
                owner_id=ctx.owner_id,
                artifact_type="feature_spec",
                logical_name="stage8_specifications_summary.json",
                data=summary_payload,
                media_type="application/json",
                project_id=ctx.project_id,
                job_id=ctx.job_id,
            )
            db.commit()
    except (LLMGatewayError, SpecGenerationError) as exc:
        retryable = isinstance(exc, LLMGatewayError) and exc.retryable
        return StageExecutionOutcome(
            classification="RETRYING" if retryable else "FAILED",
            retryable=retryable,
            error_message=str(exc),
        )
    except Exception as exc:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=f"Feature specification generation failed: {exc}",
        )

    metrics = {
        "total_specifications": len(spec_summaries),
        "accepted_specifications": len(passed_specs),
        "avg_clarity_score": round(
            sum(float(s["clarity_score"] or 0.0) for s in spec_summaries)
            / max(1, len(spec_summaries)),
            4,
        ),
        "summary_artifact_id": str(art.id),
    }
    if len(passed_specs) < target_k:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            output_artifact_id=str(art.id),
            error_message=(
                f"Only {len(passed_specs)}/{target_k} specifications passed anti-leakage & clarity lint."
            ),
            metrics=metrics,
        )

    ctx.log(
        f"Generated and lint-verified {len(passed_specs)} immutable feature specifications.",
        details=metrics,
    )
    return StageExecutionOutcome(
        classification="SUCCESS",
        output_artifact_id=str(art.id),
        metrics=metrics,
    )


def register_phase7_10_handlers(registry: StageHandlerRegistry) -> None:
    """Bind Phase 7-10 handlers incrementally into `registry`."""
    registry.register("repository_intelligence", handle_repository_intelligence)
    registry.register("feature_opportunity_discovery", handle_feature_opportunity_discovery)
    registry.register("novelty_verification", handle_novelty_verification)
    registry.register("feature_spec_generation", handle_feature_spec_generation)

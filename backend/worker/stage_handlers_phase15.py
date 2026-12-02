"""Phase 15 DAG stage handlers (Stage 15 task_quality_assessment & Stage 16 diversity_verification)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from sqlalchemy.orm import Session

from core.artifacts import ArtifactStore
from core.models import (
    FeatureCandidate,
    FeatureSpecification,
    HarborTask,
    QualityReport,
    ReferencePatch,
    TestSuite,
)
from core.repositories import JobRepository, ProjectRepository, TaskRepository
from services.execution_runner import ExecutionRunner
from services.llm import LLMGateway
from services.quality.diversity_features import build_task_diversity_profile
from services.quality.diversity_verifier import DiversityVerifier
from services.quality.mutation_tester import MutationTester
from services.quality.quality_assessor import QualityAssessor
from worker.coordinator import (
    StageExecutionContext,
    StageExecutionOutcome,
    StageHandlerRegistry,
)


def _load_stage_metrics(ctx: StageExecutionContext, stage_name: str) -> dict[str, Any]:
    with ctx.session_factory() as db:
        st = JobRepository.get_stage(db, ctx.job_id, stage_name)
        if st is None:
            raise RuntimeError(f"Required upstream stage '{stage_name}' missing on job '{ctx.job_id}'.")
        return dict(st.metrics_json or {})


def _select_latest_packaged_tasks(db: Session, job_id: str) -> list[HarborTask]:
    rows = TaskRepository.list_harbor_tasks_for_job(db, job_id)
    latest: dict[str, HarborTask] = {}
    for row in rows:
        if row.task_slug in latest:
            continue
        if bool(row.lint_passed) and row.status == "packaged":
            latest[row.task_slug] = row
    return sorted(latest.values(), key=lambda t: t.task_slug)


def handle_task_quality_assessment(
    ctx: StageExecutionContext,
    *,
    mutation_tester: Optional[MutationTester] = None,
    quality_assessor: Optional[QualityAssessor] = None,
) -> StageExecutionOutcome:
    """Stage 15: Run AST mutation testing in Docker + compute rubric QualityReports."""
    if ctx.is_cancelled():
        return StageExecutionOutcome(
            classification="CANCELLED",
            error_message="Cancelled before task quality assessment.",
        )

    with ctx.session_factory() as db:
        nop_st = JobRepository.get_stage(db, ctx.job_id, "nop_validation")
        ora_st = JobRepository.get_stage(db, ctx.job_id, "oracle_validation")
        if nop_st is None or nop_st.status != "completed" or ora_st is None or ora_st.status != "completed":
            return StageExecutionOutcome(
                classification="FAILED",
                retryable=False,
                error_message="Stage 15 requires completed Stage 13 (nop_validation) and Stage 14 (oracle_validation).",
            )
        proj = ProjectRepository.get(db, ctx.project_id)
        target_k = int(getattr(proj, "target_task_count", 5) or 5)
        tasks = _select_latest_packaged_tasks(db, ctx.job_id)

    acq = _load_stage_metrics(ctx, "repo_acquisition")
    sel = _load_stage_metrics(ctx, "stable_commit_selection")
    repo_path = Path(str(acq["local_path"]))
    base_commit = str(sel["commit_sha"])
    snapshot_id = str(sel["snapshot_id"])

    if len(tasks) < target_k:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=f"Expected >= {target_k} packaged Harbor tasks for quality assessment, found {len(tasks)}.",
        )

    tester = mutation_tester or MutationTester(
        settings=ctx.settings,
        execution_runner=ExecutionRunner(settings=ctx.settings),
    )
    assessor = quality_assessor or QualityAssessor(settings=ctx.settings)

    pool_limit = int(ctx.settings.diversity_candidate_pool_limit)
    evaluated_tasks = tasks[:pool_limit]
    summaries: list[dict[str, Any]] = []
    accepted_count = 0

    for task in evaluated_tasks:
        if ctx.is_cancelled():
            return StageExecutionOutcome(
                classification="CANCELLED",
                error_message="Cancelled during task quality assessment.",
            )
        ctx.heartbeat()

        with ctx.session_factory() as db:
            runs = TaskRepository.list_validation_runs_for_task(db, str(task.id))
            nop_run = next((r for r in reversed(runs) if r.mode == "nop"), None)
            oracle_run = next((r for r in reversed(runs) if r.mode == "oracle"), None)

        mut_report = tester.evaluate_task(
            db_session_factory=ctx.session_factory,
            harbor_task=task,
            repo_path=repo_path,
            snapshot_id=snapshot_id,
            job_id=ctx.job_id,
            project_id=ctx.project_id,
            owner_id=ctx.owner_id,
            cancel_check=ctx.is_cancelled,
            heartbeat_callback=ctx.heartbeat,
        )

        with ctx.session_factory() as db:
            runs = TaskRepository.list_validation_runs_for_task(db, str(task.id))
            nop_run = next((r for r in reversed(runs) if r.mode == "nop"), None)
            oracle_run = next((r for r in reversed(runs) if r.mode == "oracle"), None)
            qres = assessor.assess_task(
                db=db,
                harbor_task=task,
                mutation_report=mut_report,
                nop_run=nop_run,
                oracle_run=oracle_run,
                verified_base_commit=base_commit,
            )
            sel_status = "pending" if qres.verdict == "accepted" else "rejected_quality"
            if qres.verdict == "accepted":
                accepted_count += 1
            TaskRepository.record_quality_report(
                db,
                harbor_task_id=str(task.id),
                job_id=ctx.job_id,
                rubric_version=qres.rubric_version,
                mutation_threshold_version=mut_report.threshold_version,
                mutation_threshold=mut_report.threshold,
                mutation_total=mut_report.total_attempts,
                mutation_valid=mut_report.valid_mutants,
                mutation_killed=mut_report.killed_mutants,
                mutation_survived=mut_report.survived_mutants,
                mutation_invalid=mut_report.invalid_mutants,
                mutation_equivalent=mut_report.equivalent_mutants,
                mutation_timed_out=mut_report.timed_out_mutants,
                mutation_infra_error=mut_report.infra_error_mutants,
                mutation_unresolved=mut_report.unresolved_mutants,
                mutation_kill_rate=mut_report.mutation_kill_rate,
                overall_score=qres.overall_score,
                rubric_scores_json=qres.to_dict(),
                selection_status=sel_status,
                mutation_report_artifact_id=mut_report.report_json_artifact_id,
                evidence_refs_json=qres.evidence_refs,
                verdict=qres.verdict,
                rationale=qres.rationale,
            )
            db.commit()
            summaries.append(
                {
                    "harbor_task_id": str(task.id),
                    "task_slug": task.task_slug,
                    "mutation_kill_rate": mut_report.mutation_kill_rate,
                    "overall_score": qres.overall_score,
                    "verdict": qres.verdict,
                    "critical_failures": qres.critical_failures,
                    "mutation_report_artifact_id": mut_report.report_json_artifact_id,
                }
            )

    report_bytes = json.dumps(
        {
            "job_id": ctx.job_id,
            "stage": "task_quality_assessment",
            "evaluated_count": len(summaries),
            "accepted_count": accepted_count,
            "target_task_count": target_k,
            "tasks": summaries,
        },
        indent=2,
    ).encode("utf-8")
    with ctx.session_factory() as db:
        art = ArtifactStore.from_settings(ctx.settings).store_bytes(
            db,
            owner_id=ctx.owner_id,
            artifact_type="quality_report",
            logical_name="stage15_quality_assessment_summary.json",
            data=report_bytes,
            media_type="application/json; charset=utf-8",
            project_id=ctx.project_id,
            job_id=ctx.job_id,
        )
        db.commit()
        art_id = str(art.id)

    metrics = {
        "evaluated_count": len(summaries),
        "accepted_count": accepted_count,
        "rejected_count": len(summaries) - accepted_count,
        "summary_artifact_id": art_id,
    }
    if accepted_count < target_k:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=(
                f"Quality gate passed for {accepted_count}/{target_k} required tasks: "
                + "; ".join(
                    f"{s['task_slug']}={s['critical_failures']}"
                    for s in summaries
                    if s["verdict"] != "accepted"
                )
            ),
            output_artifact_id=art_id,
            metrics=metrics,
        )

    ctx.log(
        f"Stage 15 completed: {accepted_count}/{len(summaries)} tasks passed mutation & quality gates.",
        details=metrics,
    )
    return StageExecutionOutcome(
        classification="SUCCESS",
        output_artifact_id=art_id,
        metrics=metrics,
    )


def handle_diversity_verification(
    ctx: StageExecutionContext,
    *,
    diversity_verifier: Optional[DiversityVerifier] = None,
    gateway: Optional[LLMGateway] = None,
) -> StageExecutionOutcome:
    """Stage 16: Pairwise AST/semantic/behavioral diversity verification & final 5-task selection."""
    if ctx.is_cancelled():
        return StageExecutionOutcome(
            classification="CANCELLED",
            error_message="Cancelled before diversity verification.",
        )

    with ctx.session_factory() as db:
        st15 = JobRepository.get_stage(db, ctx.job_id, "task_quality_assessment")
        if st15 is None or st15.status != "completed":
            return StageExecutionOutcome(
                classification="FAILED",
                retryable=False,
                error_message="Stage 16 requires completed Stage 15 (task_quality_assessment).",
            )
        proj = ProjectRepository.get(db, ctx.project_id)
        target_k = int(getattr(proj, "target_task_count", 5) or 5)
        tasks = _select_latest_packaged_tasks(db, ctx.job_id)
        qreports = {
            str(q.harbor_task_id): q
            for q in TaskRepository.list_quality_reports_for_job(db, ctx.job_id)
        }
        store = ArtifactStore.from_settings(ctx.settings)

        profiles = []
        accepted_tasks: list[HarborTask] = []
        for task in tasks:
            qr = qreports.get(str(task.id))
            if qr is None or qr.verdict != "accepted":
                continue
            cand = db.get(FeatureCandidate, str(task.candidate_id)) if task.candidate_id else None
            suite = db.get(TestSuite, str(task.test_suite_id)) if task.test_suite_id else None
            patch = db.get(ReferencePatch, str(suite.patch_id)) if suite else None
            spec = db.get(FeatureSpecification, str(patch.spec_id)) if patch else None
            if not (cand and suite and patch and spec):
                continue

            _, spec_b = store.retrieve_bytes(
                db, str(spec.instruction_md_artifact_id), actor_user_id=ctx.owner_id, is_admin=True
            )
            _, patch_b = store.retrieve_bytes(
                db, str(patch.patch_artifact_id), actor_user_id=ctx.owner_id, is_admin=True
            )
            _, tests_b = store.retrieve_bytes(
                db, str(suite.test_files_artifact_id), actor_user_id=ctx.owner_id, is_admin=True
            )
            tbundle = json.loads(tests_b.decode("utf-8"))
            profiles.append(
                build_task_diversity_profile(
                    harbor_task_id=str(task.id),
                    task_slug=task.task_slug,
                    candidate_id=str(cand.id),
                    title=cand.title,
                    proposal_summary=cand.proposal_summary,
                    subsystem=cand.target_subsystem,
                    spec_markdown=spec_b.decode("utf-8", errors="replace"),
                    diff_text=patch_b.decode("utf-8", errors="replace"),
                    files_changed=list(patch.files_changed_json or []),
                    test_files=dict(tbundle.get("test_files") or {}),
                    quality_score=float(qr.overall_score),
                    mutation_kill_rate=float(qr.mutation_kill_rate or 0.0),
                )
            )
            accepted_tasks.append(task)

    verifier = diversity_verifier or DiversityVerifier(settings=ctx.settings, gateway=gateway)
    dres = verifier.verify_and_select(profiles=profiles, target_count=target_k)

    with ctx.session_factory() as db:
        store = ArtifactStore.from_settings(ctx.settings)
        rep_art = store.store_bytes(
            db,
            owner_id=ctx.owner_id,
            artifact_type="quality_report",
            logical_name="stage16_diversity_report.json",
            data=json.dumps(dres.to_dict(), indent=2).encode("utf-8"),
            media_type="application/json; charset=utf-8",
            project_id=ctx.project_id,
            job_id=ctx.job_id,
        )
        dres.report_artifact_id = str(rep_art.id)
        selected_set = set(dres.selected_task_ids)
        for task in accepted_tasks:
            tid = str(task.id)
            is_sel = tid in selected_set and dres.passed
            TaskRepository.update_quality_selection(
                db,
                tid,
                selection_status="selected" if is_sel else "rejected_diversity",
                similarity_max=dres.max_selected_similarity if is_sel else None,
                diversity_cluster_id="selected_five" if is_sel else "rejected",
                diversity_report_artifact_id=str(rep_art.id),
                is_final_selected=is_sel,
            )
        db.commit()

    metrics = {
        "eligible_pool_count": dres.eligible_pool_count,
        "selected_count": len(dres.selected_task_ids),
        "distinct_subsystems": dres.distinct_subsystems,
        "max_selected_similarity": dres.max_selected_similarity,
        "diversity_report_artifact_id": dres.report_artifact_id,
    }
    if not dres.passed or len(dres.selected_task_ids) != target_k:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=f"Diversity verification failed: {'; '.join(dres.failure_reasons)}",
            output_artifact_id=dres.report_artifact_id,
            metrics=metrics,
        )

    ctx.log(
        f"Stage 16 completed: selected {len(dres.selected_task_ids)} diverse tasks across {len(dres.distinct_subsystems)} subsystems.",
        details=metrics,
    )
    return StageExecutionOutcome(
        classification="SUCCESS",
        output_artifact_id=dres.report_artifact_id,
        metrics=metrics,
    )


def register_phase15_handlers(
    registry: StageHandlerRegistry,
    *,
    mutation_tester: Optional[MutationTester] = None,
    quality_assessor: Optional[QualityAssessor] = None,
    diversity_verifier: Optional[DiversityVerifier] = None,
) -> None:
    """Bind Phase 15 handlers (Stages 15 and 16) into `registry`."""
    if mutation_tester is None and quality_assessor is None:
        registry.register("task_quality_assessment", handle_task_quality_assessment)
    else:
        registry.register(
            "task_quality_assessment",
            lambda ctx: handle_task_quality_assessment(
                ctx, mutation_tester=mutation_tester, quality_assessor=quality_assessor
            ),
        )

    if diversity_verifier is None:
        registry.register("diversity_verification", handle_diversity_verification)
    else:
        registry.register(
            "diversity_verification",
            lambda ctx: handle_diversity_verification(
                ctx, diversity_verifier=diversity_verifier
            ),
        )

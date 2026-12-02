"""Phase 14 DAG stage handlers (Stages 13 nop_validation and 14 oracle_validation)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from typing import Any, Optional

from sqlalchemy.orm import Session

from core.artifacts import ArtifactStore
from core.models import HarborTask, ValidationRun
from core.repo_allowlist import validate_repository_identity
from core.repositories import JobRepository, ProjectRepository, TaskRepository
from services.harbor_container_cleanup import ContainerCleanupReport, HarborContainerCleanup
from services.harbor_repair import HarborValidationRepairService, OracleRepairOutcome
from services.harbor_validator import (
    HarborTaskValidationOutcome,
    HarborValidationError,
    HarborValidator,
)
from services.llm import LLMGateway, LLMGatewayError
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


def _select_latest_packaged_tasks(db: Session, job_id: str) -> list[HarborTask]:
    """Select the highest task_version per task_slug among lint-passed packaged tasks."""
    rows = TaskRepository.list_harbor_tasks_for_job(db, job_id)
    latest_by_slug: dict[str, HarborTask] = {}
    for row in rows:
        if row.task_slug in latest_by_slug:
            continue
        if bool(row.lint_passed) and row.status == "packaged":
            latest_by_slug[row.task_slug] = row
    return sorted(latest_by_slug.values(), key=lambda t: t.task_slug)


def _should_use_parallel_validation(ctx: StageExecutionContext, task_count: int) -> bool:
    if task_count <= 1 or int(ctx.settings.harbor_validation_max_concurrency) <= 1:
        return False
    db_url = str(ctx.settings.get_database_url() or "").strip().lower()
    return not db_url.startswith("sqlite")


def _load_and_verify_context(
    ctx: StageExecutionContext,
) -> tuple[dict[str, Any], int, list[HarborTask]]:
    acq = _load_stage_metrics(ctx, "repo_acquisition")
    sel = _load_stage_metrics(ctx, "stable_commit_selection")
    intel = _load_stage_metrics(ctx, "repository_intelligence")

    repo_slug = str(acq.get("slug") or acq.get("repo_slug") or "").strip()
    validate_repository_identity(repo_slug)
    local_path = str(acq.get("local_path") or "").strip()
    base_commit = str(sel.get("commit_sha") or "").strip()
    snapshot_id = str(sel.get("snapshot_id") or "").strip()
    index_id = str(intel.get("index_id") or "").strip()
    license_spdx = str(acq.get("license_spdx") or "BSD-3-Clause").strip()
    if not local_path or not base_commit or not snapshot_id or not index_id:
        raise HarborValidationError(
            "Missing verified local_path, base_commit, snapshot_id, or index_id from upstream stages."
        )

    with ctx.session_factory() as db:
        proj = ProjectRepository.get(db, ctx.project_id)
        target_k = int(getattr(proj, "target_task_count", 5) or 5)
        tasks = _select_latest_packaged_tasks(db, ctx.job_id)

    for task in tasks:
        if str(task.base_commit or "") != base_commit:
            raise HarborValidationError(
                f"HarborTask '{task.task_slug}' base_commit '{task.base_commit}' != verified '{base_commit}'."
            )
        manifest_repo = str((task.manifest_json or {}).get("repository") or "").strip()
        if manifest_repo and manifest_repo != repo_slug:
            raise HarborValidationError(
                f"HarborTask '{task.task_slug}' repository '{manifest_repo}' != verified '{repo_slug}'."
            )

    repo_context = {
        "repo_slug": repo_slug,
        "local_path": Path(local_path),
        "base_commit": base_commit,
        "snapshot_id": snapshot_id,
        "index_id": index_id,
        "license_spdx": license_spdx,
    }
    return repo_context, target_k, tasks


def _outcome_to_summary_dict(outcome: HarborTaskValidationOutcome) -> dict[str, Any]:
    cleanup_dict = outcome.cleanup_report.to_dict() if outcome.cleanup_report else None
    return {
        "harbor_task_id": outcome.harbor_task_id,
        "task_slug": outcome.task_slug,
        "task_version": outcome.task_version,
        "mode": outcome.mode,
        "status": outcome.status,
        "passed": outcome.passed,
        "reward": outcome.reward,
        "exception_type": outcome.exception_type,
        "failure_case": outcome.failure_case,
        "reason": outcome.reason,
        "validation_run_id": outcome.validation_run_id,
        "harbor_run_id": outcome.harbor_run_id,
        "harbor_trial_id": outcome.harbor_trial_id,
        "cleanup": cleanup_dict,
    }


def _reconstruct_latest_passed_nop_outcome(
    db: Session,
    *,
    harbor_task: HarborTask,
) -> Optional[HarborTaskValidationOutcome]:
    runs = TaskRepository.list_validation_runs_for_task(db, str(harbor_task.id))
    nop_runs = [r for r in runs if r.mode == "nop"]
    if not nop_runs:
        return None
    latest = nop_runs[-1]
    passed = latest.status == "passed" and latest.reward == 0.0 and latest.exception_type is None
    meta = dict(latest.validation_metadata_json or {})
    cleanup_meta = dict(meta.get("cleanup") or {})
    cleanup_report = ContainerCleanupReport(
        status=str(latest.cleanup_status or "CLEANUP_PENDING"),
        trial_name=meta.get("trial_name") or latest.harbor_trial_id,
        expected_project_prefixes=list(meta.get("compose_project_prefixes") or []),
        identified_container_ids=list(latest.container_ids_json or []),
        remaining_container_ids=list(cleanup_meta.get("remaining_container_ids") or []),
    )
    return HarborTaskValidationOutcome(
        harbor_task_id=str(harbor_task.id),
        task_slug=str(harbor_task.task_slug),
        task_version=int(harbor_task.task_version),
        mode="nop",
        status=str(latest.status),
        passed=passed,
        reward=latest.reward,
        exception_type=latest.exception_type,
        failure_case=meta.get("failure_case"),
        reason=str(meta.get("reason") or ""),
        validation_run_id=str(latest.id),
        harbor_run_id=latest.harbor_run_id or "",
        harbor_trial_id=latest.harbor_trial_id,
        cleanup_report=cleanup_report,
        output_dir=Path(latest.output_dir) if latest.output_dir else Path("."),
    )


def handle_nop_validation(
    ctx: StageExecutionContext,
    *,
    validator: Optional[HarborValidator] = None,
) -> StageExecutionOutcome:
    """Stage 13: Execute real Harbor NOP validation (expected reward == 0.0) for packaged tasks."""
    if ctx.is_cancelled():
        return StageExecutionOutcome(
            classification="CANCELLED",
            error_message="Cancelled before Harbor NOP validation.",
        )

    if not ctx.settings.harbor_validation_enabled:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message="Harbor validation is disabled via HARBOR_VALIDATION_ENABLED=false.",
        )

    try:
        repo_ctx, target_k, latest_tasks = _load_and_verify_context(ctx)
    except Exception as exc:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=str(exc),
        )

    if len(latest_tasks) < target_k:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=(
                f"Expected at least {target_k} lint-passed Harbor tasks for NOP validation, "
                f"found {len(latest_tasks)}."
            ),
        )

    selected = latest_tasks[:target_k]
    val = validator or HarborValidator(settings=ctx.settings)

    if ctx.settings.harbor_cleanup_enabled:
        with ctx.session_factory() as db:
            val.cleanup.reconcile_orphaned_containers(db, job_id=ctx.job_id)
            db.commit()

    env_info = val.version_checker.check(require_docker=True)
    if not env_info.compatible:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=f"Harbor environment preflight failed: {'; '.join(env_info.errors)}",
        )

    def _run_one(task: HarborTask) -> HarborTaskValidationOutcome:
        return val.validate_task(
            db_session_factory=ctx.session_factory,
            harbor_task=task,
            job_id=ctx.job_id,
            project_id=ctx.project_id,
            owner_id=ctx.owner_id,
            repo_slug=repo_ctx["repo_slug"],
            mode="nop",
            attempt_number=1,
            cancel_check=ctx.is_cancelled,
            heartbeat_callback=ctx.heartbeat,
            env_info=env_info,
        )

    outcomes: list[HarborTaskValidationOutcome] = []
    if _should_use_parallel_validation(ctx, len(selected)):
        max_workers = min(int(ctx.settings.harbor_validation_max_concurrency), len(selected))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = [pool.submit(_run_one, task) for task in selected]
            for fut in futures:
                outcomes.append(fut.result())
    else:
        for task in selected:
            if ctx.is_cancelled():
                return StageExecutionOutcome(
                    classification="CANCELLED",
                    error_message="Cancelled during Harbor NOP validation.",
                )
            ctx.heartbeat()
            outcomes.append(_run_one(task))

    if ctx.is_cancelled() or any(o.failure_case == "cancelled" for o in outcomes):
        return StageExecutionOutcome(
            classification="CANCELLED",
            error_message="Harbor NOP validation cancelled.",
        )

    passed_count = sum(
        1 for o in outcomes if o.passed and o.reward == 0.0 and o.status == "passed"
    )
    crashed_count = sum(1 for o in outcomes if o.status == "crashed" or o.reward is None)
    failed_count = len(outcomes) - passed_count - crashed_count
    leftover_containers: list[str] = []
    for o in outcomes:
        if o.cleanup_report and o.cleanup_report.remaining_container_ids:
            leftover_containers.extend(o.cleanup_report.remaining_container_ids)

    report_payload = {
        "job_id": ctx.job_id,
        "stage": "nop_validation",
        "harbor_cli_version": env_info.cli_version,
        "docker_version": env_info.docker_version,
        "target_task_count": target_k,
        "evaluated_count": len(outcomes),
        "passed_count": passed_count,
        "failed_count": failed_count,
        "crashed_count": crashed_count,
        "leftover_container_ids": leftover_containers,
        "results": [_outcome_to_summary_dict(o) for o in outcomes],
    }
    report_bytes = json.dumps(report_payload, indent=2).encode("utf-8")

    with ctx.session_factory() as db:
        art = ArtifactStore.from_settings(ctx.settings).store_bytes(
            db,
            owner_id=ctx.owner_id,
            artifact_type="validation_log",
            logical_name="stage13_nop_validation_report.json",
            data=report_bytes,
            media_type="application/json; charset=utf-8",
            project_id=ctx.project_id,
            job_id=ctx.job_id,
        )
        db.commit()
        report_art_id = str(art.id)

    metrics = {
        "evaluated_count": len(outcomes),
        "passed_count": passed_count,
        "failed_count": failed_count,
        "crashed_count": crashed_count,
        "leftover_container_count": len(leftover_containers),
        "report_artifact_id": report_art_id,
        "harbor_version": env_info.cli_version,
    }

    if passed_count == len(selected) and len(selected) >= target_k:
        ctx.log(
            f"Harbor NOP validation passed for {passed_count}/{len(selected)} tasks (all rewards == 0.0).",
            details=metrics,
        )
        return StageExecutionOutcome(
            classification="SUCCESS",
            output_artifact_id=report_art_id,
            metrics=metrics,
        )

    failures = [
        f"{o.task_slug}({o.status}, reward={o.reward}, case={o.failure_case}): {o.reason}"
        for o in outcomes
        if not o.passed
    ]
    return StageExecutionOutcome(
        classification="FAILED",
        retryable=(crashed_count > 0 and failed_count == 0),
        error_message=f"Harbor NOP validation failed ({passed_count}/{len(selected)} passed): "
        + "; ".join(failures),
        output_artifact_id=report_art_id,
        metrics=metrics,
    )


def handle_oracle_validation(
    ctx: StageExecutionContext,
    *,
    validator: Optional[HarborValidator] = None,
    gateway: Optional[LLMGateway] = None,
) -> StageExecutionOutcome:
    """Stage 14: Execute real Harbor ORACLE validation (reward == 1.0) and bounded patch repair."""
    if ctx.is_cancelled():
        return StageExecutionOutcome(
            classification="CANCELLED",
            error_message="Cancelled before Harbor ORACLE validation.",
        )

    if not ctx.settings.harbor_validation_enabled:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message="Harbor validation is disabled via HARBOR_VALIDATION_ENABLED=false.",
        )

    with ctx.session_factory() as db:
        nop_stage = JobRepository.get_stage(db, ctx.job_id, "nop_validation")
        if nop_stage is None or nop_stage.status != "completed":
            return StageExecutionOutcome(
                classification="FAILED",
                retryable=False,
                error_message="Cannot execute ORACLE validation: Stage 13 'nop_validation' has not succeeded.",
            )

    try:
        repo_ctx, target_k, latest_tasks = _load_and_verify_context(ctx)
    except Exception as exc:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=str(exc),
        )

    if len(latest_tasks) < target_k:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=(
                f"Expected at least {target_k} lint-passed Harbor tasks for ORACLE validation, "
                f"found {len(latest_tasks)}."
            ),
        )

    selected = latest_tasks[:target_k]
    nop_outcomes_by_task_id: dict[str, HarborTaskValidationOutcome] = {}
    with ctx.session_factory() as db:
        for task in selected:
            nop_out = _reconstruct_latest_passed_nop_outcome(db, harbor_task=task)
            if nop_out is None or not nop_out.passed or nop_out.reward != 0.0:
                return StageExecutionOutcome(
                    classification="FAILED",
                    retryable=False,
                    error_message=(
                        f"HarborTask '{task.task_slug}' (v{task.task_version}) lacks a verified "
                        f"passed NOP validation run (reward == 0.0) before ORACLE execution."
                    ),
                )
            nop_outcomes_by_task_id[str(task.id)] = nop_out

    val = validator or HarborValidator(settings=ctx.settings)

    if ctx.settings.harbor_cleanup_enabled:
        with ctx.session_factory() as db:
            val.cleanup.reconcile_orphaned_containers(db, job_id=ctx.job_id)
            db.commit()

    env_info = val.version_checker.check(require_docker=True)
    if not env_info.compatible:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=f"Harbor environment preflight failed: {'; '.join(env_info.errors)}",
        )

    def _run_oracle_one(task: HarborTask) -> HarborTaskValidationOutcome:
        return val.validate_task(
            db_session_factory=ctx.session_factory,
            harbor_task=task,
            job_id=ctx.job_id,
            project_id=ctx.project_id,
            owner_id=ctx.owner_id,
            repo_slug=repo_ctx["repo_slug"],
            mode="oracle",
            attempt_number=1,
            cancel_check=ctx.is_cancelled,
            heartbeat_callback=ctx.heartbeat,
            env_info=env_info,
        )

    initial_oracle_outcomes: list[tuple[HarborTask, HarborTaskValidationOutcome]] = []
    if _should_use_parallel_validation(ctx, len(selected)):
        max_workers = min(int(ctx.settings.harbor_validation_max_concurrency), len(selected))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futs = [(task, pool.submit(_run_oracle_one, task)) for task in selected]
            for task, fut in futs:
                initial_oracle_outcomes.append((task, fut.result()))
    else:
        for task in selected:
            if ctx.is_cancelled():
                return StageExecutionOutcome(
                    classification="CANCELLED",
                    error_message="Cancelled during Harbor ORACLE validation.",
                )
            ctx.heartbeat()
            initial_oracle_outcomes.append((task, _run_oracle_one(task)))

    if ctx.is_cancelled() or any(o.failure_case == "cancelled" for _, o in initial_oracle_outcomes):
        return StageExecutionOutcome(
            classification="CANCELLED",
            error_message="Harbor ORACLE validation cancelled.",
        )

    final_entries: list[dict[str, Any]] = []
    passed_count = 0
    repaired_count = 0
    crashed_count = 0
    failed_count = 0
    leftover_containers: list[str] = []

    repair_svc: Optional[HarborValidationRepairService] = None

    for task, oracle_out in initial_oracle_outcomes:
        nop_out = nop_outcomes_by_task_id[str(task.id)]
        final_nop = nop_out
        final_oracle = oracle_out
        repair_info: Optional[dict[str, Any]] = None

        if not oracle_out.passed:
            elig = HarborValidationRepairService.classify_failure(
                nop_outcome=nop_out,
                oracle_outcome=oracle_out,
            )
            if elig.eligible and int(ctx.settings.harbor_oracle_max_repair_attempts) > 0:
                if repair_svc is None:
                    gw = gateway or LLMGateway(settings=ctx.settings)
                    repair_svc = HarborValidationRepairService(
                        gateway=gw,
                        validator=val,
                        settings=ctx.settings,
                    )
                repair_res: OracleRepairOutcome = repair_svc.repair_and_revalidate(
                    db_session_factory=ctx.session_factory,
                    harbor_task=task,
                    nop_outcome=nop_out,
                    oracle_outcome=oracle_out,
                    repo_path=repo_ctx["local_path"],
                    repo_slug=repo_ctx["repo_slug"],
                    license_spdx=repo_ctx["license_spdx"],
                    snapshot_id=repo_ctx["snapshot_id"],
                    index_id=repo_ctx["index_id"],
                    job_id=ctx.job_id,
                    project_id=ctx.project_id,
                    owner_id=ctx.owner_id,
                    verify_in_docker=True,
                    cancel_check=ctx.is_cancelled,
                    heartbeat_callback=ctx.heartbeat,
                )
                if repair_res.latest_nop_outcome is not None:
                    final_nop = repair_res.latest_nop_outcome
                if repair_res.latest_oracle_outcome is not None:
                    final_oracle = repair_res.latest_oracle_outcome
                if repair_res.repaired:
                    repaired_count += 1
                repair_info = {
                    "eligible": True,
                    "repaired": repair_res.repaired,
                    "attempts_used": repair_res.attempts_used,
                    "latest_task_id": str(repair_res.latest_harbor_task.id),
                    "latest_task_version": int(repair_res.latest_harbor_task.task_version),
                    "history": repair_res.history,
                    "errors": repair_res.errors,
                }
            else:
                repair_info = {
                    "eligible": elig.eligible,
                    "classification": elig.classification,
                    "reason": elig.reason,
                }

        task_ok = (
            final_nop.passed
            and final_nop.reward == 0.0
            and final_nop.exception_type is None
            and final_oracle.passed
            and final_oracle.reward == 1.0
            and final_oracle.exception_type is None
        )
        if task_ok:
            passed_count += 1
        elif final_oracle.status == "crashed" or final_oracle.reward is None:
            crashed_count += 1
        else:
            failed_count += 1

        for outcome_ref in (oracle_out, final_oracle):
            if outcome_ref.cleanup_report and outcome_ref.cleanup_report.remaining_container_ids:
                for cid in outcome_ref.cleanup_report.remaining_container_ids:
                    if cid not in leftover_containers:
                        leftover_containers.append(cid)

        final_entries.append(
            {
                "task_slug": final_oracle.task_slug,
                "task_id": final_oracle.harbor_task_id,
                "task_version": final_oracle.task_version,
                "passed": task_ok,
                "nop": _outcome_to_summary_dict(final_nop),
                "oracle": _outcome_to_summary_dict(final_oracle),
                "repair": repair_info,
            }
        )

    if ctx.is_cancelled():
        return StageExecutionOutcome(
            classification="CANCELLED",
            error_message="Harbor ORACLE validation cancelled.",
        )

    report_payload = {
        "job_id": ctx.job_id,
        "stage": "oracle_validation",
        "harbor_cli_version": env_info.cli_version,
        "docker_version": env_info.docker_version,
        "target_task_count": target_k,
        "evaluated_count": len(final_entries),
        "passed_count": passed_count,
        "repaired_count": repaired_count,
        "failed_count": failed_count,
        "crashed_count": crashed_count,
        "leftover_container_ids": leftover_containers,
        "results": final_entries,
    }
    report_bytes = json.dumps(report_payload, indent=2).encode("utf-8")

    with ctx.session_factory() as db:
        art = ArtifactStore.from_settings(ctx.settings).store_bytes(
            db,
            owner_id=ctx.owner_id,
            artifact_type="validation_log",
            logical_name="stage14_oracle_validation_report.json",
            data=report_bytes,
            media_type="application/json; charset=utf-8",
            project_id=ctx.project_id,
            job_id=ctx.job_id,
        )
        db.commit()
        report_art_id = str(art.id)

    metrics = {
        "evaluated_count": len(final_entries),
        "passed_count": passed_count,
        "repaired_count": repaired_count,
        "failed_count": failed_count,
        "crashed_count": crashed_count,
        "leftover_container_count": len(leftover_containers),
        "report_artifact_id": report_art_id,
        "harbor_version": env_info.cli_version,
    }

    if passed_count == len(selected) and len(selected) >= target_k:
        ctx.log(
            f"Harbor ORACLE validation passed for {passed_count}/{len(selected)} tasks "
            f"(all NOP==0.0, ORACLE==1.0; repaired={repaired_count}).",
            details=metrics,
        )
        return StageExecutionOutcome(
            classification="SUCCESS",
            output_artifact_id=report_art_id,
            metrics=metrics,
        )

    failures = [
        f"{e['task_slug']}(v{e['task_version']}, oracle_status={e['oracle']['status']}, "
        f"reward={e['oracle']['reward']}, case={e['oracle']['failure_case']}): {e['oracle']['reason']}"
        for e in final_entries
        if not e["passed"]
    ]
    return StageExecutionOutcome(
        classification="FAILED",
        retryable=(crashed_count > 0 and failed_count == 0),
        error_message=f"Harbor ORACLE validation failed ({passed_count}/{len(selected)} passed): "
        + "; ".join(failures),
        output_artifact_id=report_art_id,
        metrics=metrics,
    )


def register_phase14_handlers(
    registry: StageHandlerRegistry,
    *,
    validator: Optional[HarborValidator] = None,
    gateway: Optional[LLMGateway] = None,
) -> None:
    """Bind Phase 14 handlers (Stages 13 and 14) into `registry`."""
    if validator is None:
        registry.register("nop_validation", handle_nop_validation)
    else:
        registry.register(
            "nop_validation",
            lambda ctx: handle_nop_validation(ctx, validator=validator),
        )

    if validator is None and gateway is None:
        registry.register("oracle_validation", handle_oracle_validation)
    else:
        registry.register(
            "oracle_validation",
            lambda ctx: handle_oracle_validation(ctx, validator=validator, gateway=gateway),
        )

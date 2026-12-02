"""Phase 11-13 DAG stage handlers (Stages 9, 10, 11, and 12)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from core.artifacts import ArtifactStore
from core.models import (
    FeatureCandidate,
    FeatureSpecification,
    ReferencePatch,
    TestSuite,
)
from core.repositories import (
    JobRepository,
    ProjectRepository,
    RepositoryRegistry,
    TaskRepository,
)
from services.differential_validator import (
    DifferentialValidationError,
    DifferentialValidator,
    render_harbor_test_sh,
    validate_harbor_test_sh,
)
from services.harbor_packager import (
    HarborPackager,
    HarborPackagingError,
    normalize_task_slug,
)
from services.llm import LLMGateway, LLMGatewayError
from services.patch_generator import PatchGenerationError, PatchGenerator
from services.regression_selector import RegressionSelectionError, RegressionSelector
from services.repo_intelligence.indexer import RepositoryIntelligenceService
from services.repo_intelligence.query import RepoIntelligenceQuery
from services.test_generator import TestGenerationError, TestGenerator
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


def handle_reference_patch_generation(
    ctx: StageExecutionContext,
    *,
    gateway: Optional[LLMGateway] = None,
) -> StageExecutionOutcome:
    """Stage 9: Generate, verify (git apply + AST + Docker syntax), and store reference patches."""
    if ctx.is_cancelled():
        return StageExecutionOutcome(
            classification="CANCELLED",
            error_message="Cancelled before reference patch generation.",
        )

    acq = _load_stage_metrics(ctx, "repo_acquisition")
    sel = _load_stage_metrics(ctx, "stable_commit_selection")
    intel_metrics = _load_stage_metrics(ctx, "repository_intelligence")
    repo_path = Path(acq["local_path"])
    repo_slug = str(acq.get("slug") or acq.get("repo_slug") or "").strip()
    base_commit = str(sel.get("commit_sha") or "").strip()
    snapshot_id = str(sel["snapshot_id"])
    index_id = str(intel_metrics["index_id"])
    if not repo_slug or not base_commit:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message="Missing verified repo_slug/slug or commit_sha from upstream Stages 1-3.",
        )

    with ctx.session_factory() as db:
        proj = ProjectRepository.get(db, ctx.project_id)
        target_k = int(getattr(proj, "target_task_count", 5) or 5)
        specs = TaskRepository.list_specifications_for_job(db, ctx.job_id)
        cand_ids = {str(c.id) for c in TaskRepository.list_candidates_for_job(db, ctx.job_id)}
        spec_work_items = [
            (str(s.id), str(s.candidate_id))
            for s in specs
            if s.lint_status == "passed" and bool(s.immutable_locked)
        ][:target_k]

    if len(spec_work_items) < target_k:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=(
                f"Expected at least {target_k} passed immutable specs for reference patch "
                f"generation, found {len(spec_work_items)}."
            ),
        )

    svc = RepositoryIntelligenceService(settings=ctx.settings)
    with ctx.session_factory() as db:
        snap = svc.load_cached_index(
            db=db,
            snapshot_id=snapshot_id,
            owner_id=ctx.owner_id,
        )
    if snap is None:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message="Cached repository intelligence index not found for Stage 9.",
        )
    repo_query = RepoIntelligenceQuery(snap, settings=ctx.settings)

    active_gateway = gateway or LLMGateway(settings=ctx.settings)
    generator = PatchGenerator(gateway=active_gateway, settings=ctx.settings)

    patch_summaries: list[dict[str, Any]] = []
    try:
        for spec_id, cand_id in spec_work_items:
            if ctx.is_cancelled():
                return StageExecutionOutcome(
                    classification="CANCELLED",
                    error_message="Cancelled during reference patch generation.",
                )
            ctx.heartbeat()
            if cand_id not in cand_ids:
                raise PatchGenerationError(
                    f"Candidate '{cand_id}' missing for spec '{spec_id}'."
                )

            with ctx.session_factory() as db:
                spec_obj = db.get(FeatureSpecification, spec_id)
                cand_obj = db.get(FeatureCandidate, cand_id)
                assert spec_obj is not None and cand_obj is not None
                patch_row = generator.generate_for_specification(
                    db=db,
                    spec=spec_obj,
                    candidate=cand_obj,
                    repo_query=repo_query,
                    repo_path=repo_path,
                    repo_slug=repo_slug,
                    snapshot_id=snapshot_id,
                    base_commit=base_commit,
                    job_id=ctx.job_id,
                    project_id=ctx.project_id,
                    owner_id=ctx.owner_id,
                    verify_in_docker=True,
                    cancel_check=ctx.is_cancelled,
                    heartbeat_callback=ctx.heartbeat,
                )
                patch_summaries.append(
                    {
                        "id": str(patch_row.id),
                        "spec_id": str(patch_row.spec_id),
                        "candidate_id": str(cand_obj.id),
                        "version": patch_row.version,
                        "verification_status": patch_row.verification_status,
                        "git_apply_clean": bool(patch_row.git_apply_clean),
                        "sast_passed": bool(patch_row.sast_passed),
                        "files_changed": list(patch_row.files_changed_json or []),
                        "lines_added": patch_row.lines_added,
                        "lines_removed": patch_row.lines_removed,
                        "patch_sha256": patch_row.patch_sha256,
                        "patch_artifact_id": str(patch_row.patch_artifact_id)
                        if patch_row.patch_artifact_id
                        else None,
                        "solve_sh_artifact_id": str(patch_row.solve_sh_artifact_id)
                        if patch_row.solve_sh_artifact_id
                        else None,
                    }
                )
                db.commit()

        summary_bytes = json.dumps(
            {
                "job_id": ctx.job_id,
                "snapshot_id": snapshot_id,
                "base_commit": base_commit,
                "total_patches": len(patch_summaries),
                "patches": patch_summaries,
            },
            indent=2,
        ).encode("utf-8")
        with ctx.session_factory() as db:
            art = ArtifactStore.from_settings(ctx.settings).store_bytes(
                db,
                owner_id=ctx.owner_id,
                artifact_type="reference_patch",
                logical_name="stage9_reference_patches_summary.json",
                data=summary_bytes,
                media_type="application/json",
                project_id=ctx.project_id,
                job_id=ctx.job_id,
            )
            db.commit()
    except (LLMGatewayError, PatchGenerationError) as exc:
        retryable = isinstance(exc, LLMGatewayError) and exc.retryable
        msg = str(exc)
        classification = (
            "INFRASTRUCTURE_ERROR"
            if "infrastructure_error" in msg.lower()
            else ("RETRYING" if retryable else "FAILED")
        )
        return StageExecutionOutcome(
            classification=classification,
            retryable=retryable,
            error_message=msg,
        )
    except Exception as exc:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=f"Reference patch generation failed: {exc}",
        )

    metrics = {
        "total_patches": len(patch_summaries),
        "verified_patches": sum(1 for p in patch_summaries if p["verification_status"] == "passed"),
        "summary_artifact_id": str(art.id),
    }
    ctx.log(
        f"Generated and verified {metrics['verified_patches']} reference patch(es).",
        details=metrics,
    )
    return StageExecutionOutcome(
        classification="SUCCESS",
        output_artifact_id=str(art.id),
        metrics=metrics,
    )


def handle_feature_test_generation(
    ctx: StageExecutionContext,
    *,
    gateway: Optional[LLMGateway] = None,
) -> StageExecutionOutcome:
    """Stage 10: Generate independent spec-driven pytest suites & verify baseline failure."""
    if ctx.is_cancelled():
        return StageExecutionOutcome(
            classification="CANCELLED",
            error_message="Cancelled before feature test generation.",
        )

    acq = _load_stage_metrics(ctx, "repo_acquisition")
    sel = _load_stage_metrics(ctx, "stable_commit_selection")
    repo_path = Path(acq["local_path"])
    repo_slug = str(acq.get("slug") or acq.get("repo_slug") or "").strip()
    base_commit = str(sel.get("commit_sha") or "").strip()
    snapshot_id = str(sel["snapshot_id"])
    if not repo_slug or not base_commit:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message="Missing verified repo_slug/slug or commit_sha from upstream Stages 1-3.",
        )

    with ctx.session_factory() as db:
        proj = ProjectRepository.get(db, ctx.project_id)
        target_k = int(getattr(proj, "target_task_count", 5) or 5)
        patches = [
            p
            for p in TaskRepository.list_patches_for_job(db, ctx.job_id)
            if p.verification_status == "passed"
        ][:target_k]
        specs_by_id = {
            str(s.id): str(s.candidate_id)
            for s in TaskRepository.list_specifications_for_job(db, ctx.job_id)
        }
        cand_ids = {str(c.id) for c in TaskRepository.list_candidates_for_job(db, ctx.job_id)}
        patch_work_items: list[tuple[str, str, str]] = []
        for p in patches:
            s_id = str(p.spec_id)
            c_id = specs_by_id.get(s_id, "")
            patch_work_items.append((str(p.id), s_id, c_id))

    if len(patch_work_items) < target_k:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=(
                f"Expected at least {target_k} verified reference patches for Stage 10, found {len(patch_work_items)}."
            ),
        )

    svc = RepositoryIntelligenceService(settings=ctx.settings)
    with ctx.session_factory() as db:
        snap = svc.load_cached_index(db=db, snapshot_id=snapshot_id, owner_id=ctx.owner_id)
    if snap is None:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message="Cached repository intelligence index not found for Stage 10.",
        )
    repo_query = RepoIntelligenceQuery(snap, settings=ctx.settings)
    active_gateway = gateway or LLMGateway(settings=ctx.settings)
    generator = TestGenerator(gateway=active_gateway, settings=ctx.settings)

    suite_summaries: list[dict[str, Any]] = []
    try:
        for patch_id, spec_id, cand_id in patch_work_items:
            if ctx.is_cancelled():
                return StageExecutionOutcome(
                    classification="CANCELLED",
                    error_message="Cancelled during feature test generation.",
                )
            ctx.heartbeat()
            if not cand_id or cand_id not in cand_ids:
                raise TestGenerationError(f"Spec '{spec_id}' or Candidate '{cand_id}' missing.")

            with ctx.session_factory() as db:
                db_patch = db.get(ReferencePatch, patch_id)
                db_spec = db.get(FeatureSpecification, spec_id)
                db_cand = db.get(FeatureCandidate, cand_id)
                assert db_patch is not None and db_spec is not None and db_cand is not None
                suite_row = generator.generate_for_patch(
                    db=db,
                    spec=db_spec,
                    candidate=db_cand,
                    patch=db_patch,
                    repo_query=repo_query,
                    repo_path=repo_path,
                    repo_slug=repo_slug,
                    snapshot_id=snapshot_id,
                    base_commit=base_commit,
                    job_id=ctx.job_id,
                    project_id=ctx.project_id,
                    owner_id=ctx.owner_id,
                    verify_in_docker=True,
                    cancel_check=ctx.is_cancelled,
                    heartbeat_callback=ctx.heartbeat,
                )
                suite_summaries.append(
                    {
                        "id": str(suite_row.id),
                        "patch_id": str(suite_row.patch_id),
                        "fail_to_pass_count": len(suite_row.fail_to_pass_json or []),
                        "offline_policy_passed": bool(suite_row.offline_policy_passed),
                        "test_files_artifact_id": str(suite_row.test_files_artifact_id)
                        if suite_row.test_files_artifact_id
                        else None,
                    }
                )
                db.commit()

        with ctx.session_factory() as db:
            art = ArtifactStore.from_settings(ctx.settings).store_bytes(
                db,
                owner_id=ctx.owner_id,
                artifact_type="test_suite",
                logical_name="stage10_feature_tests_summary.json",
                data=json.dumps(
                    {
                        "job_id": ctx.job_id,
                        "snapshot_id": snapshot_id,
                        "total_suites": len(suite_summaries),
                        "suites": suite_summaries,
                    },
                    indent=2,
                ).encode("utf-8"),
                media_type="application/json",
                project_id=ctx.project_id,
                job_id=ctx.job_id,
            )
            db.commit()
    except (LLMGatewayError, TestGenerationError) as exc:
        retryable = isinstance(exc, LLMGatewayError) and exc.retryable
        msg = str(exc)
        classification = (
            "INFRASTRUCTURE_ERROR"
            if "infrastructure_error" in msg.lower()
            else ("RETRYING" if retryable else "FAILED")
        )
        return StageExecutionOutcome(
            classification=classification,
            retryable=retryable,
            error_message=msg,
        )
    except Exception as exc:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=f"Feature test generation failed: {exc}",
        )

    metrics = {
        "total_test_suites": len(suite_summaries),
        "total_fail_to_pass": sum(s["fail_to_pass_count"] for s in suite_summaries),
        "summary_artifact_id": str(art.id),
    }
    ctx.log(
        f"Generated {metrics['total_test_suites']} independent feature test suites "
        f"({metrics['total_fail_to_pass']} fail_to_pass cases).",
        details=metrics,
    )
    return StageExecutionOutcome(
        classification="SUCCESS",
        output_artifact_id=str(art.id),
        metrics=metrics,
    )


def handle_regression_test_selection(ctx: StageExecutionContext) -> StageExecutionOutcome:
    """Stage 11: Select impact-relevant pass_to_pass baseline tests, build test.sh, run differential validation."""
    if ctx.is_cancelled():
        return StageExecutionOutcome(
            classification="CANCELLED",
            error_message="Cancelled before regression test selection.",
        )

    acq = _load_stage_metrics(ctx, "repo_acquisition")
    sel = _load_stage_metrics(ctx, "stable_commit_selection")
    repo_path = Path(acq["local_path"])
    base_commit = str(sel["commit_sha"])
    snapshot_id = str(sel["snapshot_id"])

    svc = RepositoryIntelligenceService(settings=ctx.settings)
    with ctx.session_factory() as db:
        snap = svc.load_cached_index(db=db, snapshot_id=snapshot_id, owner_id=ctx.owner_id)
        suite_ids = [str(s.id) for s in TaskRepository.list_test_suites_for_job(db, ctx.job_id)]

    if snap is None:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message="Cached repository intelligence index not found for Stage 11.",
        )
    if not suite_ids:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message="No generated TestSuites available for Stage 11 regression selection.",
        )

    repo_query = RepoIntelligenceQuery(snap, settings=ctx.settings)
    selector = RegressionSelector(settings=ctx.settings)
    diff_val = DifferentialValidator(settings=ctx.settings)
    store = ArtifactStore.from_settings(ctx.settings)

    validated_summaries: list[dict[str, Any]] = []
    try:
        for suite_id in suite_ids:
            if ctx.is_cancelled():
                return StageExecutionOutcome(
                    classification="CANCELLED",
                    error_message="Cancelled during regression test selection & differential validation.",
                )
            ctx.heartbeat()

            with ctx.session_factory() as db:
                db_suite = db.get(TestSuite, suite_id)
                assert db_suite is not None
                patch_obj = db.get(ReferencePatch, str(db_suite.patch_id))
                assert patch_obj is not None
                spec_obj = db.get(FeatureSpecification, str(patch_obj.spec_id))
                assert spec_obj is not None
                cand_obj = db.get(FeatureCandidate, str(spec_obj.candidate_id))
                assert cand_obj is not None

                cand_id = str(cand_obj.id)
                cand_title = str(cand_obj.title)
                f2p_list = list(db_suite.fail_to_pass_json or [])
                test_files_art_id = str(db_suite.test_files_artifact_id)
                patch_art_id = str(patch_obj.patch_artifact_id)

                reg_res = selector.select_for_patch(
                    db=db,
                    patch=patch_obj,
                    candidate=cand_obj,
                    repo_query=repo_query,
                    snapshot_id=snapshot_id,
                    owner_id=ctx.owner_id,
                )
                _, bundle_raw = store.retrieve_bytes(
                    db,
                    test_files_art_id,
                    actor_user_id=ctx.owner_id,
                    is_admin=True,
                )
                test_bundle = json.loads(bundle_raw.decode("utf-8"))
                test_files: dict[str, str] = dict(test_bundle.get("test_files") or {})

                _, patch_raw = store.retrieve_bytes(
                    db,
                    patch_art_id,
                    actor_user_id=ctx.owner_id,
                    is_admin=True,
                )
                diff_text = patch_raw.decode("utf-8")

                p2p_list = list(reg_res.selected_nodeids)
                test_sh_text = render_harbor_test_sh(
                    fail_to_pass=f2p_list,
                    pass_to_pass=p2p_list,
                    feature_test_files=list(test_files.keys()),
                )
                sh_errs = validate_harbor_test_sh(test_sh_text)
                if sh_errs:
                    raise DifferentialValidationError(
                        f"Generated tests/test.sh failed verification: {'; '.join(sh_errs)}"
                    )
                test_sh_art = store.store_bytes(
                    db,
                    owner_id=ctx.owner_id,
                    artifact_type="verifier_script",
                    logical_name=f"test_{cand_id}.sh",
                    data=test_sh_text.encode("utf-8"),
                    media_type="text/x-shellscript; charset=utf-8",
                    project_id=ctx.project_id,
                    job_id=ctx.job_id,
                )
                test_sh_art_id = str(test_sh_art.id)
                db.commit()

                val_res = diff_val.validate_differential(
                    repo_path=repo_path,
                    base_commit=base_commit,
                    diff_text=diff_text,
                    test_files=test_files,
                    fail_to_pass=f2p_list,
                    pass_to_pass=p2p_list,
                    db=db,
                    job_id=ctx.job_id,
                    snapshot_id=snapshot_id,
                    owner_id=ctx.owner_id,
                    cancel_check=ctx.is_cancelled,
                    heartbeat_callback=ctx.heartbeat,
                )

                # Refresh db_suite cleanly after internal commits inside Docker ExecutionRunner
                db_suite = db.get(TestSuite, suite_id)
                assert db_suite is not None
                db_suite.pass_to_pass_json = p2p_list
                db_suite.test_sh_artifact_id = test_sh_art_id
                db_suite.selection_report_json = {
                    **dict(db_suite.selection_report_json or {}),
                    "regression": reg_res.rationale,
                }
                db_suite.baseline_execution_json = val_res.to_dict()["baseline"]
                db_suite.patched_execution_json = val_res.to_dict()["patched"]
                db_suite.differential_status = "passed" if val_res.passed else "failed"
                db.commit()

                if not val_res.passed:
                    raise DifferentialValidationError(
                        f"Differential validation failed for '{cand_title}': {'; '.join(val_res.errors)}"
                    )

                validated_summaries.append(
                    {
                        "test_suite_id": suite_id,
                        "candidate_id": cand_id,
                        "fail_to_pass_count": len(f2p_list),
                        "pass_to_pass_count": len(p2p_list),
                        "nop_reward": val_res.nop_reward,
                        "oracle_reward": val_res.oracle_reward,
                        "differential_status": "passed",
                    }
                )

        with ctx.session_factory() as db:
            art = store.store_bytes(
                db,
                owner_id=ctx.owner_id,
                artifact_type="test_manifest",
                logical_name="stage11_differential_validation.json",
                data=json.dumps(
                    {
                        "job_id": ctx.job_id,
                        "snapshot_id": snapshot_id,
                        "validated_suites": len(validated_summaries),
                        "suites": validated_summaries,
                    },
                    indent=2,
                ).encode("utf-8"),
                media_type="application/json",
                project_id=ctx.project_id,
                job_id=ctx.job_id,
            )
            db.commit()
    except (RegressionSelectionError, DifferentialValidationError) as exc:
        msg = str(exc)
        classification = "INFRASTRUCTURE_ERROR" if "infrastructure_error" in msg.lower() else "FAILED"
        return StageExecutionOutcome(
            classification=classification,
            retryable=False,
            error_message=msg,
        )
    except Exception as exc:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=f"Regression selection / differential validation failed: {exc}",
        )

    metrics = {
        "validated_suites": len(validated_summaries),
        "total_pass_to_pass": sum(s["pass_to_pass_count"] for s in validated_summaries),
        "summary_artifact_id": str(art.id),
    }
    ctx.log(
        f"Validated differential NOP=0 / ORACLE=1 across {metrics['validated_suites']} suite(s).",
        details=metrics,
    )
    return StageExecutionOutcome(
        classification="SUCCESS",
        output_artifact_id=str(art.id),
        metrics=metrics,
    )


def handle_harbor_task_packaging(ctx: StageExecutionContext) -> StageExecutionOutcome:
    """Stage 12: Assemble, verify visibility, and `harbor lint` atomic Harbor 0.25.x task directories."""
    if ctx.is_cancelled():
        return StageExecutionOutcome(
            classification="CANCELLED",
            error_message="Cancelled before Harbor task packaging.",
        )

    acq = _load_stage_metrics(ctx, "repo_acquisition")
    sel = _load_stage_metrics(ctx, "stable_commit_selection")
    repo_path = Path(acq["local_path"])
    repo_slug = str(acq.get("slug") or acq.get("repo_slug") or "").strip()
    base_commit = str(sel.get("commit_sha") or "").strip()
    if not repo_slug or not base_commit:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message="Missing verified repo_slug or commit_sha from upstream Stages 1-3.",
        )

    with ctx.session_factory() as db:
        proj = ProjectRepository.get(db, ctx.project_id)
        repo_row = RepositoryRegistry.get_by_slug(db, repo_slug)
        if repo_row is None or not str(repo_row.license_spdx or "").strip():
            return StageExecutionOutcome(
                classification="FAILED",
                retryable=False,
                error_message=f"Verified repository license metadata missing for '{repo_slug}'.",
            )
        license_spdx = str(repo_row.license_spdx).strip()
        target_k = min(
            int(getattr(proj, "target_task_count", 5) or 5),
            int(ctx.settings.harbor_max_tasks_per_job),
        )
        if target_k < 5:
            return StageExecutionOutcome(
                classification="FAILED",
                retryable=False,
                error_message=f"Competition mode requires at least 5 Harbor tasks per repository, got target={target_k}.",
            )
        suites = [
            s
            for s in TaskRepository.list_test_suites_for_job(db, ctx.job_id)
            if s.differential_status == "passed"
        ][:target_k]
        patches_by_id = {
            str(p.id): str(p.spec_id) for p in TaskRepository.list_patches_for_job(db, ctx.job_id)
        }
        specs_by_id = {
            str(s.id): str(s.candidate_id)
            for s in TaskRepository.list_specifications_for_job(db, ctx.job_id)
        }
        cands_titles = {
            str(c.id): str(c.title) for c in TaskRepository.list_candidates_for_job(db, ctx.job_id)
        }
        pack_items: list[tuple[str, str, str, str, str]] = []
        for idx, s in enumerate(suites, start=1):
            p_id = str(s.patch_id)
            sp_id = patches_by_id[p_id]
            c_id = specs_by_id[sp_id]
            slug = f"task_{idx:03d}_{normalize_task_slug(cands_titles[c_id], idx)}"
            pack_items.append((str(s.id), p_id, sp_id, c_id, slug))

    if len(pack_items) < target_k:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=(
                f"Expected at least {target_k} differentially validated suites for Stage 12, "
                f"found {len(pack_items)}."
            ),
        )

    packager = HarborPackager(settings=ctx.settings)
    packaged_tasks: list[dict[str, Any]] = []
    try:
        for suite_id, patch_id, spec_id, cand_id, slug in pack_items:
            if ctx.is_cancelled():
                return StageExecutionOutcome(
                    classification="CANCELLED",
                    error_message="Cancelled during Harbor task packaging.",
                )
            ctx.heartbeat()

            with ctx.session_factory() as db:
                db_suite = db.get(TestSuite, suite_id)
                db_patch = db.get(ReferencePatch, patch_id)
                db_spec = db.get(FeatureSpecification, spec_id)
                db_cand = db.get(FeatureCandidate, cand_id)
                assert db_suite is not None and db_patch is not None and db_spec is not None and db_cand is not None
                ht = packager.package_task(
                    db=db,
                    job_id=ctx.job_id,
                    project_id=ctx.project_id,
                    owner_id=ctx.owner_id,
                    task_slug=slug,
                    repo_path=repo_path,
                    repo_slug=repo_slug,
                    license_spdx=license_spdx,
                    base_commit=base_commit,
                    candidate=db_cand,
                    spec=db_spec,
                    patch=db_patch,
                    test_suite=db_suite,
                )
                db.commit()
                packaged_tasks.append(
                    {
                        "id": str(ht.id),
                        "task_slug": ht.task_slug,
                        "status": ht.status,
                        "lint_passed": bool(ht.lint_passed),
                        "harbor_version": ht.harbor_version,
                        "package_dir": ht.package_dir,
                        "package_checksum_sha256": ht.package_checksum_sha256,
                        "package_artifact_id": str(ht.package_artifact_id)
                        if ht.package_artifact_id
                        else None,
                    }
                )

        with ctx.session_factory() as db:
            summary_art = ArtifactStore.from_settings(ctx.settings).store_bytes(
                db,
                owner_id=ctx.owner_id,
                artifact_type="harbor_package",
                logical_name="stage12_harbor_packages_summary.json",
                data=json.dumps(
                    {
                        "job_id": ctx.job_id,
                        "base_commit": base_commit,
                        "total_packaged": len(packaged_tasks),
                        "tasks": packaged_tasks,
                    },
                    indent=2,
                ).encode("utf-8"),
                media_type="application/json",
                project_id=ctx.project_id,
                job_id=ctx.job_id,
            )
            db.commit()
            summary_art_id = str(summary_art.id)
    except HarborPackagingError as exc:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=str(exc),
        )
    except Exception as exc:
        return StageExecutionOutcome(
            classification="FAILED",
            retryable=False,
            error_message=f"Harbor task packaging failed: {exc}",
        )

    metrics = {
        "total_packaged": len(packaged_tasks),
        "lint_passed_count": sum(1 for t in packaged_tasks if t["lint_passed"]),
        "summary_artifact_id": summary_art_id,
    }
    ctx.log(
        f"Packaged and lint-validated {metrics['lint_passed_count']} Harbor {ctx.settings.harbor_schema_version} tasks.",
        details=metrics,
    )
    return StageExecutionOutcome(
        classification="SUCCESS",
        output_artifact_id=summary_art_id,
        metrics=metrics,
    )


def register_phase11_13_handlers(registry: StageHandlerRegistry) -> None:
    """Bind Phase 11-13 handlers incrementally into `registry`."""
    registry.register("reference_patch_generation", handle_reference_patch_generation)
    registry.register("feature_test_generation", handle_feature_test_generation)
    registry.register("regression_test_selection", handle_regression_test_selection)
    registry.register("harbor_task_packaging", handle_harbor_task_packaging)

"""MutationTester orchestrating AST mutant generation, Docker runs & reports (Phase 15)."""
from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

from sqlalchemy.orm import Session

from core.artifacts import ArtifactStore
from core.config import Settings, get_settings
from core.models import HarborTask, ReferencePatch, TestSuite
from core.path_manager import PathManager
from services.execution_runner import ContainerExecutionResult, ExecutionRunner
from services.quality.mutation_classifier import (
    classify_mutant_execution,
    compute_mutation_kill_rate,
)
from services.quality.mutation_operators import generate_mutants_for_patched_workspace
from services.quality.mutation_runner import MutantDockerRunner
from services.quality.schemas import MutantExecutionRecord, MutationReportPayload


class MutationTestingError(RuntimeError):
    """Raised when mutation testing cannot run due to missing lineage or disabled engine."""


def render_mutation_report_markdown(report: MutationReportPayload) -> str:
    rate_str = f"{report.mutation_kill_rate:.2%}" if report.mutation_kill_rate is not None else "N/A (0 valid)"
    verdict_str = "ACCEPTED" if report.accepted else "REJECTED"
    lines = [
        f"# MUTATION_REPORT — {report.task_slug}",
        "",
        f"- **Harbor Task ID:** `{report.harbor_task_id}`",
        f"- **Baseline Commit SHA:** `{report.base_commit}`",
        f"- **Reference Patch SHA-256:** `{report.reference_patch_sha256}`",
        f"- **Feature Test Suite SHA-256:** `{report.feature_test_suite_sha256}`",
        f"- **Engine / Operator Version:** `{report.mutation_engine_version}` / `{report.operator_version}`",
        f"- **Mutation Seed:** `{report.mutation_seed}`",
        f"- **Project Threshold (`{report.threshold_version}`):** `{report.threshold:.2f}` *(calibrated project policy, not official competition threshold)*",
        f"- **Measured Kill Rate (`KILLED / (KILLED + SURVIVED)`):** **{rate_str}** -> **{verdict_str}**",
        "",
        "## Summary Counts",
        "",
        "| Metric | Count |",
        "|---|---|",
        f"| Total Attempts | {report.total_attempts} |",
        f"| Valid (Killed + Survived) | {report.valid_mutants} |",
        f"| Killed | {report.killed_mutants} |",
        f"| Survived | {report.survived_mutants} |",
        f"| Invalid | {report.invalid_mutants} |",
        f"| Equivalent | {report.equivalent_mutants} |",
        f"| Timed Out | {report.timed_out_mutants} |",
        f"| Infrastructure Errors | {report.infra_error_mutants} |",
        f"| Unresolved | {report.unresolved_mutants} |",
        "",
        "## Individual Mutants",
        "",
        "| Mutant ID | Operator | Location | Classification | Duration (s) | Evidence |",
        "|---|---|---|---|---:|---|",
    ]
    for rec in report.records:
        ev = rec.failure_evidence.replace("\n", " ").replace("|", "/")[:140]
        lines.append(
            f"| `{rec.mutant_id}` | `{rec.operator_id}` | `{rec.file_path}:{rec.line_number}` (`{rec.symbol_name}`) | `{rec.classification}` | {rec.duration_sec:.2f} | {ev} |"
        )
    if report.weak_test_areas:
        lines.extend(["", "## Weak Test Areas (Surviving Mutants)", ""])
        for area in report.weak_test_areas:
            lines.append(f"- {area}")
    lines.append("")
    return "\n".join(lines)


class MutationTester:
    """Executes deterministic patch-scoped AST mutation testing inside isolated Docker containers."""

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        execution_runner: Optional[ExecutionRunner] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.execution_runner = execution_runner or ExecutionRunner(settings=self.settings)
        self.runner = MutantDockerRunner(
            settings=self.settings, execution_runner=self.execution_runner
        )
        self.path_manager = PathManager.from_settings(self.settings)

    def evaluate_task(
        self,
        *,
        db_session_factory: Callable[[], Session],
        harbor_task: HarborTask,
        repo_path: Path,
        snapshot_id: str,
        job_id: str,
        project_id: str,
        owner_id: str,
        cancel_check: Optional[Callable[[], bool]] = None,
        heartbeat_callback: Optional[Callable[[], None]] = None,
    ) -> MutationReportPayload:
        if not self.settings.mutation_enabled:
            raise MutationTestingError("Mutation testing is disabled via MUTATION_ENABLED=false.")

        store = ArtifactStore.from_settings(self.settings)
        task_id = str(harbor_task.id)
        task_slug = str(harbor_task.task_slug)
        base_commit = str(harbor_task.base_commit)

        with db_session_factory() as db:
            suite = db.get(TestSuite, str(harbor_task.test_suite_id)) if harbor_task.test_suite_id else None
            patch = db.get(ReferencePatch, str(suite.patch_id)) if suite else None
            if suite is None or patch is None or not patch.patch_artifact_id or not suite.test_files_artifact_id:
                raise MutationTestingError(
                    f"HarborTask '{task_slug}' lacks linked ReferencePatch or TestSuite artifacts."
                )
            _, patch_bytes = store.retrieve_bytes(
                db, str(patch.patch_artifact_id), actor_user_id=owner_id, is_admin=True
            )
            _, tests_bytes = store.retrieve_bytes(
                db, str(suite.test_files_artifact_id), actor_user_id=owner_id, is_admin=True
            )
            diff_text = patch_bytes.decode("utf-8", errors="replace")
            tests_bundle = json.loads(tests_bytes.decode("utf-8"))
            test_files = dict(tests_bundle.get("test_files") or {})
            f2p_nodeids = list(suite.fail_to_pass_json or [])
            patch_sha = str(patch.patch_sha256 or "")
            suite_sha = str(suite.test_suite_sha256 or "")

        if not f2p_nodeids or not test_files:
            raise MutationTestingError(
                f"HarborTask '{task_slug}' has empty feature tests / fail_to_pass_json."
            )

        scope_id = f"mut_ref_{task_slug[:24].replace('..', '_')}_{uuid.uuid4().hex[:8]}"
        base_tmp = self.path_manager.get_temp_dir(scope_id)
        patched_dir = base_tmp / "patched_ref"
        records: list[MutantExecutionRecord] = []

        try:
            self.runner.prepare_patched_reference_tree(
                repo_path=repo_path,
                base_commit=base_commit,
                diff_text=diff_text,
                dest_dir=patched_dir,
            )
            mutants = generate_mutants_for_patched_workspace(
                patched_repo_dir=patched_dir,
                diff_text=diff_text,
                operators=list(self.settings.mutation_operators),
                max_attempts=int(self.settings.mutation_max_attempts_per_task),
                seed=int(self.settings.mutation_seed),
            )

            max_out = int(self.settings.mutation_max_output_bytes)
            for idx, mut in enumerate(mutants, start=1):
                if cancel_check and cancel_check():
                    raise MutationTestingError("Cancelled during mutation testing.")
                if heartbeat_callback:
                    heartbeat_callback()

                with db_session_factory() as db:
                    mut_art = store.store_bytes(
                        db,
                        owner_id=owner_id,
                        artifact_type="quality_report",
                        logical_name=f"{task_slug}_mutant_{idx}_{mut.mutant_id}.py",
                        data=mut.mutated_source.encode("utf-8")[:max_out],
                        media_type="text/x-python; charset=utf-8",
                        project_id=project_id,
                        job_id=job_id,
                    )
                    db.commit()
                    mut_art_id = str(mut_art.id)

                if not mut.syntax_valid or mut.equivalent_evidence:
                    rec = classify_mutant_execution(
                        mutant=mut,
                        run_res=ContainerExecutionResult(
                            classification="SUCCESS",
                            exit_code=0,
                            stdout="",
                            stderr="",
                            duration_sec=0.0,
                        ),
                        junit_bytes=b"",
                        mutant_artifact_id=mut_art_id,
                    )
                    records.append(rec)
                    continue

                with db_session_factory() as db:
                    run_res, junit_bytes = self.runner.execute_mutant(
                        patched_tree=patched_dir,
                        mutant=mut,
                        test_files=test_files,
                        fail_to_pass_nodeids=f2p_nodeids,
                        db=db,
                        job_id=job_id,
                        snapshot_id=snapshot_id,
                        owner_id=owner_id,
                        cancel_check=cancel_check,
                        heartbeat_callback=heartbeat_callback,
                    )
                    db.commit()

                rec = classify_mutant_execution(
                    mutant=mut,
                    run_res=run_res,
                    junit_bytes=junit_bytes,
                    mutant_artifact_id=mut_art_id,
                )
                records.append(rec)
        finally:
            self.path_manager.cleanup_temp_dir(base_tmp)

        killed = sum(1 for r in records if r.classification == "KILLED")
        survived = sum(1 for r in records if r.classification == "SURVIVED")
        invalid = sum(1 for r in records if r.classification == "INVALID")
        equivalent = sum(1 for r in records if r.classification == "EQUIVALENT")
        timed_out = sum(1 for r in records if r.classification == "TIMED_OUT")
        infra_err = sum(1 for r in records if r.classification == "INFRASTRUCTURE_ERROR")
        unresolved = sum(1 for r in records if r.classification == "UNRESOLVED")
        valid_count = killed + survived
        kill_rate = compute_mutation_kill_rate(records)
        threshold = float(self.settings.mutation_min_kill_rate)
        accepted = kill_rate is not None and kill_rate >= threshold

        weak_areas = [
            f"{r.file_path}:{r.line_number} ({r.symbol_name}, {r.operator_id}): `{r.original_snippet}` -> `{r.mutated_snippet}` survived."
            for r in records
            if r.classification == "SURVIVED"
        ]

        payload = MutationReportPayload(
            harbor_task_id=task_id,
            task_slug=task_slug,
            base_commit=base_commit,
            reference_patch_sha256=patch_sha,
            feature_test_suite_sha256=suite_sha,
            mutation_engine_version=self.settings.mutation_engine_version,
            operator_version=self.settings.mutation_operator_version,
            threshold_version=self.settings.mutation_threshold_version,
            mutation_seed=int(self.settings.mutation_seed),
            total_attempts=len(records),
            valid_mutants=valid_count,
            killed_mutants=killed,
            survived_mutants=survived,
            invalid_mutants=invalid,
            equivalent_mutants=equivalent,
            timed_out_mutants=timed_out,
            infra_error_mutants=infra_err,
            unresolved_mutants=unresolved,
            mutation_kill_rate=kill_rate,
            threshold=threshold,
            accepted=accepted,
            weak_test_areas=weak_areas,
            records=records,
        )

        json_bytes = json.dumps(payload.to_dict(), indent=2).encode("utf-8")
        md_bytes = render_mutation_report_markdown(payload).encode("utf-8")
        with db_session_factory() as db:
            j_art = store.store_bytes(
                db,
                owner_id=owner_id,
                artifact_type="quality_report",
                logical_name=f"{task_slug}_MUTATION_REPORT.json",
                data=json_bytes,
                media_type="application/json; charset=utf-8",
                project_id=project_id,
                job_id=job_id,
            )
            m_art = store.store_bytes(
                db,
                owner_id=owner_id,
                artifact_type="quality_report",
                logical_name=f"{task_slug}_MUTATION_REPORT.md",
                data=md_bytes,
                media_type="text/markdown; charset=utf-8",
                project_id=project_id,
                job_id=job_id,
            )
            db.commit()
            payload.report_json_artifact_id = str(j_art.id)
            payload.report_md_artifact_id = str(m_art.id)

        return payload

"""Bounded ORACLE Reference-Patch Repair Workflow (Phase 14)."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from sqlalchemy.orm import Session

from core.artifacts import ArtifactStore
from core.config import Settings, get_settings
from core.models import (
    FeatureCandidate,
    FeatureSpecification,
    HarborTask,
    ReferencePatch,
    TestSuite,
)
from core.repositories import TaskRepository
from services.differential_validator import DifferentialValidator, render_harbor_test_sh
from services.harbor_packager import HarborPackager
from services.harbor_validator import HarborTaskValidationOutcome, HarborValidator
from services.llm import LLMGateway
from services.patch_generator import PatchGenerator
from services.repo_intelligence.indexer import RepositoryIntelligenceService
from services.repo_intelligence.query import RepoIntelligenceQuery

_NON_REPAIRABLE_CASES = {
    "infrastructure_crash",
    "harbor_exception",
    "verifier_crash",
    "test_collection_error",
    "regression_collection_crash",
    "missing_verifier_evidence",
    "cancelled",
}


@dataclass
class OracleRepairEligibility:
    eligible: bool
    classification: str
    reason: str


@dataclass
class OracleRepairOutcome:
    repaired: bool
    attempts_used: int
    latest_harbor_task: HarborTask
    latest_nop_outcome: Optional[HarborTaskValidationOutcome] = None
    latest_oracle_outcome: Optional[HarborTaskValidationOutcome] = None
    history: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class HarborValidationRepairService:
    """Classifies failed Harbor ORACLE runs and executes bounded patch repair + full revalidation."""

    def __init__(
        self,
        *,
        gateway: LLMGateway,
        validator: HarborValidator,
        settings: Optional[Settings] = None,
    ) -> None:
        self.gateway = gateway
        self.validator = validator
        self.settings = settings or gateway.settings or get_settings()
        self.patch_generator = PatchGenerator(gateway=self.gateway, settings=self.settings)
        self.diff_validator = DifferentialValidator(settings=self.settings)
        self.packager = HarborPackager(settings=self.settings)

    @staticmethod
    def classify_failure(
        *,
        nop_outcome: HarborTaskValidationOutcome,
        oracle_outcome: HarborTaskValidationOutcome,
    ) -> OracleRepairEligibility:
        if not nop_outcome.passed or nop_outcome.reward != 0.0:
            return OracleRepairEligibility(
                eligible=False,
                classification="nop_invalid",
                reason="Cannot invoke ORACLE reference-patch repair when NOP validation did not pass with 0.0.",
            )
        if oracle_outcome.status == "crashed" or oracle_outcome.reward is None:
            return OracleRepairEligibility(
                eligible=False,
                classification=oracle_outcome.failure_case or "infrastructure_crash",
                reason="Harbor trial crashed or produced null reward; patch repair prohibited.",
            )
        if oracle_outcome.failure_case in _NON_REPAIRABLE_CASES:
            return OracleRepairEligibility(
                eligible=False,
                classification=str(oracle_outcome.failure_case),
                reason=f"Non-patch failure classification '{oracle_outcome.failure_case}'.",
            )
        # Eligible when Harbor completed normally with numeric reward < 1.0
        if oracle_outcome.reward < 1.0:
            return OracleRepairEligibility(
                eligible=True,
                classification=oracle_outcome.failure_case or "genuine_reference_patch_failure",
                reason="Valid Harbor trial returned finite reward < 1.0 after clean NOP=0.0; eligible for patch repair.",
            )
        return OracleRepairEligibility(
            eligible=False,
            classification="already_passed",
            reason="ORACLE reward is already 1.0.",
        )

    def repair_and_revalidate(
        self,
        *,
        db_session_factory: Callable[[], Session],
        harbor_task: HarborTask,
        nop_outcome: HarborTaskValidationOutcome,
        oracle_outcome: HarborTaskValidationOutcome,
        repo_path: Path,
        repo_slug: str,
        license_spdx: str,
        snapshot_id: str,
        index_id: str,
        job_id: str,
        project_id: str,
        owner_id: str,
        verify_in_docker: bool = True,
        cancel_check: Optional[Callable[[], bool]] = None,
        heartbeat_callback: Optional[Callable[[], None]] = None,
    ) -> OracleRepairOutcome:
        elig = self.classify_failure(nop_outcome=nop_outcome, oracle_outcome=oracle_outcome)
        if not elig.eligible:
            return OracleRepairOutcome(
                repaired=False,
                attempts_used=0,
                latest_harbor_task=harbor_task,
                latest_nop_outcome=nop_outcome,
                latest_oracle_outcome=oracle_outcome,
                errors=[elig.reason],
            )

        max_attempts = max(0, int(self.settings.harbor_oracle_max_repair_attempts))
        if max_attempts == 0:
            return OracleRepairOutcome(
                repaired=False,
                attempts_used=0,
                latest_harbor_task=harbor_task,
                latest_nop_outcome=nop_outcome,
                latest_oracle_outcome=oracle_outcome,
                errors=["Oracle repair disabled (harbor_oracle_max_repair_attempts=0)."],
            )

        current_task = harbor_task
        current_nop = nop_outcome
        current_oracle = oracle_outcome
        history: list[dict[str, Any]] = []
        errors: list[str] = []

        # Load immutable lineage IDs cleanly
        with db_session_factory() as db:
            suite = db.get(TestSuite, str(current_task.test_suite_id))
            old_patch = db.get(ReferencePatch, str(suite.patch_id)) if suite else None
            spec = db.get(FeatureSpecification, str(old_patch.spec_id)) if old_patch else None
            cand = db.get(FeatureCandidate, str(current_task.candidate_id))
            if not (suite and old_patch and spec and cand):
                raise RuntimeError(f"Incomplete lineage for HarborTask '{current_task.id}' during ORACLE repair.")
            spec_id = str(spec.id)
            cand_id = str(cand.id)
            suite_id = str(suite.id)
            task_slug = str(current_task.task_slug)
            base_commit = str(current_task.base_commit)
            snap_idx = RepositoryIntelligenceService(settings=self.settings).load_cached_index(
                db=db, snapshot_id=snapshot_id, owner_id=owner_id
            )
            if snap_idx is None:
                raise RuntimeError(f"Missing RepositorySnapshot index '{index_id}' for ORACLE repair.")
            repo_query = RepoIntelligenceQuery(snap_idx, settings=self.settings)

        store = ArtifactStore.from_settings(self.settings)
        for attempt in range(1, max_attempts + 1):
            if cancel_check and cancel_check():
                errors.append("Cancelled during ORACLE patch repair.")
                break

            try:
                # 1. Generate new verified patch version through Phase 11 PatchGenerator
                with db_session_factory() as db:
                    db_spec = db.get(FeatureSpecification, spec_id)
                    db_cand = db.get(FeatureCandidate, cand_id)
                    assert db_spec is not None and db_cand is not None
                    new_patch = self.patch_generator.generate_for_specification(
                        db=db,
                        spec=db_spec,
                        candidate=db_cand,
                        repo_query=repo_query,
                        repo_path=repo_path,
                        repo_slug=repo_slug,
                        snapshot_id=snapshot_id,
                        base_commit=base_commit,
                        job_id=job_id,
                        project_id=project_id,
                        owner_id=owner_id,
                        verify_in_docker=verify_in_docker,
                        cancel_check=cancel_check,
                        heartbeat_callback=heartbeat_callback,
                    )
                    db.commit()
                    new_patch_id = str(new_patch.id)
                    new_patch_art_id = str(new_patch.patch_artifact_id)

                # 2. Re-run Phase 12 DifferentialValidator using the unchanged immutable feature tests & P2P manifest
                with db_session_factory() as db:
                    old_suite = db.get(TestSuite, suite_id)
                    assert old_suite is not None
                    _, patch_bytes = store.retrieve_bytes(db, new_patch_art_id, actor_user_id=owner_id, is_admin=True)
                    _, tests_bytes = store.retrieve_bytes(
                        db, str(old_suite.test_files_artifact_id), actor_user_id=owner_id, is_admin=True
                    )
                    import json

                    tests_bundle = json.loads(tests_bytes.decode("utf-8"))
                    test_files = dict(tests_bundle.get("test_files") or {})
                    f2p_list = list(old_suite.fail_to_pass_json or [])
                    p2p_list = list(old_suite.pass_to_pass_json or [])
                    test_sh_text = render_harbor_test_sh(
                        fail_to_pass=f2p_list,
                        pass_to_pass=p2p_list,
                        feature_test_files=list(test_files.keys()),
                    )
                    test_sh_art = store.store_bytes(
                        db,
                        owner_id=owner_id,
                        artifact_type="verifier_script",
                        logical_name=f"test_{cand_id}_repair_{attempt}.sh",
                        data=test_sh_text.encode("utf-8"),
                        media_type="text/x-shellscript; charset=utf-8",
                        project_id=project_id,
                        job_id=job_id,
                    )
                    diff_res = self.diff_validator.validate_differential(
                        repo_path=repo_path,
                        base_commit=base_commit,
                        diff_text=patch_bytes.decode("utf-8"),
                        test_files=test_files,
                        fail_to_pass=f2p_list,
                        pass_to_pass=p2p_list,
                        db=db,
                        job_id=job_id,
                        snapshot_id=snapshot_id,
                        owner_id=owner_id,
                        cancel_check=cancel_check,
                        heartbeat_callback=heartbeat_callback,
                    )
                    new_suite = TaskRepository.create_test_suite(
                        db,
                        patch_id=new_patch_id,
                        version=1,
                        fail_to_pass_json=f2p_list,
                        pass_to_pass_json=p2p_list,
                        test_files_artifact_id=str(old_suite.test_files_artifact_id),
                        test_sh_artifact_id=str(test_sh_art.id),
                        test_suite_sha256=old_suite.test_suite_sha256,
                        offline_policy_passed=True,
                        differential_status="passed" if diff_res.passed else "failed",
                        criteria_mapping_json=dict(old_suite.criteria_mapping_json or {}),
                        baseline_execution_json=diff_res.to_dict()["baseline"],
                        patched_execution_json=diff_res.to_dict()["patched"],
                        selection_report_json=dict(old_suite.selection_report_json or {}),
                        provider=old_suite.provider,
                        model=old_suite.model,
                    )
                    db.commit()
                    new_suite_id = str(new_suite.id)

                if not diff_res.passed:
                    history.append(
                        {"attempt": attempt, "stage": "differential_validation", "passed": False, "errors": diff_res.errors}
                    )
                    errors.extend(diff_res.errors)
                    continue

                # 3. Package as new immutable HarborTask version (never overwrites v1!)
                with db_session_factory() as db:
                    db_cand = db.get(FeatureCandidate, cand_id)
                    db_spec = db.get(FeatureSpecification, spec_id)
                    db_patch = db.get(ReferencePatch, new_patch_id)
                    db_suite = db.get(TestSuite, new_suite_id)
                    assert db_cand and db_spec and db_patch and db_suite
                    current_task = self.packager.package_task(
                        db=db,
                        job_id=job_id,
                        project_id=project_id,
                        owner_id=owner_id,
                        task_slug=task_slug,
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

                # 4. Re-run actual Harbor NOP AND actual Harbor ORACLE on the new immutable package
                current_nop = self.validator.validate_task(
                    db_session_factory=db_session_factory,
                    harbor_task=current_task,
                    job_id=job_id,
                    project_id=project_id,
                    owner_id=owner_id,
                    repo_slug=repo_slug,
                    mode="nop",
                    attempt_number=1,
                    cancel_check=cancel_check,
                    heartbeat_callback=heartbeat_callback,
                )
                if not current_nop.passed:
                    history.append(
                        {"attempt": attempt, "stage": "harbor_nop", "passed": False, "reward": current_nop.reward}
                    )
                    errors.append(f"Repair attempt {attempt} failed Harbor NOP revalidation: {current_nop.reason}")
                    continue

                current_oracle = self.validator.validate_task(
                    db_session_factory=db_session_factory,
                    harbor_task=current_task,
                    job_id=job_id,
                    project_id=project_id,
                    owner_id=owner_id,
                    repo_slug=repo_slug,
                    mode="oracle",
                    attempt_number=1,
                    cancel_check=cancel_check,
                    heartbeat_callback=heartbeat_callback,
                )
                history.append(
                    {
                        "attempt": attempt,
                        "harbor_task_version": current_task.task_version,
                        "nop_reward": current_nop.reward,
                        "oracle_reward": current_oracle.reward,
                        "passed": current_oracle.passed,
                    }
                )
                if current_oracle.passed:
                    return OracleRepairOutcome(
                        repaired=True,
                        attempts_used=attempt,
                        latest_harbor_task=current_task,
                        latest_nop_outcome=current_nop,
                        latest_oracle_outcome=current_oracle,
                        history=history,
                    )
            except Exception as exc:
                history.append({"attempt": attempt, "error": str(exc)})
                errors.append(f"Repair attempt {attempt} failed: {exc}")

        return OracleRepairOutcome(
            repaired=False,
            attempts_used=len(history),
            latest_harbor_task=current_task,
            latest_nop_outcome=current_nop,
            latest_oracle_outcome=current_oracle,
            history=history,
            errors=errors,
        )

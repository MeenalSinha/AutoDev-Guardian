"""Evidence-backed QualityAssessor computing rubric scores & fail-closed critical overrides (Phase 15)."""
from __future__ import annotations

import json
import re
from typing import Any, Optional

from sqlalchemy.orm import Session

from core.config import Settings, get_settings
from core.models import (
    FeatureCandidate,
    FeatureSpecification,
    HarborTask,
    ReferencePatch,
    TestSuite,
    ValidationRun,
)
from core.repositories import TaskRepository
from services.quality.quality_rubric import build_dimension_score, normalized_rubric_weights
from services.quality.schemas import (
    MutationReportPayload,
    QualityAssessmentResult,
    QualityDimensionScore,
)


class QualityAssessor:
    """Evaluates every HarborTask using measured Phase 7-14 + Phase 15 Mutation evidence."""

    def __init__(self, *, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()

    def assess_task(
        self,
        *,
        db: Session,
        harbor_task: HarborTask,
        mutation_report: MutationReportPayload,
        nop_run: Optional[ValidationRun],
        oracle_run: Optional[ValidationRun],
        verified_base_commit: str,
    ) -> QualityAssessmentResult:
        weights = normalized_rubric_weights(self.settings)
        critical_failures: list[str] = []

        cand = db.get(FeatureCandidate, str(harbor_task.candidate_id)) if harbor_task.candidate_id else None
        suite = db.get(TestSuite, str(harbor_task.test_suite_id)) if harbor_task.test_suite_id else None
        patch = db.get(ReferencePatch, str(suite.patch_id)) if suite else None
        spec = db.get(FeatureSpecification, str(patch.spec_id)) if patch else None

        # Validate Harbor task package & baseline integrity
        valid_sha = bool(
            re.fullmatch(r"[0-9a-f]{40}", str(harbor_task.base_commit or ""))
            and str(harbor_task.base_commit) == verified_base_commit
        )
        if not valid_sha:
            critical_failures.append(
                f"Invalid or mismatched base_commit '{harbor_task.base_commit}' != '{verified_base_commit}'."
            )
        if not bool(harbor_task.lint_passed) or harbor_task.status != "packaged":
            critical_failures.append(
                f"HarborTask '{harbor_task.task_slug}' is not packaged/lint_passed (status={harbor_task.status})."
            )

        # A. Novelty & Feature Value
        novelty_ok = bool(cand and cand.novelty_status in ("verified_novel", "novel") and cand.task_type != "bug_fix")
        if cand is None or not novelty_ok:
            critical_failures.append("Feature candidate missing or failed novelty/non-bug-fix check.")
        novelty_score = float(getattr(cand, "rank_score", 0.0) or 0.0) if novelty_ok else 0.0
        if novelty_ok and novelty_score == 0.0:
            novelty_score = 0.85

        # B. Specification Quality & Anti-Leakage
        spec_ok = bool(spec and spec.leakage_check_passed and spec.lint_status == "passed" and spec.immutable_locked)
        if spec is None or not spec_ok:
            critical_failures.append("Feature specification failed leakage/lint check or is not locked.")
        spec_score = float(getattr(spec, "clarity_score", 0.0) or 0.0) if spec_ok else 0.0

        # C. Implementation Quality
        impl_ok = bool(
            patch
            and patch.git_apply_clean
            and patch.sast_passed
            and patch.verification_status == "passed"
            and bool(patch.files_changed_json)
        )
        if patch is None or not impl_ok:
            critical_failures.append("Reference patch failed git apply, SAST, or verification gate.")
        files_cnt = len(getattr(patch, "files_changed_json", []) or [])
        impl_score = 1.0 if impl_ok and 1 <= files_cnt <= 5 else (0.85 if impl_ok else 0.0)

        # D. Test Quality & Coverage
        f2p_cnt = len(getattr(suite, "fail_to_pass_json", []) or []) if suite else 0
        p2p_cnt = len(getattr(suite, "pass_to_pass_json", []) or []) if suite else 0
        tests_ok = bool(
            suite
            and suite.offline_policy_passed
            and suite.differential_status == "passed"
            and f2p_cnt >= 1
            and p2p_cnt >= 1
        )
        if not tests_ok:
            critical_failures.append("Differential test suite failed offline/differential requirements.")
        test_score = 0.0
        if tests_ok:
            f2p_factor = min(1.0, f2p_cnt / 3.0)
            p2p_factor = min(1.0, p2p_cnt / 5.0)
            test_score = round(0.5 * f2p_factor + 0.5 * p2p_factor, 4)

        # E. Mutation Effectiveness
        mut_rate = mutation_report.mutation_kill_rate
        mut_thresh = float(self.settings.mutation_min_kill_rate)
        mut_ok = mut_rate is not None and mut_rate >= mut_thresh
        if mut_rate is None:
            critical_failures.append("Mutation testing produced zero valid mutants (kill rate unavailable/null).")
            mut_score = 0.0
        else:
            if not mut_ok:
                critical_failures.append(
                    f"Mutation kill rate {mut_rate:.2%} is below threshold {mut_thresh:.2%}."
                )
            mut_score = float(mut_rate)

        # F. Realism & Conventions
        realism_ok = bool(
            cand
            and cand.target_subsystem
            and patch
            and (int(patch.lines_added or 0) + int(patch.lines_removed or 0)) >= 3
        )
        realism_score = 0.90 if realism_ok else 0.40

        # G. Reproducibility & Harbor NOP/ORACLE Validation
        nop_ok = bool(
            nop_run and nop_run.status == "passed" and nop_run.reward == 0.0 and nop_run.exception_type is None
        )
        oracle_ok = bool(
            oracle_run
            and oracle_run.status == "passed"
            and oracle_run.reward == 1.0
            and oracle_run.exception_type is None
        )
        if not nop_ok:
            critical_failures.append("Harbor NOP validation did not pass with exact reward 0.0.")
        if not oracle_ok:
            critical_failures.append("Harbor ORACLE validation did not pass with exact reward 1.0.")
        repro_ok = valid_sha and nop_ok and oracle_ok and bool(harbor_task.package_checksum_sha256)
        repro_score = 1.0 if repro_ok else 0.0

        dimensions: list[QualityDimensionScore] = [
            build_dimension_score(
                dimension="novelty",
                score=novelty_score,
                weight=weights["novelty"],
                evidence={"candidate_id": str(cand.id) if cand else None, "novelty_status": getattr(cand, "novelty_status", None)},
                reasoning="Candidate novelty and non-bug-fix status verified.",
                validation_status="passed" if novelty_ok else "failed",
            ),
            build_dimension_score(
                dimension="specification",
                score=spec_score,
                weight=weights["specification"],
                evidence={"spec_id": str(spec.id) if spec else None, "clarity_score": getattr(spec, "clarity_score", None)},
                reasoning="Immutable anti-leakage checked specification clarity.",
                validation_status="passed" if spec_ok else "failed",
            ),
            build_dimension_score(
                dimension="implementation",
                score=impl_score,
                weight=weights["implementation"],
                evidence={"patch_id": str(patch.id) if patch else None, "files_changed": files_cnt, "sast_passed": getattr(patch, "sast_passed", False)},
                reasoning="Patch cleanly applies to baseline and passes AST safety scan.",
                validation_status="passed" if impl_ok else "failed",
            ),
            build_dimension_score(
                dimension="test_quality",
                score=test_score,
                weight=weights["test_quality"],
                evidence={"f2p_count": f2p_cnt, "p2p_count": p2p_cnt, "offline_policy_passed": getattr(suite, "offline_policy_passed", False)},
                reasoning="Differential offline feature & regression test coverage.",
                validation_status="passed" if tests_ok else "failed",
            ),
            build_dimension_score(
                dimension="mutation",
                score=mut_score,
                weight=weights["mutation"],
                evidence={"kill_rate": mut_rate, "valid": mutation_report.valid_mutants, "killed": mutation_report.killed_mutants, "threshold": mut_thresh},
                reasoning="Docker AST mutation kill rate against feature tests.",
                validation_status="passed" if mut_ok else "failed",
            ),
            build_dimension_score(
                dimension="realism",
                score=realism_score,
                weight=weights["realism"],
                evidence={"subsystem": getattr(cand, "target_subsystem", None), "lines_changed": (getattr(patch, "lines_added", 0) or 0) + (getattr(patch, "lines_removed", 0) or 0)},
                reasoning="Realistic feature scope aligned with repository subsystem conventions.",
                validation_status="passed" if realism_ok else "warning",
            ),
            build_dimension_score(
                dimension="reproducibility",
                score=repro_score,
                weight=weights["reproducibility"],
                evidence={"base_commit": harbor_task.base_commit, "nop_reward": getattr(nop_run, "reward", None), "oracle_reward": getattr(oracle_run, "reward", None), "package_checksum": harbor_task.package_checksum_sha256},
                reasoning="Harbor 0.25.0 NOP=0.0, ORACLE=1.0, and package checksum integrity.",
                validation_status="passed" if repro_ok else "failed",
            ),
        ]

        overall = round(sum(d.weighted_contribution for d in dimensions), 4)
        min_accept = float(self.settings.quality_min_acceptance_score)
        if overall < min_accept:
            critical_failures.append(
                f"Overall quality score {overall:.4f} < min_acceptance_score {min_accept:.4f}."
            )

        verdict = "accepted" if len(critical_failures) == 0 else "rejected"
        rationale = (
            f"Accepted with quality score {overall:.4f} (mutation kill rate={mut_rate:.2%})."
            if verdict == "accepted"
            else "Rejected: " + "; ".join(critical_failures)
        )
        refs = {
            "candidate_id": str(cand.id) if cand else None,
            "spec_id": str(spec.id) if spec else None,
            "patch_id": str(patch.id) if patch else None,
            "suite_id": str(suite.id) if suite else None,
            "nop_validation_run_id": str(nop_run.id) if nop_run else None,
            "oracle_validation_run_id": str(oracle_run.id) if oracle_run else None,
            "mutation_report_json_artifact_id": mutation_report.report_json_artifact_id,
            "mutation_report_md_artifact_id": mutation_report.report_md_artifact_id,
        }

        return QualityAssessmentResult(
            harbor_task_id=str(harbor_task.id),
            task_slug=str(harbor_task.task_slug),
            rubric_version=self.settings.quality_rubric_version,
            overall_score=overall,
            min_acceptance_score=min_accept,
            verdict=verdict,
            critical_failures=critical_failures,
            dimensions=dimensions,
            rationale=rationale,
            evidence_refs=refs,
        )

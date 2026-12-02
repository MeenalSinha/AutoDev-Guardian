"""Structured schemas for Phase 15 Mutation Testing, Quality Assessment, and Diversity."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

MUTATION_CLASSIFICATIONS = (
    "KILLED",
    "SURVIVED",
    "INVALID",
    "EQUIVALENT",
    "TIMED_OUT",
    "INFRASTRUCTURE_ERROR",
    "UNRESOLVED",
)


@dataclass
class MutantSpec:
    mutant_id: str
    operator_id: str
    file_path: str
    symbol_name: str
    line_number: int
    original_snippet: str
    mutated_snippet: str
    mutated_source: str
    mutated_source_sha256: str
    syntax_valid: bool = True
    equivalent_evidence: Optional[str] = None


@dataclass
class MutantExecutionRecord:
    mutant_id: str
    operator_id: str
    file_path: str
    symbol_name: str
    line_number: int
    classification: str  # One of MUTATION_CLASSIFICATIONS
    duration_sec: float
    execution_run_id: Optional[str] = None
    mutant_artifact_id: Optional[str] = None
    exit_code: Optional[int] = None
    tests_total: int = 0
    tests_passed: int = 0
    tests_failed: int = 0
    tests_errors: int = 0
    failure_evidence: str = ""
    original_snippet: str = ""
    mutated_snippet: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "mutant_id": self.mutant_id,
            "operator_id": self.operator_id,
            "file_path": self.file_path,
            "symbol_name": self.symbol_name,
            "line_number": self.line_number,
            "classification": self.classification,
            "duration_sec": round(float(self.duration_sec), 4),
            "execution_run_id": self.execution_run_id,
            "mutant_artifact_id": self.mutant_artifact_id,
            "exit_code": self.exit_code,
            "tests_total": self.tests_total,
            "tests_passed": self.tests_passed,
            "tests_failed": self.tests_failed,
            "tests_errors": self.tests_errors,
            "failure_evidence": self.failure_evidence,
            "original_snippet": self.original_snippet,
            "mutated_snippet": self.mutated_snippet,
        }


@dataclass
class MutationReportPayload:
    harbor_task_id: str
    task_slug: str
    base_commit: str
    reference_patch_sha256: str
    feature_test_suite_sha256: str
    mutation_engine_version: str
    operator_version: str
    threshold_version: str
    mutation_seed: int
    total_attempts: int
    valid_mutants: int
    killed_mutants: int
    survived_mutants: int
    invalid_mutants: int
    equivalent_mutants: int
    timed_out_mutants: int
    infra_error_mutants: int
    unresolved_mutants: int
    mutation_kill_rate: Optional[float]
    threshold: float
    accepted: bool
    weak_test_areas: list[str] = field(default_factory=list)
    records: list[MutantExecutionRecord] = field(default_factory=list)
    report_json_artifact_id: Optional[str] = None
    report_md_artifact_id: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "harbor_task_id": self.harbor_task_id,
            "task_slug": self.task_slug,
            "base_commit": self.base_commit,
            "reference_patch_sha256": self.reference_patch_sha256,
            "feature_test_suite_sha256": self.feature_test_suite_sha256,
            "mutation_engine_version": self.mutation_engine_version,
            "operator_version": self.operator_version,
            "threshold_version": self.threshold_version,
            "threshold_policy": "project_calibrated_non_official",
            "mutation_seed": self.mutation_seed,
            "total_attempts": self.total_attempts,
            "valid_mutants": self.valid_mutants,
            "killed_mutants": self.killed_mutants,
            "survived_mutants": self.survived_mutants,
            "invalid_mutants": self.invalid_mutants,
            "equivalent_mutants": self.equivalent_mutants,
            "timed_out_mutants": self.timed_out_mutants,
            "infra_error_mutants": self.infra_error_mutants,
            "unresolved_mutants": self.unresolved_mutants,
            "mutation_kill_rate": self.mutation_kill_rate,
            "threshold": self.threshold,
            "accepted": self.accepted,
            "weak_test_areas": list(self.weak_test_areas),
            "records": [r.to_dict() for r in self.records],
            "report_json_artifact_id": self.report_json_artifact_id,
            "report_md_artifact_id": self.report_md_artifact_id,
        }


@dataclass
class QualityDimensionScore:
    dimension: str
    score: float
    max_score: float
    weight: float
    weighted_contribution: float
    evidence: dict[str, Any]
    reasoning: str
    validation_status: str  # passed | failed | warning

    def to_dict(self) -> dict[str, Any]:
        return {
            "dimension": self.dimension,
            "score": round(float(self.score), 4),
            "max_score": round(float(self.max_score), 4),
            "weight": round(float(self.weight), 4),
            "weighted_contribution": round(float(self.weighted_contribution), 4),
            "evidence": self.evidence,
            "reasoning": self.reasoning,
            "validation_status": self.validation_status,
        }


@dataclass
class QualityAssessmentResult:
    harbor_task_id: str
    task_slug: str
    rubric_version: str
    overall_score: float
    min_acceptance_score: float
    verdict: str  # accepted | rejected
    critical_failures: list[str]
    dimensions: list[QualityDimensionScore]
    rationale: str
    evidence_refs: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "harbor_task_id": self.harbor_task_id,
            "task_slug": self.task_slug,
            "rubric_version": self.rubric_version,
            "rubric_policy": "project_calibrated_non_official",
            "overall_score": round(float(self.overall_score), 4),
            "min_acceptance_score": round(float(self.min_acceptance_score), 4),
            "verdict": self.verdict,
            "critical_failures": list(self.critical_failures),
            "dimensions": [d.to_dict() for d in self.dimensions],
            "rationale": self.rationale,
            "evidence_refs": dict(self.evidence_refs),
        }


@dataclass
class PairwiseDiversityScore:
    task_a_id: str
    task_b_id: str
    task_a_slug: str
    task_b_slug: str
    shared_files: list[str]
    shared_symbols: list[str]
    file_overlap: float
    symbol_overlap: float
    structural_similarity: float
    semantic_similarity: float
    semantic_method: str
    test_intent_similarity: float
    subsystem_overlap: float
    behavioral_overlap: float
    combined_similarity: float
    diversity_score: float
    is_behavioral_duplicate: bool
    explanation: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_a_id": self.task_a_id,
            "task_b_id": self.task_b_id,
            "task_a_slug": self.task_a_slug,
            "task_b_slug": self.task_b_slug,
            "shared_files": list(self.shared_files),
            "shared_symbols": list(self.shared_symbols),
            "file_overlap": round(self.file_overlap, 4),
            "symbol_overlap": round(self.symbol_overlap, 4),
            "structural_similarity": round(self.structural_similarity, 4),
            "semantic_similarity": round(self.semantic_similarity, 4),
            "semantic_method": self.semantic_method,
            "test_intent_similarity": round(self.test_intent_similarity, 4),
            "subsystem_overlap": round(self.subsystem_overlap, 4),
            "behavioral_overlap": round(self.behavioral_overlap, 4),
            "combined_similarity": round(self.combined_similarity, 4),
            "diversity_score": round(self.diversity_score, 4),
            "is_behavioral_duplicate": self.is_behavioral_duplicate,
            "explanation": self.explanation,
        }


@dataclass
class DiversityVerificationResult:
    passed: bool
    strategy: str
    target_count: int
    eligible_pool_count: int
    selected_task_ids: list[str]
    selected_task_slugs: list[str]
    rejected_alternatives: list[dict[str, Any]]
    pairwise_comparisons: list[PairwiseDiversityScore]
    distinct_subsystems: list[str]
    max_selected_similarity: float
    selection_rationale: str
    failure_reasons: list[str] = field(default_factory=list)
    report_artifact_id: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "strategy": self.strategy,
            "target_count": self.target_count,
            "eligible_pool_count": self.eligible_pool_count,
            "selected_task_ids": list(self.selected_task_ids),
            "selected_task_slugs": list(self.selected_task_slugs),
            "rejected_alternatives": list(self.rejected_alternatives),
            "pairwise_comparisons": [p.to_dict() for p in self.pairwise_comparisons],
            "distinct_subsystems": list(self.distinct_subsystems),
            "max_selected_similarity": round(self.max_selected_similarity, 4),
            "selection_rationale": self.selection_rationale,
            "failure_reasons": list(self.failure_reasons),
            "report_artifact_id": self.report_artifact_id,
        }

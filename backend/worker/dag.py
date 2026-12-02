"""
Centralized 18-stage RepoTask Forge DAG registry.

Every benchmark-generation stage, dependency edge, artifact contract, retry
budget, timeout, and cancellation/failure policy is defined here once.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True)
class StageDefinition:
    stage_id: str
    stage_order: int
    display_name: str
    dependencies: tuple[str, ...]
    input_artifacts: tuple[str, ...]
    output_artifact_type: str
    max_retries: int = 1
    timeout_sec: int = 600
    idempotent: bool = True
    failure_policy: str = "fail_job"
    cancel_policy: str = "cooperative"


STAGE_DEFINITIONS: tuple[StageDefinition, ...] = (
    StageDefinition(
        stage_id="repo_acquisition",
        stage_order=1,
        display_name="Repository Acquisition",
        dependencies=(),
        input_artifacts=(),
        output_artifact_type="repo_snapshot",
        max_retries=2,
        timeout_sec=300,
    ),
    StageDefinition(
        stage_id="identity_verification",
        stage_order=2,
        display_name="Identity Verification",
        dependencies=("repo_acquisition",),
        input_artifacts=("repo_snapshot",),
        output_artifact_type="analysis_report",
        max_retries=1,
        timeout_sec=120,
    ),
    StageDefinition(
        stage_id="stable_commit_selection",
        stage_order=3,
        display_name="Stable Commit Selection",
        dependencies=("identity_verification",),
        input_artifacts=("repo_snapshot",),
        output_artifact_type="repo_snapshot",
        max_retries=1,
        timeout_sec=120,
    ),
    StageDefinition(
        stage_id="baseline_test_verification",
        stage_order=4,
        display_name="Baseline Test Verification",
        dependencies=("stable_commit_selection",),
        input_artifacts=("repo_snapshot",),
        output_artifact_type="validation_log",
        max_retries=1,
        timeout_sec=900,
    ),
    StageDefinition(
        stage_id="repository_intelligence",
        stage_order=5,
        display_name="Repository Intelligence",
        dependencies=("baseline_test_verification",),
        input_artifacts=("repo_snapshot", "validation_log"),
        output_artifact_type="analysis_report",
        max_retries=1,
        timeout_sec=600,
    ),
    StageDefinition(
        stage_id="feature_opportunity_discovery",
        stage_order=6,
        display_name="Feature Opportunity Discovery",
        dependencies=("repository_intelligence",),
        input_artifacts=("analysis_report",),
        output_artifact_type="analysis_report",
        max_retries=2,
        timeout_sec=600,
    ),
    StageDefinition(
        stage_id="novelty_verification",
        stage_order=7,
        display_name="Novelty Verification",
        dependencies=("feature_opportunity_discovery",),
        input_artifacts=("analysis_report",),
        output_artifact_type="analysis_report",
        max_retries=1,
        timeout_sec=300,
    ),
    StageDefinition(
        stage_id="feature_spec_generation",
        stage_order=8,
        display_name="Feature Specification Generation",
        dependencies=("novelty_verification",),
        input_artifacts=("analysis_report",),
        output_artifact_type="feature_spec",
        max_retries=2,
        timeout_sec=600,
    ),
    StageDefinition(
        stage_id="reference_patch_generation",
        stage_order=9,
        display_name="Reference Patch Generation",
        dependencies=("feature_spec_generation",),
        input_artifacts=("feature_spec",),
        output_artifact_type="reference_patch",
        max_retries=2,
        timeout_sec=900,
    ),
    StageDefinition(
        stage_id="feature_test_generation",
        stage_order=10,
        display_name="Feature Test Generation",
        dependencies=("reference_patch_generation",),
        input_artifacts=("feature_spec", "reference_patch"),
        output_artifact_type="test_suite",
        max_retries=2,
        timeout_sec=600,
    ),
    StageDefinition(
        stage_id="regression_test_selection",
        stage_order=11,
        display_name="Regression Test Selection",
        dependencies=("baseline_test_verification", "feature_test_generation"),
        input_artifacts=("validation_log", "test_suite"),
        output_artifact_type="test_suite",
        max_retries=1,
        timeout_sec=600,
    ),
    StageDefinition(
        stage_id="harbor_task_packaging",
        stage_order=12,
        display_name="Harbor Task Packaging",
        dependencies=(
            "feature_spec_generation",
            "reference_patch_generation",
            "feature_test_generation",
            "regression_test_selection",
        ),
        input_artifacts=("feature_spec", "reference_patch", "test_suite"),
        output_artifact_type="harbor_package",
        max_retries=1,
        timeout_sec=300,
    ),
    StageDefinition(
        stage_id="nop_validation",
        stage_order=13,
        display_name="NOP Validation",
        dependencies=("harbor_task_packaging",),
        input_artifacts=("harbor_package",),
        output_artifact_type="validation_log",
        max_retries=1,
        timeout_sec=900,
    ),
    StageDefinition(
        stage_id="oracle_validation",
        stage_order=14,
        display_name="ORACLE Validation",
        dependencies=("harbor_task_packaging", "nop_validation"),
        input_artifacts=("harbor_package", "validation_log"),
        output_artifact_type="validation_log",
        max_retries=1,
        timeout_sec=900,
    ),
    StageDefinition(
        stage_id="task_quality_assessment",
        stage_order=15,
        display_name="Task Quality and Mutation Assessment",
        dependencies=("nop_validation", "oracle_validation"),
        input_artifacts=("validation_log", "harbor_package"),
        output_artifact_type="quality_report",
        max_retries=1,
        timeout_sec=900,
    ),
    StageDefinition(
        stage_id="diversity_verification",
        stage_order=16,
        display_name="Diversity Verification",
        dependencies=("task_quality_assessment",),
        input_artifacts=("quality_report",),
        output_artifact_type="quality_report",
        max_retries=1,
        timeout_sec=300,
    ),
    StageDefinition(
        stage_id="validated_package_assembly",
        stage_order=17,
        display_name="Validated Task Package Assembly",
        dependencies=("diversity_verification",),
        input_artifacts=("harbor_package", "quality_report"),
        output_artifact_type="evidence_bundle",
        max_retries=1,
        timeout_sec=300,
    ),
    StageDefinition(
        stage_id="evidence_reports_generation",
        stage_order=18,
        display_name="Evidence and Reports Generation",
        dependencies=("validated_package_assembly",),
        input_artifacts=("evidence_bundle",),
        output_artifact_type="evidence_bundle",
        max_retries=1,
        timeout_sec=300,
    ),
)

STAGE_BY_ID: dict[str, StageDefinition] = {s.stage_id: s for s in STAGE_DEFINITIONS}


def validate_dag() -> None:
    """Verify DAG stage ordering uniqueness and acyclicity."""
    if len(STAGE_DEFINITIONS) != 18:
        raise ValueError(f"Expected 18 stages, found {len(STAGE_DEFINITIONS)}.")
    orders = [s.stage_order for s in STAGE_DEFINITIONS]
    if orders != list(range(1, 19)):
        raise ValueError("Stage orders must be contiguous 1..18.")
    seen: set[str] = set()
    for stage in STAGE_DEFINITIONS:
        if stage.stage_id in seen:
            raise ValueError(f"Duplicate stage_id '{stage.stage_id}'.")
        for dep in stage.dependencies:
            if dep not in STAGE_BY_ID:
                raise ValueError(f"Unknown dependency '{dep}' for '{stage.stage_id}'.")
            if STAGE_BY_ID[dep].stage_order >= stage.stage_order:
                raise ValueError(
                    f"Dependency cycle/ordering violation: '{dep}' -> '{stage.stage_id}'."
                )
        seen.add(stage.stage_id)


def ordered_stage_ids() -> list[str]:
    return [s.stage_id for s in STAGE_DEFINITIONS]


def get_ready_stages(stage_statuses: Mapping[str, str]) -> list[StageDefinition]:
    """Return pending stages whose dependencies are all completed or skipped."""
    ready: list[StageDefinition] = []
    for stage in STAGE_DEFINITIONS:
        if stage_statuses.get(stage.stage_id) != "pending":
            continue
        if all(
            stage_statuses.get(dep) in ("completed", "skipped")
            for dep in stage.dependencies
        ):
            ready.append(stage)
    return ready


validate_dag()

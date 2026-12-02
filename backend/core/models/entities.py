"""
Core relational ORM models for RepoTask Forge (16 domain entities).
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
    inspect,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from core.models.base import (
    Base,
    BigIntPKType,
    JSONType,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    UUIDStrType,
    utcnow,
)


class User(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('admin', 'operator', 'viewer')", name="ck_users_role"),
    )

    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(32), default="viewer", nullable=False, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_login: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    projects: Mapped[list["Project"]] = relationship(
        back_populates="owner", cascade="all, delete-orphan"
    )
    generation_jobs: Mapped[list["GenerationJob"]] = relationship(back_populates="owner")
    artifacts: Mapped[list["Artifact"]] = relationship(back_populates="owner")
    audit_logs: Mapped[list["AuditLog"]] = relationship(back_populates="actor")
    pipelines: Mapped[list["PipelineModel"]] = relationship(back_populates="owner")


class Repository(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "repositories"

    slug: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    owner_name: Mapped[str] = mapped_column(String(64), nullable=False)
    repo_name: Mapped[str] = mapped_column(String(64), nullable=False)
    remote_url: Mapped[str] = mapped_column(String(256), unique=True, nullable=False)
    language: Mapped[str] = mapped_column(String(32), nullable=False)
    package_manager: Mapped[str] = mapped_column(String(64), nullable=False)
    test_runner: Mapped[str] = mapped_column(String(64), nullable=False)
    license_spdx: Mapped[str] = mapped_column(String(64), nullable=False)
    is_allowlisted: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    projects: Mapped[list["Project"]] = relationship(back_populates="repository")
    snapshots: Mapped[list["RepositorySnapshot"]] = relationship(
        back_populates="repository", cascade="all, delete-orphan"
    )


class Project(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "projects"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'archived')", name="ck_projects_status"),
        CheckConstraint("target_task_count >= 1 AND target_task_count <= 20", name="ck_projects_task_count"),
        UniqueConstraint("owner_id", "name", name="uq_projects_owner_name"),
        Index("ix_projects_owner_id", "owner_id"),
    )

    owner_id: Mapped[str] = mapped_column(
        UUIDStrType, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    repository_id: Mapped[str] = mapped_column(
        UUIDStrType, ForeignKey("repositories.id", ondelete="RESTRICT"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    target_task_count: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    config_overrides_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, default=dict, nullable=False
    )
    status: Mapped[str] = mapped_column(String(32), default="active", nullable=False)

    owner: Mapped["User"] = relationship(back_populates="projects")
    repository: Mapped["Repository"] = relationship(back_populates="projects")
    generation_jobs: Mapped[list["GenerationJob"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    artifacts: Mapped[list["Artifact"]] = relationship(back_populates="project")


class RepositorySnapshot(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "repository_snapshots"
    __table_args__ = (
        UniqueConstraint("repository_id", "commit_sha", name="uq_snapshot_repo_sha"),
        Index("ix_snapshots_repository_id", "repository_id"),
    )

    repository_id: Mapped[str] = mapped_column(
        UUIDStrType, ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    git_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    commit_sha: Mapped[str] = mapped_column(String(40), nullable=False)
    tag_object_sha: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    commit_timestamp: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    package_version: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    license_spdx: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    is_clean: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    repo_size_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    mirror_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    verification_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, default=dict, nullable=False
    )
    verified_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    repository: Mapped["Repository"] = relationship(back_populates="snapshots")
    mirror_artifact: Mapped[Optional["Artifact"]] = relationship(
        foreign_keys=[mirror_artifact_id]
    )
    baseline_verifications: Mapped[list["BaselineVerification"]] = relationship(
        back_populates="snapshot", cascade="all, delete-orphan"
    )
    generation_jobs: Mapped[list["GenerationJob"]] = relationship(back_populates="snapshot")


class BaselineVerification(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "baseline_verifications"
    __table_args__ = (
        CheckConstraint(
            "status IN ('passed', 'failed', 'errored', 'blocked')",
            name="ck_baseline_status",
        ),
        Index("ix_baseline_snapshot_id", "snapshot_id"),
    )

    snapshot_id: Mapped[str] = mapped_column(
        UUIDStrType, ForeignKey("repository_snapshots.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    install_cmd: Mapped[str] = mapped_column(String(256), nullable=False)
    test_cmd: Mapped[str] = mapped_column(String(256), nullable=False)
    total_collected: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    passed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    skipped: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    xfailed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    deselected: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    duration_sec: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    nodeids_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    report_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    failure_classification: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    failure_details: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    environment_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, default=dict, nullable=False
    )
    verified_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    snapshot: Mapped["RepositorySnapshot"] = relationship(back_populates="baseline_verifications")
    nodeids_artifact: Mapped[Optional["Artifact"]] = relationship(
        foreign_keys=[nodeids_artifact_id]
    )
    report_artifact: Mapped[Optional["Artifact"]] = relationship(
        foreign_keys=[report_artifact_id]
    )


class GenerationJob(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "generation_jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed', 'cancelled', 'interrupted')",
            name="ck_generation_jobs_status",
        ),
        Index("ix_generation_jobs_project_id", "project_id"),
        Index("ix_generation_jobs_owner_id", "owner_id"),
        Index("ix_generation_jobs_status", "status"),
    )

    project_id: Mapped[str] = mapped_column(
        UUIDStrType, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    snapshot_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("repository_snapshots.id", ondelete="RESTRICT"), nullable=True
    )
    owner_id: Mapped[str] = mapped_column(
        UUIDStrType, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(32), default="queued", nullable=False)
    celery_task_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    cancel_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    worker_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    lease_token: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    lease_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    recovery_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    config_snapshot_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, default=dict, nullable=False
    )
    llm_tokens_in: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    llm_tokens_out: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    llm_cost_usd: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    project: Mapped["Project"] = relationship(back_populates="generation_jobs")
    snapshot: Mapped[Optional["RepositorySnapshot"]] = relationship(back_populates="generation_jobs")
    owner: Mapped["User"] = relationship(back_populates="generation_jobs")
    stages: Mapped[list["PipelineStage"]] = relationship(
        back_populates="job", cascade="all, delete-orphan", order_by="PipelineStage.stage_order"
    )
    outbox_messages: Mapped[list["JobOutbox"]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )
    logs: Mapped[list["JobLog"]] = relationship(
        back_populates="job", cascade="all, delete-orphan", order_by="JobLog.id"
    )
    candidates: Mapped[list["FeatureCandidate"]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )
    harbor_tasks: Mapped[list["HarborTask"]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )
    artifacts: Mapped[list["Artifact"]] = relationship(back_populates="job")


class PipelineStage(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "pipeline_stages"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed', 'skipped', 'cancelled')",
            name="ck_pipeline_stages_status",
        ),
        UniqueConstraint("job_id", "stage_name", name="uq_stage_job_name"),
        Index("ix_pipeline_stages_job_id", "job_id"),
    )

    job_id: Mapped[str] = mapped_column(
        UUIDStrType, ForeignKey("generation_jobs.id", ondelete="CASCADE"), nullable=False
    )
    stage_name: Mapped[str] = mapped_column(String(64), nullable=False)
    stage_order: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_retries: Mapped[int] = mapped_column(Integer, default=2, nullable=False)
    worker_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    lease_token: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    lease_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    failure_classification: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    metrics_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    output_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    job: Mapped["GenerationJob"] = relationship(back_populates="stages")
    output_artifact: Mapped[Optional["Artifact"]] = relationship(
        foreign_keys=[output_artifact_id]
    )


class FeatureCandidate(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "feature_candidates"
    __table_args__ = (
        CheckConstraint(
            "task_type IN ('feature', 'behavior_change', 'bug_fix', 'refactor')",
            name="ck_feature_candidates_task_type",
        ),
        CheckConstraint(
            "novelty_status IN ('pending', 'verified_novel', 'rejected_existing_feature', "
            "'rejected_duplicate', 'rejected_bug_fix', 'rejected_refactor_only', "
            "'insufficient_evidence', 'needs_review', 'novel', 'duplicate', 'rejected_bugfix')",
            name="ck_feature_candidates_novelty",
        ),
        Index("ix_feature_candidates_job_id", "job_id"),
    )

    job_id: Mapped[str] = mapped_column(
        UUIDStrType, ForeignKey("generation_jobs.id", ondelete="CASCADE"), nullable=False
    )
    snapshot_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("repository_snapshots.id", ondelete="SET NULL"), nullable=True
    )
    candidate_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    target_subsystem: Mapped[str] = mapped_column(String(128), nullable=False)
    target_files_json: Mapped[list[str]] = mapped_column(JSONType, default=list, nullable=False)
    proposal_summary: Mapped[str] = mapped_column(Text, nullable=False)
    rationale: Mapped[str] = mapped_column(Text, default="", nullable=False)
    acceptance_criteria_outline_json: Mapped[list[str]] = mapped_column(
        JSONType, default=list, nullable=False
    )
    task_type: Mapped[str] = mapped_column(String(32), default="feature", nullable=False)
    novelty_status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    novelty_evidence_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, default=dict, nullable=False
    )
    verification_checks_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, default=dict, nullable=False
    )
    score_breakdown_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, default=dict, nullable=False
    )
    rank_score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    selected_for_generation: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    job: Mapped["GenerationJob"] = relationship(back_populates="candidates")
    specification: Mapped[Optional["FeatureSpecification"]] = relationship(
        back_populates="candidate", uselist=False, cascade="all, delete-orphan"
    )
    harbor_tasks: Mapped[list["HarborTask"]] = relationship(back_populates="candidate")


class FeatureSpecification(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "feature_specifications"
    __table_args__ = (
        CheckConstraint(
            "lint_status IN ('pending', 'passed', 'failed')",
            name="ck_feature_specs_lint_status",
        ),
        UniqueConstraint("candidate_id", "version", name="uq_spec_candidate_version"),
        Index("ix_feature_specs_candidate_id", "candidate_id"),
    )

    candidate_id: Mapped[str] = mapped_column(
        UUIDStrType, ForeignKey("feature_candidates.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    instruction_md_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    spec_json_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    leakage_check_passed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    lint_status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    lint_findings_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONType, default=list, nullable=False
    )
    clarity_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    clarity_breakdown_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, default=dict, nullable=False
    )
    repair_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    immutable_locked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    content_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    candidate: Mapped["FeatureCandidate"] = relationship(back_populates="specification")
    instruction_artifact: Mapped[Optional["Artifact"]] = relationship(
        foreign_keys=[instruction_md_artifact_id]
    )
    spec_json_artifact: Mapped[Optional["Artifact"]] = relationship(
        foreign_keys=[spec_json_artifact_id]
    )
    reference_patches: Mapped[list["ReferencePatch"]] = relationship(
        back_populates="specification", cascade="all, delete-orphan"
    )


@event.listens_for(FeatureSpecification, "before_update")
def _prevent_locked_spec_mutation(mapper, connection, target) -> None:  # type: ignore[no-untyped-def]
    state = inspect(target)
    hist = state.attrs.immutable_locked.history
    was_locked = bool(hist.deleted[0]) if hist.deleted else bool(target.immutable_locked and not hist.added)
    if was_locked:
        raise ValueError(
            f"FeatureSpecification '{target.id}' (v{target.version}) is immutable_locked and cannot be modified."
        )


class ReferencePatch(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "reference_patches"
    __table_args__ = (
        UniqueConstraint("spec_id", "version", name="uq_patch_spec_version"),
        Index("ix_reference_patches_spec_id", "spec_id"),
        Index("ix_reference_patches_verification_status", "verification_status"),
    )

    spec_id: Mapped[str] = mapped_column(
        UUIDStrType, ForeignKey("feature_specifications.id", ondelete="CASCADE"), nullable=False
    )
    snapshot_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("repository_snapshots.id", ondelete="SET NULL"), nullable=True
    )
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    base_commit: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    plan_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    patch_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    solve_sh_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    patch_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    files_changed_json: Mapped[list[str]] = mapped_column(JSONType, default=list, nullable=False)
    lines_added: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    lines_removed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    git_apply_clean: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    sast_passed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    verification_status: Mapped[str] = mapped_column(
        String(32), default="pending", nullable=False
    )
    verification_report_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, default=dict, nullable=False
    )
    repair_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    provider: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    model: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    llm_cost_usd: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    specification: Mapped["FeatureSpecification"] = relationship(back_populates="reference_patches")
    plan_artifact: Mapped[Optional["Artifact"]] = relationship(
        foreign_keys=[plan_artifact_id]
    )
    patch_artifact: Mapped[Optional["Artifact"]] = relationship(
        foreign_keys=[patch_artifact_id]
    )
    solve_sh_artifact: Mapped[Optional["Artifact"]] = relationship(
        foreign_keys=[solve_sh_artifact_id]
    )
    test_suites: Mapped[list["TestSuite"]] = relationship(
        back_populates="reference_patch", cascade="all, delete-orphan"
    )


class TestSuite(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "test_suites"
    __table_args__ = (
        UniqueConstraint("patch_id", "version", name="uq_testsuite_patch_version"),
        Index("ix_test_suites_patch_id", "patch_id"),
        Index("ix_test_suites_diff_status", "differential_status"),
    )

    patch_id: Mapped[str] = mapped_column(
        UUIDStrType, ForeignKey("reference_patches.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    fail_to_pass_json: Mapped[list[str]] = mapped_column(JSONType, default=list, nullable=False)
    pass_to_pass_json: Mapped[list[str]] = mapped_column(JSONType, default=list, nullable=False)
    test_files_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    test_sh_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    test_suite_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    offline_policy_passed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    differential_status: Mapped[str] = mapped_column(
        String(32), default="pending", nullable=False
    )
    criteria_mapping_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, default=dict, nullable=False
    )
    baseline_execution_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, default=dict, nullable=False
    )
    patched_execution_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, default=dict, nullable=False
    )
    selection_report_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, default=dict, nullable=False
    )
    provider: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    model: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)

    reference_patch: Mapped["ReferencePatch"] = relationship(back_populates="test_suites")
    test_files_artifact: Mapped[Optional["Artifact"]] = relationship(
        foreign_keys=[test_files_artifact_id]
    )
    test_sh_artifact: Mapped[Optional["Artifact"]] = relationship(
        foreign_keys=[test_sh_artifact_id]
    )
    harbor_tasks: Mapped[list["HarborTask"]] = relationship(back_populates="test_suite")


class HarborTask(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "harbor_tasks"
    __table_args__ = (
        UniqueConstraint("job_id", "task_slug", "task_version", name="uq_harbor_task_version"),
        Index("ix_harbor_tasks_job_id", "job_id"),
        Index("ix_harbor_tasks_status", "status"),
    )

    job_id: Mapped[str] = mapped_column(
        UUIDStrType, ForeignKey("generation_jobs.id", ondelete="CASCADE"), nullable=False
    )
    candidate_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("feature_candidates.id", ondelete="SET NULL"), nullable=True
    )
    test_suite_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("test_suites.id", ondelete="SET NULL"), nullable=True
    )
    task_slug: Mapped[str] = mapped_column(String(128), nullable=False)
    task_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    base_commit: Mapped[str] = mapped_column(String(40), nullable=False)
    harbor_schema_version: Mapped[str] = mapped_column(String(16), default="1.4", nullable=False)
    harbor_version: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    package_dir: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    lint_passed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    lint_report_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    manifest_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    package_checksum_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    package_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    is_final_selected: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    job: Mapped["GenerationJob"] = relationship(back_populates="harbor_tasks")
    candidate: Mapped[Optional["FeatureCandidate"]] = relationship(back_populates="harbor_tasks")
    test_suite: Mapped[Optional["TestSuite"]] = relationship(back_populates="harbor_tasks")
    package_artifact: Mapped[Optional["Artifact"]] = relationship(
        foreign_keys=[package_artifact_id]
    )
    validation_runs: Mapped[list["ValidationRun"]] = relationship(
        back_populates="harbor_task", cascade="all, delete-orphan"
    )
    quality_report: Mapped[Optional["QualityReport"]] = relationship(
        back_populates="harbor_task", uselist=False, cascade="all, delete-orphan"
    )


class ValidationRun(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "validation_runs"
    __table_args__ = (
        CheckConstraint("mode IN ('nop', 'oracle', 'mutation')", name="ck_validation_mode"),
        CheckConstraint("status IN ('passed', 'failed', 'crashed')", name="ck_validation_status"),
        Index("ix_validation_runs_task_id", "harbor_task_id"),
        Index("ix_validation_runs_job_id", "job_id"),
    )

    harbor_task_id: Mapped[str] = mapped_column(
        UUIDStrType, ForeignKey("harbor_tasks.id", ondelete="CASCADE"), nullable=False
    )
    job_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("generation_jobs.id", ondelete="CASCADE"), nullable=True
    )
    mode: Mapped[str] = mapped_column(String(32), nullable=False)
    harbor_version: Mapped[str] = mapped_column(String(32), nullable=False)
    harbor_run_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    harbor_trial_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    attempt_number: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    cli_command: Mapped[str] = mapped_column(String(512), nullable=False)
    exit_code: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    reward: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    exception_type: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    cleanup_status: Mapped[str] = mapped_column(
        String(32), default="CLEANUP_PENDING", nullable=False
    )
    container_ids_json: Mapped[list[str]] = mapped_column(
        JSONType, default=list, nullable=False
    )
    output_dir: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    duration_sec: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    result_json_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    stdout_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    stderr_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    test_stdout_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    validation_metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, default=dict, nullable=False
    )
    executed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    harbor_task: Mapped["HarborTask"] = relationship(back_populates="validation_runs")
    result_json_artifact: Mapped[Optional["Artifact"]] = relationship(
        foreign_keys=[result_json_artifact_id]
    )
    stdout_artifact: Mapped[Optional["Artifact"]] = relationship(
        foreign_keys=[stdout_artifact_id]
    )
    stderr_artifact: Mapped[Optional["Artifact"]] = relationship(
        foreign_keys=[stderr_artifact_id]
    )
    test_stdout_artifact: Mapped[Optional["Artifact"]] = relationship(
        foreign_keys=[test_stdout_artifact_id]
    )


class QualityReport(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "quality_reports"
    __table_args__ = (
        CheckConstraint("verdict IN ('accepted', 'rejected')", name="ck_quality_verdict"),
        CheckConstraint(
            "selection_status IN ('pending', 'selected', 'rejected_quality', 'rejected_diversity')",
            name="ck_quality_selection_status",
        ),
        Index("ix_quality_reports_job_id", "job_id"),
    )

    harbor_task_id: Mapped[str] = mapped_column(
        UUIDStrType,
        ForeignKey("harbor_tasks.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    job_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("generation_jobs.id", ondelete="CASCADE"), nullable=True
    )
    rubric_version: Mapped[str] = mapped_column(
        String(64), default="project-rubric-v1", nullable=False
    )
    mutation_threshold_version: Mapped[str] = mapped_column(
        String(64), default="project-calibrated-v1", nullable=False
    )
    mutation_threshold: Mapped[float] = mapped_column(Float, default=0.60, nullable=False)
    mutation_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    mutation_valid: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    mutation_killed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    mutation_survived: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    mutation_invalid: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    mutation_equivalent: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    mutation_timed_out: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    mutation_infra_error: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    mutation_unresolved: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    mutation_kill_rate: Mapped[Optional[float]] = mapped_column(Float, default=None, nullable=True)
    overall_score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    rubric_scores_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, default=dict, nullable=False
    )
    diversity_cluster_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    similarity_max: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    selection_status: Mapped[str] = mapped_column(
        String(32), default="pending", nullable=False
    )
    mutation_report_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    diversity_report_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    evidence_refs_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, default=dict, nullable=False
    )
    verdict: Mapped[str] = mapped_column(String(32), nullable=False)
    rationale: Mapped[str] = mapped_column(Text, default="", nullable=False)

    harbor_task: Mapped["HarborTask"] = relationship(back_populates="quality_report")
    mutation_report_artifact: Mapped[Optional["Artifact"]] = relationship(
        foreign_keys=[mutation_report_artifact_id]
    )
    diversity_report_artifact: Mapped[Optional["Artifact"]] = relationship(
        foreign_keys=[diversity_report_artifact_id]
    )


class Artifact(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "artifacts"
    __table_args__ = (
        CheckConstraint(
            "artifact_type IN ('repo_snapshot', 'repo_index', 'analysis_report', 'feature_spec', "
            "'impl_plan', 'reference_patch', 'solve_script', 'test_suite', 'test_manifest', "
            "'verifier_script', 'harbor_package', 'validation_log', "
            "'quality_report', 'evidence_bundle', 'pipeline_export', 'llm_raw_output', 'other')",
            name="ck_artifacts_type",
        ),
        CheckConstraint(
            "retention_policy IN ('retain', 'ephemeral', 'archived')",
            name="ck_artifacts_retention",
        ),
        Index("ix_artifacts_sha256", "sha256"),
        Index("ix_artifacts_owner_id", "owner_id"),
        Index("ix_artifacts_project_id", "project_id"),
        Index("ix_artifacts_job_id", "job_id"),
    )

    project_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    job_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType,
        ForeignKey("generation_jobs.id", ondelete="SET NULL", use_alter=True, name="fk_artifacts_job_id"),
        nullable=True,
    )
    owner_id: Mapped[str] = mapped_column(
        UUIDStrType, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    parent_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    artifact_type: Mapped[str] = mapped_column(String(64), nullable=False)
    logical_name: Mapped[str] = mapped_column(String(255), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(255), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    media_type: Mapped[str] = mapped_column(
        String(128), default="application/octet-stream", nullable=False
    )
    retention_policy: Mapped[str] = mapped_column(String(32), default="retain", nullable=False)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    project: Mapped[Optional["Project"]] = relationship(back_populates="artifacts")
    job: Mapped[Optional["GenerationJob"]] = relationship(back_populates="artifacts")
    owner: Mapped["User"] = relationship(back_populates="artifacts")
    parent_artifact: Mapped[Optional["Artifact"]] = relationship(remote_side="Artifact.id")


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (
        CheckConstraint("outcome IN ('success', 'denied', 'failure')", name="ck_audit_outcome"),
        Index("ix_audit_logs_actor_user_id", "actor_user_id"),
        Index("ix_audit_logs_action", "action"),
        Index("ix_audit_logs_created_at", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigIntPKType, primary_key=True, autoincrement=True)
    actor_user_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    action: Mapped[str] = mapped_column(String(128), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    outcome: Mapped[str] = mapped_column(String(32), default="success", nullable=False)
    request_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    ip_address: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    details_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    actor: Mapped[Optional["User"]] = relationship(back_populates="audit_logs")


class JobOutbox(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Transactional outbox ensuring reliable Celery/Redis job dispatch."""

    __tablename__ = "job_outbox"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'published', 'failed')",
            name="ck_job_outbox_status",
        ),
        UniqueConstraint("idempotency_key", name="uq_job_outbox_idempotency"),
        Index("ix_job_outbox_status_next", "status", "next_attempt_at"),
        Index("ix_job_outbox_job_id", "job_id"),
    )

    job_id: Mapped[str] = mapped_column(
        UUIDStrType, ForeignKey("generation_jobs.id", ondelete="CASCADE"), nullable=False
    )
    task_name: Mapped[str] = mapped_column(String(128), nullable=False)
    queue_name: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    celery_task_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    job: Mapped["GenerationJob"] = relationship(back_populates="outbox_messages")


class JobLog(Base):
    """Durable, secret-redacted operational log stream for GenerationJobs."""

    __tablename__ = "job_logs"
    __table_args__ = (
        Index("ix_job_logs_job_id", "job_id"),
    )

    id: Mapped[int] = mapped_column(BigIntPKType, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(
        UUIDStrType, ForeignKey("generation_jobs.id", ondelete="CASCADE"), nullable=False
    )
    stage_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    level: Mapped[str] = mapped_column(String(16), default="INFO", nullable=False)
    source: Mapped[str] = mapped_column(String(64), default="coordinator", nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    details_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    job: Mapped["GenerationJob"] = relationship(back_populates="logs")


class ExecutionRun(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Isolated Docker container execution record with verified security/resource telemetry."""

    __tablename__ = "execution_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'succeeded', 'failed', 'timed_out', 'cancelled', 'blocked', 'infrastructure_error')",
            name="ck_execution_runs_status",
        ),
        CheckConstraint(
            "cleanup_status IN ('pending', 'cleaned', 'orphan_cleaned', 'cleanup_failed')",
            name="ck_execution_runs_cleanup",
        ),
        Index("ix_execution_runs_job_id", "job_id"),
        Index("ix_execution_runs_snapshot_id", "snapshot_id"),
        Index("ix_execution_runs_status", "status"),
    )

    job_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("generation_jobs.id", ondelete="SET NULL"), nullable=True
    )
    snapshot_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("repository_snapshots.id", ondelete="SET NULL"), nullable=True
    )
    owner_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    container_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    image_ref: Mapped[str] = mapped_column(String(256), nullable=False)
    profile_name: Mapped[str] = mapped_column(String(64), nullable=False)
    command_json: Mapped[list[str]] = mapped_column(JSONType, default=list, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="running", nullable=False)
    failure_classification: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    exit_code: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    timed_out: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    cleanup_status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    resource_profile_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, default=dict, nullable=False
    )
    environment_metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, default=dict, nullable=False
    )
    stdout_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    stderr_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_sec: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)


class RepositoryIndex(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Snapshot-pinned repository static AST + doc + test-map + hybrid index metadata."""

    __tablename__ = "repository_indexes"
    __table_args__ = (
        CheckConstraint(
            "status IN ('building', 'ready', 'incomplete', 'failed')",
            name="ck_repo_indexes_status",
        ),
        UniqueConstraint(
            "snapshot_id",
            "parser_version",
            "chunking_version",
            name="uq_repo_index_snapshot_versions",
        ),
        Index("ix_repo_indexes_snapshot_id", "snapshot_id"),
    )

    snapshot_id: Mapped[str] = mapped_column(
        UUIDStrType, ForeignKey("repository_snapshots.id", ondelete="CASCADE"), nullable=False
    )
    parser_version: Mapped[str] = mapped_column(String(32), nullable=False)
    chunking_version: Mapped[str] = mapped_column(String(32), nullable=False)
    embedding_provider: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    embedding_model: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    embedding_dimensions: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    embedding_complete: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="building", nullable=False)
    file_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    symbol_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    doc_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    chunk_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    test_mapping_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    supported_languages_json: Mapped[list[str]] = mapped_column(
        JSONType, default=list, nullable=False
    )
    unsupported_files_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONType, default=list, nullable=False
    )
    subsystems_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONType, default=list, nullable=False
    )
    index_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    checksum_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    snapshot: Mapped["RepositorySnapshot"] = relationship()
    index_artifact: Mapped[Optional["Artifact"]] = relationship(
        foreign_keys=[index_artifact_id]
    )


class LLMCallLog(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Per-call LLM Gateway telemetry, token accounting, cost, and repair ledger."""

    __tablename__ = "llm_call_logs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('success', 'repaired', 'failed', 'budget_exceeded', 'rate_limited')",
            name="ck_llm_call_logs_status",
        ),
        CheckConstraint(
            "token_source IN ('provider_reported', 'locally_estimated', 'unavailable')",
            name="ck_llm_call_logs_token_source",
        ),
        CheckConstraint(
            "cost_status IN ('computed', 'unavailable')",
            name="ck_llm_call_logs_cost_status",
        ),
        Index("ix_llm_call_logs_job_id", "job_id"),
        Index("ix_llm_call_logs_provider_model", "provider", "model"),
    )

    job_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("generation_jobs.id", ondelete="SET NULL"), nullable=True
    )
    project_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    stage_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    operation: Mapped[str] = mapped_column(String(64), default="chat", nullable=False)
    prompt_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    prompt_version: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="success", nullable=False)
    tokens_in: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    tokens_out: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    token_source: Mapped[str] = mapped_column(String(32), default="unavailable", nullable=False)
    estimated_cost_usd: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    cost_status: Mapped[str] = mapped_column(String(32), default="unavailable", nullable=False)
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    repair_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_classification: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    raw_payload_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )

    job: Mapped[Optional["GenerationJob"]] = relationship()
    project: Mapped[Optional["Project"]] = relationship()
    raw_payload_artifact: Mapped[Optional["Artifact"]] = relationship(
        foreign_keys=[raw_payload_artifact_id]
    )


class JobEvent(Base):
    """Durable, ordered SSE event history backing Redis Pub/Sub and Last-Event-ID replay."""

    __tablename__ = "job_events"
    __table_args__ = (
        Index("ix_job_events_job_id_id", "job_id", "id"),
    )

    id: Mapped[int] = mapped_column(BigIntPKType, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    job_id: Mapped[str] = mapped_column(
        UUIDStrType, ForeignKey("generation_jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    stage_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class EvidenceBundle(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Immutable versioned Phase 16 evidence export bundle for a validated GenerationJob."""

    __tablename__ = "evidence_bundles"
    __table_args__ = (
        CheckConstraint(
            "status IN ('final', 'incomplete_diagnostic', 'blocked')",
            name="ck_evidence_bundles_status",
        ),
        UniqueConstraint("job_id", "version", name="uq_evidence_bundle_job_version"),
        Index("ix_evidence_bundles_job_id", "job_id"),
    )

    job_id: Mapped[str] = mapped_column(
        UUIDStrType, ForeignKey("generation_jobs.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    export_profile: Mapped[str] = mapped_column(String(32), default="reviewer", nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(16), default="1.0", nullable=False)
    exporter_version: Mapped[str] = mapped_column(String(32), default="1.0.0", nullable=False)
    base_commit: Mapped[str] = mapped_column(String(40), nullable=False)
    selected_task_ids_json: Mapped[list[str]] = mapped_column(
        JSONType, default=list, nullable=False
    )
    bundle_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    job_evidence_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    validation_report_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    manifest_artifact_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    secret_scan_report_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, default=dict, nullable=False
    )
    archive_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    archive_size_bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

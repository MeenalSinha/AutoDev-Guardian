"""Initial RepoTask Forge schema (16 core entities + legacy pipeline tables).

Revision ID: 0001_initial_repotask_schema
Revises:
Create Date: 2026-12-01
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial_repotask_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID_TYPE = sa.Uuid(as_uuid=False)
JSON_TYPE = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
BIGINT_PK_TYPE = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    # 1. users
    op.create_table(
        "users",
        sa.Column("id", UUID_TYPE, primary_key=True, nullable=False),
        sa.Column("username", sa.String(length=64), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("hashed_password", sa.String(length=255), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False, server_default="viewer"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_login", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("role IN ('admin', 'operator', 'viewer')", name="ck_users_role"),
        sa.UniqueConstraint("username", name="uq_users_username"),
        sa.UniqueConstraint("email", name="uq_users_email"),
    )
    op.create_index("ix_users_username", "users", ["username"], unique=True)
    op.create_index("ix_users_email", "users", ["email"], unique=True)
    op.create_index("ix_users_role", "users", ["role"])

    # 2. repositories
    op.create_table(
        "repositories",
        sa.Column("id", UUID_TYPE, primary_key=True, nullable=False),
        sa.Column("slug", sa.String(length=128), nullable=False),
        sa.Column("owner_name", sa.String(length=64), nullable=False),
        sa.Column("repo_name", sa.String(length=64), nullable=False),
        sa.Column("remote_url", sa.String(length=256), nullable=False),
        sa.Column("language", sa.String(length=32), nullable=False),
        sa.Column("package_manager", sa.String(length=64), nullable=False),
        sa.Column("test_runner", sa.String(length=64), nullable=False),
        sa.Column("license_spdx", sa.String(length=64), nullable=False),
        sa.Column("is_allowlisted", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("slug", name="uq_repositories_slug"),
        sa.UniqueConstraint("remote_url", name="uq_repositories_remote_url"),
    )
    op.create_index("ix_repositories_slug", "repositories", ["slug"], unique=True)

    # 3. projects
    op.create_table(
        "projects",
        sa.Column("id", UUID_TYPE, primary_key=True, nullable=False),
        sa.Column("owner_id", UUID_TYPE, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("repository_id", UUID_TYPE, sa.ForeignKey("repositories.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("target_task_count", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("config_overrides_json", JSON_TYPE, nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('active', 'archived')", name="ck_projects_status"),
        sa.CheckConstraint("target_task_count >= 1 AND target_task_count <= 20", name="ck_projects_task_count"),
        sa.UniqueConstraint("owner_id", "name", name="uq_projects_owner_name"),
    )
    op.create_index("ix_projects_owner_id", "projects", ["owner_id"])

    # 4. artifacts (job_id FK added after generation_jobs on PostgreSQL to avoid cycle)
    op.create_table(
        "artifacts",
        sa.Column("id", UUID_TYPE, primary_key=True, nullable=False),
        sa.Column("project_id", UUID_TYPE, sa.ForeignKey("projects.id", ondelete="SET NULL"), nullable=True),
        sa.Column("job_id", UUID_TYPE, nullable=True),
        sa.Column("owner_id", UUID_TYPE, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("parent_artifact_id", UUID_TYPE, sa.ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True),
        sa.Column("artifact_type", sa.String(length=64), nullable=False),
        sa.Column("logical_name", sa.String(length=255), nullable=False),
        sa.Column("storage_key", sa.String(length=255), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("media_type", sa.String(length=128), nullable=False, server_default="application/octet-stream"),
        sa.Column("retention_policy", sa.String(length=32), nullable=False, server_default="retain"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "artifact_type IN ('repo_snapshot', 'analysis_report', 'feature_spec', "
            "'reference_patch', 'test_suite', 'harbor_package', 'validation_log', "
            "'quality_report', 'evidence_bundle', 'pipeline_export', 'other')",
            name="ck_artifacts_type",
        ),
        sa.CheckConstraint(
            "retention_policy IN ('retain', 'ephemeral', 'archived')",
            name="ck_artifacts_retention",
        ),
    )
    op.create_index("ix_artifacts_sha256", "artifacts", ["sha256"])
    op.create_index("ix_artifacts_owner_id", "artifacts", ["owner_id"])
    op.create_index("ix_artifacts_project_id", "artifacts", ["project_id"])
    op.create_index("ix_artifacts_job_id", "artifacts", ["job_id"])

    # 5. repository_snapshots
    op.create_table(
        "repository_snapshots",
        sa.Column("id", UUID_TYPE, primary_key=True, nullable=False),
        sa.Column("repository_id", UUID_TYPE, sa.ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False),
        sa.Column("git_ref", sa.String(length=128), nullable=False),
        sa.Column("commit_sha", sa.String(length=40), nullable=False),
        sa.Column("is_clean", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("repo_size_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("mirror_artifact_id", UUID_TYPE, sa.ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("repository_id", "commit_sha", name="uq_snapshot_repo_sha"),
    )
    op.create_index("ix_snapshots_repository_id", "repository_snapshots", ["repository_id"])

    # 6. baseline_verifications
    op.create_table(
        "baseline_verifications",
        sa.Column("id", UUID_TYPE, primary_key=True, nullable=False),
        sa.Column("snapshot_id", UUID_TYPE, sa.ForeignKey("repository_snapshots.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("install_cmd", sa.String(length=256), nullable=False),
        sa.Column("test_cmd", sa.String(length=256), nullable=False),
        sa.Column("total_collected", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("passed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("skipped", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("xfailed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("duration_sec", sa.Float(), nullable=False, server_default="0"),
        sa.Column("nodeids_artifact_id", UUID_TYPE, sa.ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True),
        sa.Column("environment_json", JSON_TYPE, nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('passed', 'failed', 'errored')", name="ck_baseline_status"),
    )
    op.create_index("ix_baseline_snapshot_id", "baseline_verifications", ["snapshot_id"])

    # 7. generation_jobs
    op.create_table(
        "generation_jobs",
        sa.Column("id", UUID_TYPE, primary_key=True, nullable=False),
        sa.Column("project_id", UUID_TYPE, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("snapshot_id", UUID_TYPE, sa.ForeignKey("repository_snapshots.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("owner_id", UUID_TYPE, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="queued"),
        sa.Column("celery_task_id", sa.String(length=128), nullable=True),
        sa.Column("config_snapshot_json", JSON_TYPE, nullable=False),
        sa.Column("llm_tokens_in", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("llm_tokens_out", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("llm_cost_usd", sa.Float(), nullable=False, server_default="0"),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed', 'cancelled', 'interrupted')",
            name="ck_generation_jobs_status",
        ),
    )
    op.create_index("ix_generation_jobs_project_id", "generation_jobs", ["project_id"])
    op.create_index("ix_generation_jobs_owner_id", "generation_jobs", ["owner_id"])
    op.create_index("ix_generation_jobs_status", "generation_jobs", ["status"])

    if is_pg:
        op.create_foreign_key(
            "fk_artifacts_job_id",
            "artifacts",
            "generation_jobs",
            ["job_id"],
            ["id"],
            ondelete="SET NULL",
        )

    # 8. pipeline_stages
    op.create_table(
        "pipeline_stages",
        sa.Column("id", UUID_TYPE, primary_key=True, nullable=False),
        sa.Column("job_id", UUID_TYPE, sa.ForeignKey("generation_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("stage_name", sa.String(length=64), nullable=False),
        sa.Column("stage_order", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("metrics_json", JSON_TYPE, nullable=False),
        sa.Column("output_artifact_id", UUID_TYPE, sa.ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed', 'skipped', 'cancelled')",
            name="ck_pipeline_stages_status",
        ),
        sa.UniqueConstraint("job_id", "stage_name", name="uq_stage_job_name"),
    )
    op.create_index("ix_pipeline_stages_job_id", "pipeline_stages", ["job_id"])

    # 9. feature_candidates
    op.create_table(
        "feature_candidates",
        sa.Column("id", UUID_TYPE, primary_key=True, nullable=False),
        sa.Column("job_id", UUID_TYPE, sa.ForeignKey("generation_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("target_subsystem", sa.String(length=128), nullable=False),
        sa.Column("target_files_json", JSON_TYPE, nullable=False),
        sa.Column("proposal_summary", sa.Text(), nullable=False),
        sa.Column("task_type", sa.String(length=32), nullable=False, server_default="feature"),
        sa.Column("novelty_status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("novelty_evidence_json", JSON_TYPE, nullable=False),
        sa.Column("rank_score", sa.Float(), nullable=False, server_default="0"),
        sa.Column("selected_for_generation", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("task_type IN ('feature', 'behavior_change')", name="ck_feature_candidates_task_type"),
        sa.CheckConstraint(
            "novelty_status IN ('pending', 'novel', 'duplicate', 'rejected_bugfix')",
            name="ck_feature_candidates_novelty",
        ),
    )
    op.create_index("ix_feature_candidates_job_id", "feature_candidates", ["job_id"])

    # 10. feature_specifications
    op.create_table(
        "feature_specifications",
        sa.Column("id", UUID_TYPE, primary_key=True, nullable=False),
        sa.Column("candidate_id", UUID_TYPE, sa.ForeignKey("feature_candidates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("instruction_md_artifact_id", UUID_TYPE, sa.ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True),
        sa.Column("leakage_check_passed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("clarity_score", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("candidate_id", "version", name="uq_spec_candidate_version"),
    )
    op.create_index("ix_feature_specs_candidate_id", "feature_specifications", ["candidate_id"])

    # 11. reference_patches
    op.create_table(
        "reference_patches",
        sa.Column("id", UUID_TYPE, primary_key=True, nullable=False),
        sa.Column("spec_id", UUID_TYPE, sa.ForeignKey("feature_specifications.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("patch_artifact_id", UUID_TYPE, sa.ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True),
        sa.Column("files_changed_json", JSON_TYPE, nullable=False),
        sa.Column("lines_added", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("lines_removed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("git_apply_clean", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("sast_passed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("spec_id", "version", name="uq_patch_spec_version"),
    )
    op.create_index("ix_reference_patches_spec_id", "reference_patches", ["spec_id"])

    # 12. test_suites
    op.create_table(
        "test_suites",
        sa.Column("id", UUID_TYPE, primary_key=True, nullable=False),
        sa.Column("patch_id", UUID_TYPE, sa.ForeignKey("reference_patches.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("fail_to_pass_json", JSON_TYPE, nullable=False),
        sa.Column("pass_to_pass_json", JSON_TYPE, nullable=False),
        sa.Column("test_files_artifact_id", UUID_TYPE, sa.ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True),
        sa.Column("offline_policy_passed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("patch_id", "version", name="uq_testsuite_patch_version"),
    )
    op.create_index("ix_test_suites_patch_id", "test_suites", ["patch_id"])

    # 13. harbor_tasks
    op.create_table(
        "harbor_tasks",
        sa.Column("id", UUID_TYPE, primary_key=True, nullable=False),
        sa.Column("job_id", UUID_TYPE, sa.ForeignKey("generation_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("candidate_id", UUID_TYPE, sa.ForeignKey("feature_candidates.id", ondelete="SET NULL"), nullable=True),
        sa.Column("test_suite_id", UUID_TYPE, sa.ForeignKey("test_suites.id", ondelete="SET NULL"), nullable=True),
        sa.Column("task_slug", sa.String(length=128), nullable=False),
        sa.Column("task_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("base_commit", sa.String(length=40), nullable=False),
        sa.Column("harbor_schema_version", sa.String(length=16), nullable=False, server_default="1.4"),
        sa.Column("lint_passed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("package_checksum_sha256", sa.String(length=64), nullable=True),
        sa.Column("package_artifact_id", UUID_TYPE, sa.ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True),
        sa.Column("is_final_selected", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("job_id", "task_slug", "task_version", name="uq_harbor_task_version"),
    )
    op.create_index("ix_harbor_tasks_job_id", "harbor_tasks", ["job_id"])

    # 14. validation_runs
    op.create_table(
        "validation_runs",
        sa.Column("id", UUID_TYPE, primary_key=True, nullable=False),
        sa.Column("harbor_task_id", UUID_TYPE, sa.ForeignKey("harbor_tasks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("mode", sa.String(length=32), nullable=False),
        sa.Column("harbor_version", sa.String(length=32), nullable=False),
        sa.Column("cli_command", sa.String(length=512), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("reward", sa.Float(), nullable=True),
        sa.Column("exception_type", sa.String(length=128), nullable=True),
        sa.Column("duration_sec", sa.Float(), nullable=False, server_default="0"),
        sa.Column("result_json_artifact_id", UUID_TYPE, sa.ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True),
        sa.Column("stdout_artifact_id", UUID_TYPE, sa.ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("mode IN ('nop', 'oracle', 'mutation')", name="ck_validation_mode"),
        sa.CheckConstraint("status IN ('passed', 'failed', 'crashed')", name="ck_validation_status"),
    )
    op.create_index("ix_validation_runs_task_id", "validation_runs", ["harbor_task_id"])

    # 15. quality_reports
    op.create_table(
        "quality_reports",
        sa.Column("id", UUID_TYPE, primary_key=True, nullable=False),
        sa.Column("harbor_task_id", UUID_TYPE, sa.ForeignKey("harbor_tasks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("mutation_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("mutation_killed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("mutation_kill_rate", sa.Float(), nullable=False, server_default="0"),
        sa.Column("rubric_scores_json", JSON_TYPE, nullable=False),
        sa.Column("diversity_cluster_id", sa.String(length=64), nullable=True),
        sa.Column("similarity_max", sa.Float(), nullable=True),
        sa.Column("verdict", sa.String(length=32), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("verdict IN ('accepted', 'rejected')", name="ck_quality_verdict"),
        sa.UniqueConstraint("harbor_task_id", name="uq_quality_reports_harbor_task_id"),
    )

    # 16. audit_logs
    op.create_table(
        "audit_logs",
        sa.Column("id", BIGINT_PK_TYPE, primary_key=True, autoincrement=True, nullable=False),
        sa.Column("actor_user_id", UUID_TYPE, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("action", sa.String(length=128), nullable=False),
        sa.Column("resource_type", sa.String(length=64), nullable=False),
        sa.Column("resource_id", sa.String(length=128), nullable=True),
        sa.Column("outcome", sa.String(length=32), nullable=False, server_default="success"),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("ip_address", sa.String(length=64), nullable=True),
        sa.Column("details_json", JSON_TYPE, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("outcome IN ('success', 'denied', 'failure')", name="ck_audit_outcome"),
    )
    op.create_index("ix_audit_logs_actor_user_id", "audit_logs", ["actor_user_id"])
    op.create_index("ix_audit_logs_action", "audit_logs", ["action"])
    op.create_index("ix_audit_logs_created_at", "audit_logs", ["created_at"])

    # Legacy compatibility tables
    op.create_table(
        "pipelines",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("feature_request", sa.Text(), nullable=False),
        sa.Column("gitlab_issue_id", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="initializing"),
        sa.Column("stages_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("artifacts_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("running_agent", sa.String(length=64), nullable=True),
        sa.Column("owner_id", UUID_TYPE, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_pipelines_status", "pipelines", ["status"])
    op.create_index("ix_pipelines_created_at", "pipelines", ["created_at"])
    op.create_index("ix_pipelines_owner_id", "pipelines", ["owner_id"])

    op.create_table(
        "pipeline_logs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
        sa.Column("pipeline_id", sa.String(length=36), sa.ForeignKey("pipelines.id", ondelete="CASCADE"), nullable=False),
        sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("agent", sa.String(length=64), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("level", sa.String(length=16), nullable=False, server_default="info"),
    )
    op.create_index("ix_pipeline_logs_pipeline_id", "pipeline_logs", ["pipeline_id"])

    op.create_table(
        "research_sessions",
        sa.Column("id", sa.String(length=64), primary_key=True, nullable=False),
        sa.Column("pipeline_id", sa.String(length=36), sa.ForeignKey("pipelines.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="running"),
        sa.Column("baseline_ms", sa.Float(), nullable=True),
        sa.Column("best_ms", sa.Float(), nullable=True),
        sa.Column("best_iteration", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("iterations_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_research_sessions_pipeline_id", "research_sessions", ["pipeline_id"])


def downgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    op.drop_table("research_sessions")
    op.drop_table("pipeline_logs")
    op.drop_table("pipelines")
    op.drop_table("audit_logs")
    op.drop_table("quality_reports")
    op.drop_table("validation_runs")
    op.drop_table("harbor_tasks")
    op.drop_table("test_suites")
    op.drop_table("reference_patches")
    op.drop_table("feature_specifications")
    op.drop_table("feature_candidates")
    op.drop_table("pipeline_stages")

    if is_pg:
        op.drop_constraint("fk_artifacts_job_id", "artifacts", type_="foreignkey")

    op.drop_table("generation_jobs")
    op.drop_table("baseline_verifications")
    op.drop_table("repository_snapshots")
    op.drop_table("artifacts")
    op.drop_table("projects")
    op.drop_table("repositories")
    op.drop_table("users")

"""Phases 4-6 orchestration, outbox, logs, baseline telemetry, and execution_runs.

Revision ID: 0002_phases_4_6_runner
Revises: 0001_initial_repotask_schema
Create Date: 2026-12-01
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_phases_4_6_runner"
down_revision: Union[str, None] = "0001_initial_repotask_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID_TYPE = sa.Uuid(as_uuid=False)
JSON_TYPE = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
BIGINT_PK_TYPE = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    # 1. repository_snapshots Phase 5 metadata columns
    op.add_column("repository_snapshots", sa.Column("tag_object_sha", sa.String(length=40), nullable=True))
    op.add_column("repository_snapshots", sa.Column("commit_timestamp", sa.DateTime(timezone=True), nullable=True))
    op.add_column("repository_snapshots", sa.Column("package_version", sa.String(length=64), nullable=True))
    op.add_column("repository_snapshots", sa.Column("license_spdx", sa.String(length=64), nullable=True))
    op.add_column(
        "repository_snapshots",
        sa.Column("verification_json", JSON_TYPE, nullable=False, server_default=sa.text("'{}'")),
    )

    # 2. baseline_verifications Phase 5/6 telemetry columns & expanded status check
    with op.batch_alter_table("baseline_verifications") as batch_op:
        batch_op.drop_constraint("ck_baseline_status", type_="check")
        batch_op.add_column(
            sa.Column("deselected", sa.Integer(), nullable=False, server_default="0")
        )
        batch_op.add_column(
            sa.Column("report_artifact_id", UUID_TYPE, nullable=True)
        )
        batch_op.add_column(
            sa.Column("failure_classification", sa.String(length=64), nullable=True)
        )
        batch_op.add_column(
            sa.Column("failure_details", sa.Text(), nullable=True)
        )
        batch_op.create_foreign_key(
            "fk_baseline_report_artifact",
            "artifacts",
            ["report_artifact_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_check_constraint(
            "ck_baseline_status",
            "status IN ('passed', 'failed', 'errored', 'blocked')",
        )

    # 3. generation_jobs Phase 4 lease & durable cancellation columns
    op.add_column(
        "generation_jobs",
        sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("generation_jobs", sa.Column("cancel_reason", sa.Text(), nullable=True))
    op.add_column("generation_jobs", sa.Column("worker_id", sa.String(length=128), nullable=True))
    op.add_column("generation_jobs", sa.Column("lease_token", sa.String(length=64), nullable=True))
    op.add_column(
        "generation_jobs",
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "generation_jobs",
        sa.Column("recovery_count", sa.Integer(), nullable=False, server_default="0"),
    )

    # 4. pipeline_stages Phase 4 lease, retry & failure taxonomy columns
    op.add_column(
        "pipeline_stages",
        sa.Column("max_retries", sa.Integer(), nullable=False, server_default="2"),
    )
    op.add_column("pipeline_stages", sa.Column("worker_id", sa.String(length=128), nullable=True))
    op.add_column("pipeline_stages", sa.Column("lease_token", sa.String(length=64), nullable=True))
    op.add_column(
        "pipeline_stages",
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "pipeline_stages",
        sa.Column("failure_classification", sa.String(length=64), nullable=True),
    )

    # 5. job_outbox
    op.create_table(
        "job_outbox",
        sa.Column("id", UUID_TYPE, primary_key=True, nullable=False),
        sa.Column(
            "job_id",
            UUID_TYPE,
            sa.ForeignKey("generation_jobs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("task_name", sa.String(length=128), nullable=False),
        sa.Column("queue_name", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("payload_json", JSON_TYPE, nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("celery_task_id", sa.String(length=128), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('pending', 'published', 'failed')", name="ck_job_outbox_status"),
        sa.UniqueConstraint("idempotency_key", name="uq_job_outbox_idempotency"),
    )
    op.create_index("ix_job_outbox_status_next", "job_outbox", ["status", "next_attempt_at"])
    op.create_index("ix_job_outbox_job_id", "job_outbox", ["job_id"])

    # 6. job_logs
    op.create_table(
        "job_logs",
        sa.Column(
            "id",
            sa.BigInteger() if is_pg else BIGINT_PK_TYPE,
            primary_key=True,
            autoincrement=True,
        ),
        sa.Column(
            "job_id",
            UUID_TYPE,
            sa.ForeignKey("generation_jobs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("stage_name", sa.String(length=64), nullable=True),
        sa.Column("level", sa.String(length=16), nullable=False, server_default="INFO"),
        sa.Column("source", sa.String(length=64), nullable=False, server_default="coordinator"),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("details_json", JSON_TYPE, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_job_logs_job_id", "job_logs", ["job_id"])

    # 7. execution_runs
    op.create_table(
        "execution_runs",
        sa.Column("id", UUID_TYPE, primary_key=True, nullable=False),
        sa.Column(
            "job_id",
            UUID_TYPE,
            sa.ForeignKey("generation_jobs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "snapshot_id",
            UUID_TYPE,
            sa.ForeignKey("repository_snapshots.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "owner_id",
            UUID_TYPE,
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("container_id", sa.String(length=128), nullable=True),
        sa.Column("image_ref", sa.String(length=256), nullable=False),
        sa.Column("profile_name", sa.String(length=64), nullable=False),
        sa.Column("command_json", JSON_TYPE, nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="running"),
        sa.Column("failure_classification", sa.String(length=64), nullable=True),
        sa.Column("exit_code", sa.Integer(), nullable=True),
        sa.Column("timed_out", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("cleanup_status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("resource_profile_json", JSON_TYPE, nullable=False),
        sa.Column("environment_metadata_json", JSON_TYPE, nullable=False),
        sa.Column(
            "stdout_artifact_id",
            UUID_TYPE,
            sa.ForeignKey("artifacts.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "stderr_artifact_id",
            UUID_TYPE,
            sa.ForeignKey("artifacts.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_sec", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('running', 'succeeded', 'failed', 'timed_out', 'cancelled', 'blocked', 'infrastructure_error')",
            name="ck_execution_runs_status",
        ),
        sa.CheckConstraint(
            "cleanup_status IN ('pending', 'cleaned', 'orphan_cleaned', 'cleanup_failed')",
            name="ck_execution_runs_cleanup",
        ),
    )
    op.create_index("ix_execution_runs_job_id", "execution_runs", ["job_id"])
    op.create_index("ix_execution_runs_snapshot_id", "execution_runs", ["snapshot_id"])
    op.create_index("ix_execution_runs_status", "execution_runs", ["status"])

    # Drop temporary server defaults used during ALTER TABLE so ORM defaults stay canonical
    if is_pg:
        for tbl, col in (
            ("repository_snapshots", "verification_json"),
            ("baseline_verifications", "deselected"),
            ("generation_jobs", "cancel_requested"),
            ("generation_jobs", "recovery_count"),
            ("pipeline_stages", "max_retries"),
        ):
            op.alter_column(tbl, col, server_default=None)


def downgrade() -> None:
    op.drop_index("ix_execution_runs_status", table_name="execution_runs")
    op.drop_index("ix_execution_runs_snapshot_id", table_name="execution_runs")
    op.drop_index("ix_execution_runs_job_id", table_name="execution_runs")
    op.drop_table("execution_runs")

    op.drop_index("ix_job_logs_job_id", table_name="job_logs")
    op.drop_table("job_logs")

    op.drop_index("ix_job_outbox_job_id", table_name="job_outbox")
    op.drop_index("ix_job_outbox_status_next", table_name="job_outbox")
    op.drop_table("job_outbox")

    for col in (
        "failure_classification",
        "lease_expires_at",
        "lease_token",
        "worker_id",
        "max_retries",
    ):
        op.drop_column("pipeline_stages", col)

    for col in (
        "recovery_count",
        "lease_expires_at",
        "lease_token",
        "worker_id",
        "cancel_reason",
        "cancel_requested",
    ):
        op.drop_column("generation_jobs", col)

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    fk_names = [
        fk["name"]
        for fk in inspector.get_foreign_keys("baseline_verifications")
        if fk.get("constrained_columns") == ["report_artifact_id"] and fk.get("name")
    ]
    with op.batch_alter_table("baseline_verifications") as batch_op:
        batch_op.drop_constraint("ck_baseline_status", type_="check")
        for fk_name in fk_names:
            batch_op.drop_constraint(fk_name, type_="foreignkey")
    op.execute(
        "UPDATE baseline_verifications SET status = 'errored' WHERE status = 'blocked'"
    )
    with op.batch_alter_table("baseline_verifications") as batch_op:
        batch_op.drop_column("failure_details")
        batch_op.drop_column("failure_classification")
        batch_op.drop_column("report_artifact_id")
        batch_op.drop_column("deselected")
        batch_op.create_check_constraint(
            "ck_baseline_status",
            "status IN ('passed', 'failed', 'errored')",
        )

    for col in (
        "verification_json",
        "license_spdx",
        "package_version",
        "commit_timestamp",
        "tag_object_sha",
    ):
        op.drop_column("repository_snapshots", col)

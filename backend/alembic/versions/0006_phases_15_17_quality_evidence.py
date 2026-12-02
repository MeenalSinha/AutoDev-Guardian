"""Phases 15-17 extensions: quality/mutation/diversity metrics, job SSE events & evidence bundles.

Revision ID: 0006_phases_15_17_evidence
Revises: 0005_phase14_validation_runs
Create Date: 2026-02-02
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_phases_15_17_evidence"
down_revision: Union[str, None] = "0005_phase14_validation_runs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID_TYPE = sa.Uuid(as_uuid=False)
JSON_TYPE = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    with op.batch_alter_table("quality_reports") as batch_op:
        batch_op.add_column(sa.Column("job_id", UUID_TYPE, nullable=True))
        batch_op.add_column(
            sa.Column(
                "rubric_version",
                sa.String(length=64),
                nullable=False,
                server_default=sa.text("'project-rubric-v1'"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "mutation_threshold_version",
                sa.String(length=64),
                nullable=False,
                server_default=sa.text("'project-calibrated-v1'"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "mutation_threshold",
                sa.Float(),
                nullable=False,
                server_default=sa.text("0.6"),
            )
        )
        batch_op.add_column(
            sa.Column("mutation_valid", sa.Integer(), nullable=False, server_default=sa.text("0"))
        )
        batch_op.add_column(
            sa.Column("mutation_survived", sa.Integer(), nullable=False, server_default=sa.text("0"))
        )
        batch_op.add_column(
            sa.Column("mutation_invalid", sa.Integer(), nullable=False, server_default=sa.text("0"))
        )
        batch_op.add_column(
            sa.Column("mutation_equivalent", sa.Integer(), nullable=False, server_default=sa.text("0"))
        )
        batch_op.add_column(
            sa.Column("mutation_timed_out", sa.Integer(), nullable=False, server_default=sa.text("0"))
        )
        batch_op.add_column(
            sa.Column("mutation_infra_error", sa.Integer(), nullable=False, server_default=sa.text("0"))
        )
        batch_op.add_column(
            sa.Column("mutation_unresolved", sa.Integer(), nullable=False, server_default=sa.text("0"))
        )
        batch_op.alter_column("mutation_kill_rate", existing_type=sa.Float(), nullable=True)
        batch_op.add_column(
            sa.Column("overall_score", sa.Float(), nullable=False, server_default=sa.text("0.0"))
        )
        batch_op.add_column(
            sa.Column(
                "selection_status",
                sa.String(length=32),
                nullable=False,
                server_default=sa.text("'pending'"),
            )
        )
        batch_op.add_column(sa.Column("mutation_report_artifact_id", UUID_TYPE, nullable=True))
        batch_op.add_column(sa.Column("diversity_report_artifact_id", UUID_TYPE, nullable=True))
        batch_op.add_column(
            sa.Column(
                "evidence_refs_json",
                JSON_TYPE,
                nullable=False,
                server_default=sa.text("'{}'"),
            )
        )
        batch_op.create_check_constraint(
            "ck_quality_selection_status",
            "selection_status IN ('pending', 'selected', 'rejected_quality', 'rejected_diversity')",
        )
        batch_op.create_index("ix_quality_reports_job_id", ["job_id"], unique=False)
        batch_op.create_foreign_key(
            "fk_quality_reports_job_id",
            "generation_jobs",
            ["job_id"],
            ["id"],
            ondelete="CASCADE",
        )
        batch_op.create_foreign_key(
            "fk_quality_reports_mutation_art",
            "artifacts",
            ["mutation_report_artifact_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            "fk_quality_reports_diversity_art",
            "artifacts",
            ["diversity_report_artifact_id"],
            ["id"],
            ondelete="SET NULL",
        )

    op.create_table(
        "job_events",
        sa.Column(
            "id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            primary_key=True,
            autoincrement=True,
        ),
        sa.Column("event_id", sa.String(length=64), nullable=False, unique=True),
        sa.Column(
            "job_id",
            UUID_TYPE,
            sa.ForeignKey("generation_jobs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("stage_id", sa.String(length=64), nullable=True),
        sa.Column("payload_json", JSON_TYPE, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_job_events_job_id", "job_events", ["job_id"], unique=False)
    op.create_index("ix_job_events_job_id_id", "job_events", ["job_id", "id"], unique=False)

    op.create_table(
        "evidence_bundles",
        sa.Column("id", UUID_TYPE, primary_key=True),
        sa.Column(
            "job_id",
            UUID_TYPE,
            sa.ForeignKey("generation_jobs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column(
            "export_profile",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'reviewer'"),
        ),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column(
            "schema_version",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'1.0'"),
        ),
        sa.Column(
            "exporter_version",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'1.0.0'"),
        ),
        sa.Column("base_commit", sa.String(length=40), nullable=False),
        sa.Column("selected_task_ids_json", JSON_TYPE, nullable=False),
        sa.Column(
            "bundle_artifact_id",
            UUID_TYPE,
            sa.ForeignKey("artifacts.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "job_evidence_artifact_id",
            UUID_TYPE,
            sa.ForeignKey("artifacts.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "validation_report_artifact_id",
            UUID_TYPE,
            sa.ForeignKey("artifacts.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "manifest_artifact_id",
            UUID_TYPE,
            sa.ForeignKey("artifacts.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("secret_scan_report_json", JSON_TYPE, nullable=False),
        sa.Column("archive_sha256", sa.String(length=64), nullable=True),
        sa.Column("archive_size_bytes", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('final', 'incomplete_diagnostic', 'blocked')",
            name="ck_evidence_bundles_status",
        ),
        sa.UniqueConstraint("job_id", "version", name="uq_evidence_bundle_job_version"),
    )
    op.create_index("ix_evidence_bundles_job_id", "evidence_bundles", ["job_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_evidence_bundles_job_id", table_name="evidence_bundles")
    op.drop_table("evidence_bundles")
    op.drop_index("ix_job_events_job_id_id", table_name="job_events")
    op.drop_index("ix_job_events_job_id", table_name="job_events")
    op.drop_table("job_events")

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    fk_names = {
        fk["name"]
        for fk in inspector.get_foreign_keys("quality_reports")
        if fk.get("name")
        in {
            "fk_quality_reports_job_id",
            "fk_quality_reports_mutation_art",
            "fk_quality_reports_diversity_art",
        }
    }
    ck_names = {
        ck["name"]
        for ck in inspector.get_check_constraints("quality_reports")
        if ck.get("name") == "ck_quality_selection_status"
    }
    with op.batch_alter_table("quality_reports") as batch_op:
        batch_op.drop_index("ix_quality_reports_job_id")
        for fk_name in fk_names:
            batch_op.drop_constraint(fk_name, type_="foreignkey")
        for ck_name in ck_names:
            batch_op.drop_constraint(ck_name, type_="check")
        batch_op.alter_column("mutation_kill_rate", existing_type=sa.Float(), nullable=False)
        for col in (
            "evidence_refs_json",
            "diversity_report_artifact_id",
            "mutation_report_artifact_id",
            "selection_status",
            "overall_score",
            "mutation_unresolved",
            "mutation_infra_error",
            "mutation_timed_out",
            "mutation_equivalent",
            "mutation_invalid",
            "mutation_survived",
            "mutation_valid",
            "mutation_threshold",
            "mutation_threshold_version",
            "rubric_version",
            "job_id",
        ):
            batch_op.drop_column(col)

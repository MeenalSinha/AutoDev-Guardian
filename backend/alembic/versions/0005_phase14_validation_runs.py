"""Phase 14 Harbor NOP & ORACLE validation telemetry extensions.

Revision ID: 0005_phase14_validation_runs
Revises: 0004_phases_11_13_tasks
Create Date: 2026-12-02
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_phase14_validation_runs"
down_revision: Union[str, None] = "0004_phases_11_13_tasks"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID_TYPE = sa.Uuid(as_uuid=False)
JSON_TYPE = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    with op.batch_alter_table("validation_runs") as batch_op:
        batch_op.add_column(sa.Column("job_id", UUID_TYPE, nullable=True))
        batch_op.add_column(sa.Column("harbor_run_id", sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column("harbor_trial_id", sa.String(length=128), nullable=True))
        batch_op.add_column(
            sa.Column(
                "attempt_number",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("1"),
            )
        )
        batch_op.add_column(sa.Column("exit_code", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "cleanup_status",
                sa.String(length=32),
                nullable=False,
                server_default=sa.text("'CLEANUP_PENDING'"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "container_ids_json",
                JSON_TYPE,
                nullable=False,
                server_default=sa.text("'[]'"),
            )
        )
        batch_op.add_column(sa.Column("output_dir", sa.String(length=1024), nullable=True))
        batch_op.add_column(sa.Column("stderr_artifact_id", UUID_TYPE, nullable=True))
        batch_op.add_column(sa.Column("test_stdout_artifact_id", UUID_TYPE, nullable=True))
        batch_op.add_column(
            sa.Column(
                "validation_metadata_json",
                JSON_TYPE,
                nullable=False,
                server_default=sa.text("'{}'"),
            )
        )
        batch_op.create_index("ix_validation_runs_job_id", ["job_id"], unique=False)
        batch_op.create_foreign_key(
            "fk_validation_runs_job_id",
            "generation_jobs",
            ["job_id"],
            ["id"],
            ondelete="CASCADE",
        )
        batch_op.create_foreign_key(
            "fk_validation_runs_stderr_artifact_id",
            "artifacts",
            ["stderr_artifact_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            "fk_validation_runs_test_stdout_artifact_id",
            "artifacts",
            ["test_stdout_artifact_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    fk_names = {
        fk["name"]
        for fk in inspector.get_foreign_keys("validation_runs")
        if fk.get("name")
        in {
            "fk_validation_runs_job_id",
            "fk_validation_runs_stderr_artifact_id",
            "fk_validation_runs_test_stdout_artifact_id",
        }
    }
    with op.batch_alter_table("validation_runs") as batch_op:
        batch_op.drop_index("ix_validation_runs_job_id")
        for fk_name in fk_names:
            batch_op.drop_constraint(fk_name, type_="foreignkey")
        batch_op.drop_column("validation_metadata_json")
        batch_op.drop_column("test_stdout_artifact_id")
        batch_op.drop_column("stderr_artifact_id")
        batch_op.drop_column("output_dir")
        batch_op.drop_column("container_ids_json")
        batch_op.drop_column("cleanup_status")
        batch_op.drop_column("exit_code")
        batch_op.drop_column("attempt_number")
        batch_op.drop_column("harbor_trial_id")
        batch_op.drop_column("harbor_run_id")
        batch_op.drop_column("job_id")

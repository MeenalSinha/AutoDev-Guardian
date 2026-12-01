"""Phases 11-13 reference patches, differential test suites & Harbor packaging metadata.

Revision ID: 0004_phases_11_13_tasks
Revises: 0003_phases_7_10_features
Create Date: 2026-12-02
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_phases_11_13_tasks"
down_revision: Union[str, None] = "0003_phases_7_10_features"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID_TYPE = sa.Uuid(as_uuid=False)
JSON_TYPE = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    # 1. Expand artifact types check constraint for Phase 11-12 artifact kinds
    with op.batch_alter_table("artifacts") as batch_op:
        batch_op.drop_constraint("ck_artifacts_type", type_="check")
        batch_op.create_check_constraint(
            "ck_artifacts_type",
            "artifact_type IN ('repo_snapshot', 'repo_index', 'analysis_report', 'feature_spec', "
            "'impl_plan', 'reference_patch', 'solve_script', 'test_suite', 'test_manifest', "
            "'verifier_script', 'harbor_package', 'validation_log', 'quality_report', "
            "'evidence_bundle', 'pipeline_export', 'llm_raw_output', 'other')",
        )

    # 2. Expand reference_patches for Phase 11 verification & provenance
    with op.batch_alter_table("reference_patches") as batch_op:
        batch_op.add_column(sa.Column("snapshot_id", UUID_TYPE, nullable=True))
        batch_op.add_column(sa.Column("base_commit", sa.String(length=40), nullable=True))
        batch_op.add_column(sa.Column("plan_artifact_id", UUID_TYPE, nullable=True))
        batch_op.add_column(sa.Column("solve_sh_artifact_id", UUID_TYPE, nullable=True))
        batch_op.add_column(sa.Column("patch_sha256", sa.String(length=64), nullable=True))
        batch_op.add_column(
            sa.Column(
                "verification_status",
                sa.String(length=32),
                nullable=False,
                server_default=sa.text("'pending'"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "verification_report_json",
                JSON_TYPE,
                nullable=False,
                server_default=sa.text("'{}'"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "repair_attempts",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("0"),
            )
        )
        batch_op.add_column(sa.Column("provider", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("model", sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column("llm_cost_usd", sa.Float(), nullable=True))
        batch_op.create_foreign_key(
            "fk_reference_patches_snapshot_id",
            "repository_snapshots",
            ["snapshot_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            "fk_reference_patches_plan_artifact_id",
            "artifacts",
            ["plan_artifact_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            "fk_reference_patches_solve_sh_artifact_id",
            "artifacts",
            ["solve_sh_artifact_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index(
            "ix_reference_patches_verification_status",
            ["verification_status"],
        )

    # 3. Expand test_suites for Phase 12 criteria mapping & differential execution
    with op.batch_alter_table("test_suites") as batch_op:
        batch_op.add_column(sa.Column("test_sh_artifact_id", UUID_TYPE, nullable=True))
        batch_op.add_column(sa.Column("test_suite_sha256", sa.String(length=64), nullable=True))
        batch_op.add_column(
            sa.Column(
                "differential_status",
                sa.String(length=32),
                nullable=False,
                server_default=sa.text("'pending'"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "criteria_mapping_json",
                JSON_TYPE,
                nullable=False,
                server_default=sa.text("'{}'"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "baseline_execution_json",
                JSON_TYPE,
                nullable=False,
                server_default=sa.text("'{}'"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "patched_execution_json",
                JSON_TYPE,
                nullable=False,
                server_default=sa.text("'{}'"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "selection_report_json",
                JSON_TYPE,
                nullable=False,
                server_default=sa.text("'{}'"),
            )
        )
        batch_op.add_column(sa.Column("provider", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("model", sa.String(length=128), nullable=True))
        batch_op.create_foreign_key(
            "fk_test_suites_test_sh_artifact_id",
            "artifacts",
            ["test_sh_artifact_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index("ix_test_suites_diff_status", ["differential_status"])

    # 4. Expand harbor_tasks for Phase 13 packaging & lint details
    with op.batch_alter_table("harbor_tasks") as batch_op:
        batch_op.add_column(sa.Column("harbor_version", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("package_dir", sa.String(length=1024), nullable=True))
        batch_op.add_column(
            sa.Column(
                "status",
                sa.String(length=32),
                nullable=False,
                server_default=sa.text("'pending'"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "lint_report_json",
                JSON_TYPE,
                nullable=False,
                server_default=sa.text("'{}'"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "manifest_json",
                JSON_TYPE,
                nullable=False,
                server_default=sa.text("'{}'"),
            )
        )
        batch_op.create_index("ix_harbor_tasks_status", ["status"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    patch_fks = [
        fk["name"]
        for fk in inspector.get_foreign_keys("reference_patches")
        if fk.get("name")
        in {
            "fk_reference_patches_snapshot_id",
            "fk_reference_patches_plan_artifact_id",
            "fk_reference_patches_solve_sh_artifact_id",
        }
    ]
    suite_fks = [
        fk["name"]
        for fk in inspector.get_foreign_keys("test_suites")
        if fk.get("name") == "fk_test_suites_test_sh_artifact_id"
    ]

    with op.batch_alter_table("harbor_tasks") as batch_op:
        batch_op.drop_index("ix_harbor_tasks_status")
        batch_op.drop_column("manifest_json")
        batch_op.drop_column("lint_report_json")
        batch_op.drop_column("status")
        batch_op.drop_column("package_dir")
        batch_op.drop_column("harbor_version")

    with op.batch_alter_table("test_suites") as batch_op:
        batch_op.drop_index("ix_test_suites_diff_status")
        for fk_name in suite_fks:
            batch_op.drop_constraint(fk_name, type_="foreignkey")
        batch_op.drop_column("model")
        batch_op.drop_column("provider")
        batch_op.drop_column("selection_report_json")
        batch_op.drop_column("patched_execution_json")
        batch_op.drop_column("baseline_execution_json")
        batch_op.drop_column("criteria_mapping_json")
        batch_op.drop_column("differential_status")
        batch_op.drop_column("test_suite_sha256")
        batch_op.drop_column("test_sh_artifact_id")

    with op.batch_alter_table("reference_patches") as batch_op:
        batch_op.drop_index("ix_reference_patches_verification_status")
        for fk_name in patch_fks:
            batch_op.drop_constraint(fk_name, type_="foreignkey")
        batch_op.drop_column("llm_cost_usd")
        batch_op.drop_column("model")
        batch_op.drop_column("provider")
        batch_op.drop_column("repair_attempts")
        batch_op.drop_column("verification_report_json")
        batch_op.drop_column("verification_status")
        batch_op.drop_column("patch_sha256")
        batch_op.drop_column("solve_sh_artifact_id")
        batch_op.drop_column("plan_artifact_id")
        batch_op.drop_column("base_commit")
        batch_op.drop_column("snapshot_id")

    op.execute(
        "UPDATE artifacts SET artifact_type = 'other' "
        "WHERE artifact_type IN ('impl_plan', 'solve_script', 'test_manifest', 'verifier_script')"
    )
    with op.batch_alter_table("artifacts") as batch_op:
        batch_op.drop_constraint("ck_artifacts_type", type_="check")
        batch_op.create_check_constraint(
            "ck_artifacts_type",
            "artifact_type IN ('repo_snapshot', 'repo_index', 'analysis_report', 'feature_spec', "
            "'reference_patch', 'test_suite', 'harbor_package', 'validation_log', "
            "'quality_report', 'evidence_bundle', 'pipeline_export', 'llm_raw_output', 'other')",
        )

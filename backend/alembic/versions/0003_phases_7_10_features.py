"""Phases 7-10 repository intelligence, LLM telemetry, discovery & specification metadata.

Revision ID: 0003_phases_7_10_features
Revises: 0002_phases_4_6_runner
Create Date: 2026-12-01
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_phases_7_10_features"
down_revision: Union[str, None] = "0002_phases_4_6_runner"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID_TYPE = sa.Uuid(as_uuid=False)
JSON_TYPE = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    # 1. Expand artifact types check constraint for repo_index & llm_raw_output
    with op.batch_alter_table("artifacts") as batch_op:
        batch_op.drop_constraint("ck_artifacts_type", type_="check")
        batch_op.create_check_constraint(
            "ck_artifacts_type",
            "artifact_type IN ('repo_snapshot', 'repo_index', 'analysis_report', 'feature_spec', "
            "'reference_patch', 'test_suite', 'harbor_package', 'validation_log', "
            "'quality_report', 'evidence_bundle', 'pipeline_export', 'llm_raw_output', 'other')",
        )

    # 2. Expand feature_candidates with Phase 9 discovery/novelty columns & expanded checks
    with op.batch_alter_table("feature_candidates") as batch_op:
        batch_op.drop_constraint("ck_feature_candidates_task_type", type_="check")
        batch_op.drop_constraint("ck_feature_candidates_novelty", type_="check")
        batch_op.add_column(sa.Column("snapshot_id", UUID_TYPE, nullable=True))
        batch_op.add_column(sa.Column("candidate_key", sa.String(length=128), nullable=True))
        batch_op.add_column(
            sa.Column("rationale", sa.Text(), nullable=False, server_default=sa.text("''"))
        )
        batch_op.add_column(
            sa.Column(
                "acceptance_criteria_outline_json",
                JSON_TYPE,
                nullable=False,
                server_default=sa.text("'[]'"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "verification_checks_json",
                JSON_TYPE,
                nullable=False,
                server_default=sa.text("'{}'"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "score_breakdown_json",
                JSON_TYPE,
                nullable=False,
                server_default=sa.text("'{}'"),
            )
        )
        batch_op.create_foreign_key(
            "fk_feature_candidates_snapshot_id",
            "repository_snapshots",
            ["snapshot_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_check_constraint(
            "ck_feature_candidates_task_type",
            "task_type IN ('feature', 'behavior_change', 'bug_fix', 'refactor')",
        )
        batch_op.create_check_constraint(
            "ck_feature_candidates_novelty",
            "novelty_status IN ('pending', 'verified_novel', 'rejected_existing_feature', "
            "'rejected_duplicate', 'rejected_bug_fix', 'rejected_refactor_only', "
            "'insufficient_evidence', 'needs_review', 'novel', 'duplicate', 'rejected_bugfix')",
        )

    # 3. Expand feature_specifications with Phase 10 linter/clarity/immutability columns
    with op.batch_alter_table("feature_specifications") as batch_op:
        batch_op.add_column(sa.Column("spec_json_artifact_id", UUID_TYPE, nullable=True))
        batch_op.add_column(
            sa.Column("lint_status", sa.String(length=32), nullable=False, server_default="pending")
        )
        batch_op.add_column(
            sa.Column(
                "lint_findings_json",
                JSON_TYPE,
                nullable=False,
                server_default=sa.text("'[]'"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "clarity_breakdown_json",
                JSON_TYPE,
                nullable=False,
                server_default=sa.text("'{}'"),
            )
        )
        batch_op.add_column(
            sa.Column("repair_attempts", sa.Integer(), nullable=False, server_default="0")
        )
        batch_op.add_column(
            sa.Column("immutable_locked", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch_op.add_column(sa.Column("content_sha256", sa.String(length=64), nullable=True))
        batch_op.create_foreign_key(
            "fk_feature_specs_spec_json_artifact_id",
            "artifacts",
            ["spec_json_artifact_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_check_constraint(
            "ck_feature_specs_lint_status",
            "lint_status IN ('pending', 'passed', 'failed')",
        )

    # 4. New table: repository_indexes (Phase 7)
    op.create_table(
        "repository_indexes",
        sa.Column("id", UUID_TYPE, primary_key=True, nullable=False),
        sa.Column("snapshot_id", UUID_TYPE, nullable=False),
        sa.Column("parser_version", sa.String(length=32), nullable=False),
        sa.Column("chunking_version", sa.String(length=32), nullable=False),
        sa.Column("embedding_provider", sa.String(length=64), nullable=True),
        sa.Column("embedding_model", sa.String(length=128), nullable=True),
        sa.Column("embedding_dimensions", sa.Integer(), nullable=True),
        sa.Column("embedding_complete", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="building"),
        sa.Column("file_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("symbol_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("doc_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("chunk_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("test_mapping_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "supported_languages_json",
            JSON_TYPE,
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
        sa.Column(
            "unsupported_files_json",
            JSON_TYPE,
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
        sa.Column(
            "subsystems_json",
            JSON_TYPE,
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
        sa.Column("index_artifact_id", UUID_TYPE, nullable=True),
        sa.Column("checksum_sha256", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["snapshot_id"], ["repository_snapshots.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["index_artifact_id"], ["artifacts.id"], ondelete="SET NULL"),
        sa.CheckConstraint(
            "status IN ('building', 'ready', 'incomplete', 'failed')",
            name="ck_repo_indexes_status",
        ),
        sa.UniqueConstraint(
            "snapshot_id",
            "parser_version",
            "chunking_version",
            name="uq_repo_index_snapshot_versions",
        ),
    )
    op.create_index("ix_repo_indexes_snapshot_id", "repository_indexes", ["snapshot_id"])

    # 5. New table: llm_call_logs (Phase 8)
    op.create_table(
        "llm_call_logs",
        sa.Column("id", UUID_TYPE, primary_key=True, nullable=False),
        sa.Column("job_id", UUID_TYPE, nullable=True),
        sa.Column("project_id", UUID_TYPE, nullable=True),
        sa.Column("stage_name", sa.String(length=64), nullable=True),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("operation", sa.String(length=64), nullable=False, server_default="chat"),
        sa.Column("prompt_id", sa.String(length=64), nullable=True),
        sa.Column("prompt_version", sa.String(length=32), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="success"),
        sa.Column("tokens_in", sa.Integer(), nullable=True),
        sa.Column("tokens_out", sa.Integer(), nullable=True),
        sa.Column("token_source", sa.String(length=32), nullable=False, server_default="unavailable"),
        sa.Column("estimated_cost_usd", sa.Float(), nullable=True),
        sa.Column("cost_status", sa.String(length=32), nullable=False, server_default="unavailable"),
        sa.Column("latency_ms", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("repair_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_classification", sa.String(length=64), nullable=True),
        sa.Column("raw_payload_artifact_id", UUID_TYPE, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["generation_jobs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["raw_payload_artifact_id"], ["artifacts.id"], ondelete="SET NULL"),
        sa.CheckConstraint(
            "status IN ('success', 'repaired', 'failed', 'budget_exceeded', 'rate_limited')",
            name="ck_llm_call_logs_status",
        ),
        sa.CheckConstraint(
            "token_source IN ('provider_reported', 'locally_estimated', 'unavailable')",
            name="ck_llm_call_logs_token_source",
        ),
        sa.CheckConstraint(
            "cost_status IN ('computed', 'unavailable')",
            name="ck_llm_call_logs_cost_status",
        ),
    )
    op.create_index("ix_llm_call_logs_job_id", "llm_call_logs", ["job_id"])
    op.create_index("ix_llm_call_logs_provider_model", "llm_call_logs", ["provider", "model"])


def downgrade() -> None:
    op.drop_index("ix_llm_call_logs_provider_model", table_name="llm_call_logs")
    op.drop_index("ix_llm_call_logs_job_id", table_name="llm_call_logs")
    op.drop_table("llm_call_logs")

    op.drop_index("ix_repo_indexes_snapshot_id", table_name="repository_indexes")
    op.drop_table("repository_indexes")

    bind = op.get_bind()
    insp = sa.inspect(bind)
    spec_fks = [
        fk["name"]
        for fk in insp.get_foreign_keys("feature_specifications")
        if fk.get("name") and fk.get("constrained_columns") == ["spec_json_artifact_id"]
    ]
    cand_fks = [
        fk["name"]
        for fk in insp.get_foreign_keys("feature_candidates")
        if fk.get("name") and fk.get("constrained_columns") == ["snapshot_id"]
    ]

    with op.batch_alter_table("feature_specifications") as batch_op:
        batch_op.drop_constraint("ck_feature_specs_lint_status", type_="check")
        for fk_name in spec_fks:
            batch_op.drop_constraint(fk_name, type_="foreignkey")
        batch_op.drop_column("content_sha256")
        batch_op.drop_column("immutable_locked")
        batch_op.drop_column("repair_attempts")
        batch_op.drop_column("clarity_breakdown_json")
        batch_op.drop_column("lint_findings_json")
        batch_op.drop_column("lint_status")
        batch_op.drop_column("spec_json_artifact_id")

    # Normalize 0003-only enum values before re-applying 0001 CHECK constraints
    op.execute(
        "UPDATE feature_candidates SET task_type = 'feature' "
        "WHERE task_type NOT IN ('feature', 'behavior_change')"
    )
    op.execute(
        "UPDATE feature_candidates SET novelty_status = CASE "
        "WHEN novelty_status = 'verified_novel' THEN 'novel' "
        "WHEN novelty_status = 'rejected_duplicate' THEN 'duplicate' "
        "WHEN novelty_status = 'rejected_bug_fix' THEN 'rejected_bugfix' "
        "WHEN novelty_status IN ('pending', 'novel', 'duplicate', 'rejected_bugfix') THEN novelty_status "
        "ELSE 'pending' END"
    )
    op.execute(
        "UPDATE artifacts SET artifact_type = 'other' "
        "WHERE artifact_type IN ('repo_index', 'llm_raw_output')"
    )

    with op.batch_alter_table("feature_candidates") as batch_op:
        batch_op.drop_constraint("ck_feature_candidates_novelty", type_="check")
        batch_op.drop_constraint("ck_feature_candidates_task_type", type_="check")
        for fk_name in cand_fks:
            batch_op.drop_constraint(fk_name, type_="foreignkey")
        batch_op.drop_column("score_breakdown_json")
        batch_op.drop_column("verification_checks_json")
        batch_op.drop_column("acceptance_criteria_outline_json")
        batch_op.drop_column("rationale")
        batch_op.drop_column("candidate_key")
        batch_op.drop_column("snapshot_id")
        batch_op.create_check_constraint(
            "ck_feature_candidates_task_type",
            "task_type IN ('feature', 'behavior_change')",
        )
        batch_op.create_check_constraint(
            "ck_feature_candidates_novelty",
            "novelty_status IN ('pending', 'novel', 'duplicate', 'rejected_bugfix')",
        )

    with op.batch_alter_table("artifacts") as batch_op:
        batch_op.drop_constraint("ck_artifacts_type", type_="check")
        batch_op.create_check_constraint(
            "ck_artifacts_type",
            "artifact_type IN ('repo_snapshot', 'analysis_report', 'feature_spec', "
            "'reference_patch', 'test_suite', 'harbor_package', 'validation_log', "
            "'quality_report', 'evidence_bundle', 'pipeline_export', 'other')",
        )

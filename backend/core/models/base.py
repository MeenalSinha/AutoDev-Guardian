"""
SQLAlchemy 2.0 declarative base, mixins, and domain status/role constants.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import BigInteger, DateTime, Integer, JSON, String, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_uuid() -> str:
    return str(uuid.uuid4())


# Cross-dialect JSON type: native JSONB on PostgreSQL, standard JSON on SQLite
JSONType = JSON().with_variant(JSONB(), "postgresql")
# Cross-dialect autoincrement BigInt: BIGSERIAL on PostgreSQL, INTEGER PK on SQLite
BigIntPKType = BigInteger().with_variant(Integer(), "sqlite")
# Cross-dialect UUID stored as native UUID on PostgreSQL, CHAR(32) on SQLite, returned as str
UUIDStrType = Uuid(as_uuid=False)

USER_ROLES = ("admin", "operator", "viewer")
PROJECT_STATUSES = ("active", "archived")
BASELINE_STATUSES = ("passed", "failed", "errored", "blocked")
JOB_STATUSES = ("queued", "running", "completed", "failed", "cancelled", "interrupted")
STAGE_STATUSES = ("pending", "running", "completed", "failed", "skipped", "cancelled")
JOB_OUTBOX_STATUSES = ("pending", "published", "failed")
FAILURE_CLASSIFICATIONS = (
    "SUCCESS",
    "FAILED",
    "CANCELLED",
    "INTERRUPTED",
    "TIMED_OUT",
    "RETRYING",
    "BLOCKED",
    "INFRASTRUCTURE_ERROR",
)
EXECUTION_RUN_STATUSES = (
    "running",
    "succeeded",
    "failed",
    "timed_out",
    "cancelled",
    "blocked",
    "infrastructure_error",
)
CLEANUP_STATUSES = ("pending", "cleaned", "orphan_cleaned", "cleanup_failed")
CANDIDATE_TASK_TYPES = ("feature", "behavior_change", "bug_fix", "refactor")
NOVELTY_STATUSES = (
    "pending",
    "verified_novel",
    "rejected_existing_feature",
    "rejected_duplicate",
    "rejected_bug_fix",
    "rejected_refactor_only",
    "insufficient_evidence",
    "needs_review",
    "novel",
    "duplicate",
    "rejected_bugfix",
)
REPO_INDEX_STATUSES = ("building", "ready", "incomplete", "failed")
LLM_CALL_STATUSES = ("success", "repaired", "failed", "budget_exceeded", "rate_limited")
LLM_TOKEN_SOURCES = ("provider_reported", "locally_estimated", "unavailable")
LLM_COST_STATUSES = ("computed", "unavailable")
SPEC_LINT_STATUSES = ("pending", "passed", "failed")
PATCH_VERIFICATION_STATUSES = ("pending", "passed", "failed")
DIFFERENTIAL_VALIDATION_STATUSES = ("pending", "passed", "failed")
HARBOR_PACKAGE_STATUSES = ("pending", "packaged", "lint_failed", "failed")
VALIDATION_MODES = ("nop", "oracle", "mutation")
VALIDATION_STATUSES = ("passed", "failed", "crashed")
QUALITY_VERDICTS = ("accepted", "rejected")
QUALITY_SELECTION_STATUSES = (
    "pending",
    "selected",
    "rejected_quality",
    "rejected_diversity",
)
EVIDENCE_BUNDLE_STATUSES = ("final", "incomplete_diagnostic", "blocked")
ARTIFACT_TYPES = (
    "repo_snapshot",
    "repo_index",
    "analysis_report",
    "feature_spec",
    "impl_plan",
    "reference_patch",
    "solve_script",
    "test_suite",
    "test_manifest",
    "verifier_script",
    "harbor_package",
    "validation_log",
    "quality_report",
    "evidence_bundle",
    "pipeline_export",
    "llm_raw_output",
    "other",
)
RETENTION_POLICIES = ("retain", "ephemeral", "archived")
AUDIT_OUTCOMES = ("success", "denied", "failure")


class Base(DeclarativeBase):
    """Base declarative class for all RepoTask Forge ORM models."""


class UUIDPrimaryKeyMixin:
    """UUID primary key mixin avoiding short collision-prone IDs."""

    id: Mapped[str] = mapped_column(
        UUIDStrType,
        primary_key=True,
        default=new_uuid,
    )


class TimestampMixin:
    """UTC creation and modification timestamp mixin."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
        nullable=False,
    )

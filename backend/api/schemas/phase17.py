"""Strict Pydantic v2 request/response schemas for Phase 17 endpoints."""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class RepoAcquireRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    git_ref: Optional[str] = Field(None, min_length=1, max_length=128)


class RepoAcquireResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repository_id: str
    snapshot_id: str
    slug: str
    git_ref: str
    commit_sha: str
    license_spdx: str
    is_clean: bool


class EvidenceBundleExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    export_profile: Optional[Literal["reviewer", "public", "internal"]] = None
    allow_incomplete_diagnostic: bool = False


class EvidenceBundleSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    job_id: str
    version: int
    export_profile: str
    status: str
    schema_version: str
    exporter_version: str
    base_commit: str
    selected_task_ids: list[str]
    bundle_artifact_id: Optional[str] = None
    job_evidence_artifact_id: Optional[str] = None
    validation_report_artifact_id: Optional[str] = None
    manifest_artifact_id: Optional[str] = None
    archive_sha256: Optional[str] = None
    archive_size_bytes: int
    secret_scan_report: dict[str, Any] = Field(default_factory=dict)
    created_at: Optional[str] = None


class QualityReportSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    harbor_task_id: str
    rubric_version: str
    mutation_threshold_version: str
    mutation_threshold: float
    mutation_total: int
    mutation_valid: int
    mutation_killed: int
    mutation_survived: int
    mutation_kill_rate: Optional[float] = None
    overall_score: float
    verdict: str
    selection_status: str
    similarity_max: Optional[float] = None
    rationale: str


class JobListItemResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    project_id: str
    owner_id: str
    snapshot_id: Optional[str] = None
    status: str
    cancel_requested: bool
    llm_tokens_in: int
    llm_tokens_out: int
    llm_cost_usd: float
    created_at: Optional[str] = None
    started_at: Optional[str] = None
    finished_at: Optional[str] = None


class PaginatedJobsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total: int
    limit: int
    offset: int
    jobs: list[JobListItemResponse]


class HarborTaskValidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["nop", "oracle", "both"] = "both"


class HealthComponentStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["HEALTHY", "DEGRADED", "UNHEALTHY", "UNKNOWN"]
    detail: str
    latency_ms: Optional[float] = None


class InfrastructureHealthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["HEALTHY", "DEGRADED", "UNHEALTHY"]
    components: dict[str, HealthComponentStatus]

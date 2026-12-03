"""Phase 16 EvidenceReporter: causal chain verification, JOB_EVIDENCE.json & VALIDATION_REPORT.md."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from core.artifacts import ArtifactIntegrityError, ArtifactStore
from core.config import Settings, get_settings
from core.models import (
    Artifact,
    BaselineVerification,
    FeatureCandidate,
    FeatureSpecification,
    GenerationJob,
    HarborTask,
    Project,
    QualityReport,
    ReferencePatch,
    Repository,
    RepositorySnapshot,
    TestSuite,
    ValidationRun,
)
from core.repositories import (
    BaselineRepository,
    JobRepository,
    LLMCallLogRepository,
    ProjectRepository,
    SnapshotRepository,
    TaskRepository,
)

_SAFE_CLEANUP_STATES = frozenset({"ALREADY_REMOVED", "REMOVED_BY_FALLBACK", "NO_CONTAINER_SPAWNED"})


class EvidenceCompletenessError(RuntimeError):
    """Raised when an export or final evidence report fails causal chain verification."""

    def __init__(self, message: str, *, missing_evidence: list[str], integrity_errors: list[str]) -> None:
        super().__init__(message)
        self.missing_evidence = missing_evidence
        self.integrity_errors = integrity_errors


class EvidenceRepositorySection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slug: str
    remote_url: str
    language: str
    license_spdx: str
    git_ref: str
    commit_sha: str
    tag_object_sha: Optional[str] = None
    package_version: Optional[str] = None
    is_clean: bool
    is_allowlisted: bool


class EvidenceBaselineSection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    verification_id: str
    status: str
    total_collected: int
    passed: int
    failed: int
    skipped: int
    xfailed: int
    deselected: int
    duration_sec: float
    install_cmd: str
    test_cmd: str


class EvidenceValidationModeSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")
    validation_id: str
    mode: str
    harbor_version: str
    status: str
    reward: Optional[float] = None
    cleanup_status: str
    attempt_number: int
    duration_sec: float
    result_json_artifact_id: Optional[str] = None
    stdout_artifact_id: Optional[str] = None
    test_stdout_artifact_id: Optional[str] = None


class EvidenceTaskSection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    harbor_task_id: str
    task_slug: str
    task_version: int
    subsystem: str
    title: str
    task_type: str
    novelty_status: str
    base_commit: str
    lint_passed: bool
    package_checksum_sha256: Optional[str] = None
    reference_patch_sha256: Optional[str] = None
    test_suite_sha256: Optional[str] = None
    fail_to_pass_count: int
    pass_to_pass_count: int
    nop_validation: Optional[EvidenceValidationModeSummary] = None
    oracle_validation: Optional[EvidenceValidationModeSummary] = None
    quality_verdict: str
    selection_status: str
    overall_quality_score: float
    rubric_version: str
    mutation_threshold_version: str
    mutation_threshold: float
    mutation_kill_rate: Optional[float] = None
    mutation_counts: dict[str, int] = Field(default_factory=dict)
    artifact_ids: dict[str, Optional[str]] = Field(default_factory=dict)


class EvidenceLLMUsageSection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    call_count: int
    tokens_in: int
    tokens_out: int
    estimated_cost_usd: float
    has_unavailable_tokens: bool
    has_unavailable_costs: bool
    models_used: list[str] = Field(default_factory=list)
    disclosure: str
    calls: list[dict[str, Any]] = Field(default_factory=list)


class EvidenceIntegritySection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    completeness_passed: bool
    checked_artifact_count: int
    verified_artifact_ids: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    integrity_errors: list[str] = Field(default_factory=list)


class JobEvidenceDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: str
    exporter_version: str
    generated_at: str
    evidence_status: str  # final | incomplete_diagnostic | blocked
    export_profile: str
    project_id: str
    job_id: str
    target_task_count: int
    selected_task_count: int
    repository: Optional[EvidenceRepositorySection] = None
    baseline: Optional[EvidenceBaselineSection] = None
    selected_tasks: list[EvidenceTaskSection] = Field(default_factory=list)
    rejected_candidates: list[dict[str, Any]] = Field(default_factory=list)
    diversity: dict[str, Any] = Field(default_factory=dict)
    llm_usage: EvidenceLLMUsageSection
    stage_ledger: list[dict[str, Any]] = Field(default_factory=list)
    integrity: EvidenceIntegritySection
    disclosures: list[str] = Field(default_factory=list)


@dataclass
class EvidenceReportResult:
    document: JobEvidenceDocument
    json_bytes: bytes
    markdown_bytes: bytes
    job_evidence_artifact_id: str
    validation_report_artifact_id: str
    diversity_report_data: Optional[dict[str, Any]] = None
    mutation_reports_by_slug: dict[str, bytes] | None = None


def render_validation_report_markdown(doc: JobEvidenceDocument) -> str:
    repo = doc.repository
    base = doc.baseline
    lines = [
        f"# VALIDATION_REPORT — Job `{doc.job_id}`",
        "",
        f"- **Schema / Exporter Version:** `{doc.schema_version}` / `{doc.exporter_version}`",
        f"- **Generated At (UTC):** `{doc.generated_at}`",
        f"- **Export Profile:** `{doc.export_profile}`",
        f"- **Evidence Status:** **{doc.evidence_status.upper()}** (`completeness_passed={doc.integrity.completeness_passed}`)",
        "",
        "## 1. Repository & Baseline Verification",
        "",
    ]
    if repo is not None:
        lines.extend(
            [
                f"- **Repository:** `{repo.slug}` (`{repo.remote_url}`)",
                f"- **License / Language:** `{repo.license_spdx}` / `{repo.language}`",
                f"- **Git Ref / Base Commit SHA:** `{repo.git_ref}` @ `{repo.commit_sha}`",
                f"- **Allowlisted / Clean:** `{repo.is_allowlisted}` / `{repo.is_clean}`",
            ]
        )
    else:
        lines.append("- *Repository snapshot missing.*")

    if base is not None:
        lines.extend(
            [
                f"- **Baseline Verification (`{base.verification_id}`):** `{base.status}` "
                f"({base.passed} passed, {base.failed} failed, {base.skipped} skipped, "
                f"{base.xfailed} xfailed, {base.total_collected} collected in {base.duration_sec:.2f}s)",
            ]
        )
    else:
        lines.append("- *Baseline verification missing.*")

    lines.extend(["", "## 2. Selected Harbor Tasks", ""])
    lines.append(
        "| Slug | Subsystem | Harbor Lint | NOP Reward | ORACLE Reward | Mutation Kill Rate | Quality Score | Selection |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for t in doc.selected_tasks:
        nop_s = f"{t.nop_validation.status} ({t.nop_validation.reward})" if t.nop_validation else "MISSING"
        ora_s = f"{t.oracle_validation.status} ({t.oracle_validation.reward})" if t.oracle_validation else "MISSING"
        mut_s = f"{t.mutation_kill_rate:.2%}" if t.mutation_kill_rate is not None else "N/A"
        lines.append(
            f"| `{t.task_slug}` | `{t.subsystem}` | `{t.lint_passed}` | {nop_s} | {ora_s} | "
            f"{mut_s} (th={t.mutation_threshold:.2f}) | `{t.overall_quality_score:.3f}` | `{t.selection_status}` |"
        )

    lines.extend(["", "## 3. Diversity Verification Summary", ""])
    div = doc.diversity or {}
    if div:
        lines.extend(
            [
                f"- **Passed:** `{div.get('passed')}` (strategy=`{div.get('strategy')}`)",
                f"- **Distinct Subsystems:** `{', '.join(div.get('distinct_subsystems') or [])}`",
                f"- **Max Selected Pairwise Similarity:** `{div.get('max_selected_similarity')}`",
                f"- **Rationale:** {div.get('selection_rationale', '')}",
            ]
        )
    else:
        lines.append("- *No diversity verification report recorded.*")

    lines.extend(
        [
            "",
            "## 4. LLM Usage & Reproducibility Disclosures",
            "",
            f"- **Calls:** `{doc.llm_usage.call_count}` | **Tokens In/Out:** `{doc.llm_usage.tokens_in}` / `{doc.llm_usage.tokens_out}` | "
            f"**Estimated Cost (USD):** `{doc.llm_usage.estimated_cost_usd:.6f}`",
            f"- **Models Used:** `{', '.join(doc.llm_usage.models_used) if doc.llm_usage.models_used else 'none'}`",
            f"- **Usage Disclosure:** {doc.llm_usage.disclosure}",
        ]
    )
    for d in doc.disclosures:
        lines.append(f"- {d}")

    lines.extend(
        [
            "",
            "## 5. Integrity & Completeness Audit",
            "",
            f"- **Verified Artifacts:** `{doc.integrity.checked_artifact_count}`",
            f"- **Missing Evidence ({len(doc.integrity.missing_evidence)}):** "
            + (", ".join(doc.integrity.missing_evidence) if doc.integrity.missing_evidence else "none"),
            f"- **Integrity Errors ({len(doc.integrity.integrity_errors)}):** "
            + (", ".join(doc.integrity.integrity_errors) if doc.integrity.integrity_errors else "none"),
        ]
    )
    return "\n".join(lines) + "\n"


class EvidenceReporter:
    """Validates end-to-end provenance and produces JOB_EVIDENCE.json + VALIDATION_REPORT.md."""

    def __init__(self, *, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()

    def build_and_persist(
        self,
        db: Session,
        *,
        job_id: str,
        export_profile: Optional[str] = None,
        allow_incomplete_diagnostic: bool = False,
        persist_artifacts: bool = True,
    ) -> EvidenceReportResult:
        job = JobRepository.get(db, job_id)
        if job is None:
            raise LookupError(f"GenerationJob '{job_id}' not found.")
        project = ProjectRepository.get(db, str(job.project_id))
        if project is None:
            raise LookupError(f"Project '{job.project_id}' not found.")

        profile = export_profile or self.settings.evidence_export_profile
        store = ArtifactStore.from_settings(self.settings)

        missing: list[str] = []
        integrity_errors: list[str] = []
        verified_art_ids: list[str] = []

        def _verify_art(art_id: Optional[str], label: str) -> Optional[Artifact]:
            if not art_id:
                missing.append(f"Missing artifact reference for {label}.")
                return None
            art = db.get(Artifact, str(art_id))
            if art is None:
                integrity_errors.append(f"Artifact row '{art_id}' missing for {label}.")
                return None
            try:
                ok = store.verify_artifact(db, str(art.id), allow_system_access=True)
            except ArtifactIntegrityError as exc:
                integrity_errors.append(f"Artifact verification failed for {label} ({art_id}): {exc}")
                return art
            if not ok:
                integrity_errors.append(f"Artifact checksum mismatch for {label} ({art_id}).")
            else:
                if str(art.id) not in verified_art_ids:
                    verified_art_ids.append(str(art.id))
            return art

        snap: Optional[RepositorySnapshot] = (
            SnapshotRepository.get(db, str(job.snapshot_id)) if job.snapshot_id else None
        )
        repo: Optional[Repository] = db.get(Repository, str(project.repository_id))
        repo_sec: Optional[EvidenceRepositorySection] = None
        if repo is None or snap is None:
            missing.append("Missing Repository or RepositorySnapshot record.")
        else:
            if not repo.is_allowlisted:
                integrity_errors.append(f"Repository '{repo.slug}' is not allowlisted.")
            if len(snap.commit_sha or "") != 40 or not snap.is_clean:
                integrity_errors.append(f"Snapshot '{snap.id}' is incomplete or unclean.")
            repo_sec = EvidenceRepositorySection(
                slug=repo.slug,
                remote_url=repo.remote_url,
                language=repo.language,
                license_spdx=snap.license_spdx or repo.license_spdx,
                git_ref=snap.git_ref,
                commit_sha=snap.commit_sha,
                tag_object_sha=snap.tag_object_sha,
                package_version=snap.package_version,
                is_clean=bool(snap.is_clean),
                is_allowlisted=bool(repo.is_allowlisted),
            )

        base_sec: Optional[EvidenceBaselineSection] = None
        if snap is not None:
            baselines = BaselineRepository.list_for_snapshot(db, str(snap.id))
            latest_passed = next((b for b in baselines if b.status == "passed"), None)
            if latest_passed is None:
                missing.append(f"No passed BaselineVerification found for snapshot '{snap.id}'.")
            else:
                if latest_passed.nodeids_artifact_id:
                    _verify_art(latest_passed.nodeids_artifact_id, f"baseline:{latest_passed.id}:nodeids")
                if latest_passed.report_artifact_id:
                    _verify_art(latest_passed.report_artifact_id, f"baseline:{latest_passed.id}:report")
                base_sec = EvidenceBaselineSection(
                    verification_id=str(latest_passed.id),
                    status=latest_passed.status,
                    total_collected=int(latest_passed.total_collected),
                    passed=int(latest_passed.passed),
                    failed=int(latest_passed.failed),
                    skipped=int(latest_passed.skipped),
                    xfailed=int(latest_passed.xfailed),
                    deselected=int(latest_passed.deselected),
                    duration_sec=float(latest_passed.duration_sec),
                    install_cmd=latest_passed.install_cmd,
                    test_cmd=latest_passed.test_cmd,
                )

        all_tasks = TaskRepository.list_harbor_tasks_for_job(db, job_id)
        selected_tasks_orm = [t for t in all_tasks if bool(t.is_final_selected)]
        q_reports = {str(q.harbor_task_id): q for q in TaskRepository.list_quality_reports_for_job(db, job_id)}
        target_k = int(project.target_task_count or 5)

        if len(selected_tasks_orm) != target_k:
            missing.append(
                f"Expected exactly {target_k} final selected HarborTasks, found {len(selected_tasks_orm)}."
            )

        selected_sections: list[EvidenceTaskSection] = []
        diversity_artifact_id: Optional[str] = None
        mutation_reports_by_slug: dict[str, bytes] = {}

        for ht in sorted(selected_tasks_orm, key=lambda x: x.task_slug):
            cand = db.get(FeatureCandidate, str(ht.candidate_id)) if ht.candidate_id else None
            suite = db.get(TestSuite, str(ht.test_suite_id)) if ht.test_suite_id else None
            patch = db.get(ReferencePatch, str(suite.patch_id)) if suite and suite.patch_id else None
            spec = db.get(FeatureSpecification, str(patch.spec_id)) if patch and patch.spec_id else None
            qr = q_reports.get(str(ht.id))

            if cand is None or spec is None or patch is None or suite is None:
                missing.append(f"Task '{ht.task_slug}' is missing candidate/spec/patch/test_suite lineage.")
                continue

            if cand.task_type != "feature":
                integrity_errors.append(f"Task '{ht.task_slug}' has non-feature task_type '{cand.task_type}'.")
            if cand.novelty_status != "verified_novel":
                integrity_errors.append(f"Task '{ht.task_slug}' novelty_status is '{cand.novelty_status}'.")
            if not spec.leakage_check_passed or not spec.immutable_locked:
                integrity_errors.append(f"Task '{ht.task_slug}' specification failed leakage/lock checks.")
            if not patch.git_apply_clean or not patch.sast_passed:
                integrity_errors.append(f"Task '{ht.task_slug}' reference patch failed apply/SAST checks.")
            if snap is not None and (ht.base_commit != snap.commit_sha or patch.base_commit != snap.commit_sha):
                integrity_errors.append(f"Task '{ht.task_slug}' base_commit mismatch against verified snapshot.")
            if not suite.offline_policy_passed or suite.differential_status != "passed":
                integrity_errors.append(f"Task '{ht.task_slug}' test suite failed offline/differential gates.")
            if not ht.lint_passed:
                integrity_errors.append(f"Task '{ht.task_slug}' failed Harbor lint.")

            _verify_art(spec.instruction_md_artifact_id, f"{ht.task_slug}:instruction_md")
            _verify_art(patch.patch_artifact_id, f"{ht.task_slug}:reference_patch")
            _verify_art(suite.test_files_artifact_id, f"{ht.task_slug}:test_files")
            if ht.package_artifact_id:
                _verify_art(ht.package_artifact_id, f"{ht.task_slug}:harbor_package")
            elif not ht.package_dir or not str(ht.package_dir).strip():
                missing.append(
                    f"Task '{ht.task_slug}' has neither package_artifact_id nor package_dir."
                )

            vruns = TaskRepository.list_validation_runs_for_task(db, str(ht.id))
            latest_nop = next((v for v in reversed(vruns) if v.mode == "nop"), None)
            latest_ora = next((v for v in reversed(vruns) if v.mode == "oracle"), None)

            nop_sec: Optional[EvidenceValidationModeSummary] = None
            if latest_nop is None or latest_nop.status != "passed" or latest_nop.reward != 0.0:
                missing.append(f"Task '{ht.task_slug}' missing passing NOP validation (reward=0.0).")
            else:
                if latest_nop.cleanup_status not in _SAFE_CLEANUP_STATES:
                    integrity_errors.append(
                        f"Task '{ht.task_slug}' NOP cleanup_status unsafe: '{latest_nop.cleanup_status}'."
                    )
                for aid in (latest_nop.result_json_artifact_id, latest_nop.stdout_artifact_id):
                    if aid:
                        _verify_art(aid, f"{ht.task_slug}:nop:{aid[:8]}")
                nop_sec = EvidenceValidationModeSummary(
                    validation_id=str(latest_nop.id),
                    mode="nop",
                    harbor_version=latest_nop.harbor_version,
                    status=latest_nop.status,
                    reward=latest_nop.reward,
                    cleanup_status=latest_nop.cleanup_status,
                    attempt_number=int(latest_nop.attempt_number),
                    duration_sec=float(latest_nop.duration_sec),
                    result_json_artifact_id=latest_nop.result_json_artifact_id,
                    stdout_artifact_id=latest_nop.stdout_artifact_id,
                    test_stdout_artifact_id=latest_nop.test_stdout_artifact_id,
                )

            ora_sec: Optional[EvidenceValidationModeSummary] = None
            if latest_ora is None or latest_ora.status != "passed" or latest_ora.reward != 1.0:
                missing.append(f"Task '{ht.task_slug}' missing passing ORACLE validation (reward=1.0).")
            else:
                if latest_ora.cleanup_status not in _SAFE_CLEANUP_STATES:
                    integrity_errors.append(
                        f"Task '{ht.task_slug}' ORACLE cleanup_status unsafe: '{latest_ora.cleanup_status}'."
                    )
                for aid in (latest_ora.result_json_artifact_id, latest_ora.stdout_artifact_id):
                    if aid:
                        _verify_art(aid, f"{ht.task_slug}:oracle:{aid[:8]}")
                ora_sec = EvidenceValidationModeSummary(
                    validation_id=str(latest_ora.id),
                    mode="oracle",
                    harbor_version=latest_ora.harbor_version,
                    status=latest_ora.status,
                    reward=latest_ora.reward,
                    cleanup_status=latest_ora.cleanup_status,
                    attempt_number=int(latest_ora.attempt_number),
                    duration_sec=float(latest_ora.duration_sec),
                    result_json_artifact_id=latest_ora.result_json_artifact_id,
                    stdout_artifact_id=latest_ora.stdout_artifact_id,
                    test_stdout_artifact_id=latest_ora.test_stdout_artifact_id,
                )

            if qr is None:
                missing.append(f"Task '{ht.task_slug}' missing QualityReport.")
                continue

            if qr.verdict != "accepted" or qr.selection_status != "selected":
                integrity_errors.append(
                    f"Selected task '{ht.task_slug}' has verdict='{qr.verdict}', selection_status='{qr.selection_status}'."
                )
            if qr.mutation_kill_rate is None or qr.mutation_kill_rate < qr.mutation_threshold:
                integrity_errors.append(
                    f"Task '{ht.task_slug}' mutation_kill_rate={qr.mutation_kill_rate} below threshold {qr.mutation_threshold}."
                )

            if qr.mutation_report_artifact_id:
                m_art = _verify_art(qr.mutation_report_artifact_id, f"{ht.task_slug}:mutation_report")
                if m_art is not None:
                    _, m_bytes = store.retrieve_bytes(
                        db, str(m_art.id), actor_user_id=str(job.owner_id), is_admin=True
                    )
                    mutation_reports_by_slug[ht.task_slug] = m_bytes

            if qr.diversity_report_artifact_id and diversity_artifact_id is None:
                diversity_artifact_id = str(qr.diversity_report_artifact_id)

            selected_sections.append(
                EvidenceTaskSection(
                    harbor_task_id=str(ht.id),
                    task_slug=ht.task_slug,
                    task_version=int(ht.task_version),
                    subsystem=cand.target_subsystem,
                    title=cand.title,
                    task_type=cand.task_type,
                    novelty_status=cand.novelty_status,
                    base_commit=ht.base_commit,
                    lint_passed=bool(ht.lint_passed),
                    package_checksum_sha256=ht.package_checksum_sha256,
                    reference_patch_sha256=patch.patch_sha256,
                    test_suite_sha256=suite.test_suite_sha256,
                    fail_to_pass_count=len(suite.fail_to_pass_json or []),
                    pass_to_pass_count=len(suite.pass_to_pass_json or []),
                    nop_validation=nop_sec,
                    oracle_validation=ora_sec,
                    quality_verdict=qr.verdict,
                    selection_status=qr.selection_status,
                    overall_quality_score=float(qr.overall_score),
                    rubric_version=qr.rubric_version,
                    mutation_threshold_version=qr.mutation_threshold_version,
                    mutation_threshold=float(qr.mutation_threshold),
                    mutation_kill_rate=qr.mutation_kill_rate,
                    mutation_counts={
                        "total": int(qr.mutation_total),
                        "valid": int(qr.mutation_valid),
                        "killed": int(qr.mutation_killed),
                        "survived": int(qr.mutation_survived),
                        "invalid": int(qr.mutation_invalid),
                        "equivalent": int(qr.mutation_equivalent),
                        "timed_out": int(qr.mutation_timed_out),
                        "infra_error": int(qr.mutation_infra_error),
                        "unresolved": int(qr.mutation_unresolved),
                    },
                    artifact_ids={
                        "instruction_md": spec.instruction_md_artifact_id,
                        "reference_patch": patch.patch_artifact_id,
                        "test_files": suite.test_files_artifact_id,
                        "harbor_package": ht.package_artifact_id,
                        "mutation_report": qr.mutation_report_artifact_id,
                        "diversity_report": qr.diversity_report_artifact_id,
                    },
                )
            )

        diversity_data: dict[str, Any] = {}
        if diversity_artifact_id:
            d_art = _verify_art(diversity_artifact_id, "diversity_report")
            if d_art is not None:
                _, d_bytes = store.retrieve_bytes(
                    db, str(d_art.id), actor_user_id=str(job.owner_id), is_admin=True
                )
                diversity_data = json.loads(d_bytes.decode("utf-8"))
                if not diversity_data.get("passed", False):
                    integrity_errors.append("Diversity verification artifact recorded passed=False.")
        else:
            missing.append("Missing Diversity Verification JSON artifact.")

        rejected_candidates: list[dict[str, Any]] = []
        selected_ids_set = {str(t.id) for t in selected_tasks_orm}
        for ht in all_tasks:
            if str(ht.id) in selected_ids_set:
                continue
            qr = q_reports.get(str(ht.id))
            rejected_candidates.append(
                {
                    "harbor_task_id": str(ht.id),
                    "task_slug": ht.task_slug,
                    "status": ht.status,
                    "selection_status": qr.selection_status if qr else "unassessed",
                    "quality_verdict": qr.verdict if qr else "unassessed",
                    "overall_score": float(qr.overall_score) if qr else None,
                    "mutation_kill_rate": qr.mutation_kill_rate if qr else None,
                    "rationale": qr.rationale if qr else "Not selected",
                }
            )

        llm_summary = LLMCallLogRepository.get_job_usage_summary(db, job_id)
        models_used = sorted({f"{c['provider']}/{c['model']}" for c in llm_summary.get("calls") or []})
        if llm_summary.get("call_count", 0) == 0:
            disclosure = "No LLM API calls recorded for this job (deterministic execution or pre-generated fixtures)."
        elif llm_summary.get("has_unavailable_tokens") or llm_summary.get("has_unavailable_costs"):
            disclosure = (
                "Some provider calls reported unavailable token or cost telemetry; "
                "totals sum only reported/verified entries without fabrication."
            )
        else:
            disclosure = "All LLM call tokens and estimated costs recorded directly from provider usage telemetry."

        llm_sec = EvidenceLLMUsageSection(
            call_count=int(llm_summary.get("call_count", 0)),
            tokens_in=int(llm_summary.get("tokens_in", 0)),
            tokens_out=int(llm_summary.get("tokens_out", 0)),
            estimated_cost_usd=float(llm_summary.get("estimated_cost_usd", 0.0)),
            has_unavailable_tokens=bool(llm_summary.get("has_unavailable_tokens", False)),
            has_unavailable_costs=bool(llm_summary.get("has_unavailable_costs", False)),
            models_used=models_used,
            disclosure=disclosure,
            calls=list(llm_summary.get("calls") or []) if profile == "internal" else [],
        )

        stages = JobRepository.list_stages(db, job_id)
        stage_ledger = []
        for s in stages:
            if s.started_at and s.finished_at:
                st = s.started_at if s.started_at.tzinfo else s.started_at.replace(tzinfo=timezone.utc)
                fn = s.finished_at if s.finished_at.tzinfo else s.finished_at.replace(tzinfo=timezone.utc)
                dur = round(max(0.0, (fn - st).total_seconds()), 3)
            else:
                dur = 0.0
            stage_ledger.append(
                {
                    "stage_order": int(s.stage_order),
                    "stage_name": s.stage_name,
                    "status": s.status,
                    "attempt_count": int(s.attempt_count),
                    "duration_sec": dur,
                }
            )

        completeness_passed = len(missing) == 0 and len(integrity_errors) == 0
        if not completeness_passed and not allow_incomplete_diagnostic:
            raise EvidenceCompletenessError(
                f"Evidence completeness validation failed for job '{job_id}': "
                f"missing={missing}; errors={integrity_errors}",
                missing_evidence=missing,
                integrity_errors=integrity_errors,
            )

        ev_status = "final" if completeness_passed else "incomplete_diagnostic"
        disclosures = [
            "Quality rubric and mutation kill-rate thresholds use versioned calibrated project defaults (project_calibrated_non_official), not official Innodata numeric cutoffs.",
            "Every Harbor validation reward and container cleanup status reflects real persisted ExecutionRun / ValidationRun records.",
        ]
        if ev_status != "final":
            disclosures.append(
                "INCOMPLETE_DIAGNOSTIC: generated for diagnostic inspection only; incomplete causal chain."
            )

        ts_source = job.finished_at or job.updated_at or job.created_at
        if ts_source is not None:
            ts_norm = ts_source if ts_source.tzinfo else ts_source.replace(tzinfo=timezone.utc)
            deterministic_ts = ts_norm.isoformat()
        else:
            deterministic_ts = datetime.now(timezone.utc).isoformat()

        doc = JobEvidenceDocument(
            schema_version=self.settings.evidence_schema_version,
            exporter_version=self.settings.evidence_exporter_version,
            generated_at=deterministic_ts,
            evidence_status=ev_status,
            export_profile=profile,
            project_id=str(project.id),
            job_id=str(job.id),
            target_task_count=target_k,
            selected_task_count=len(selected_sections),
            repository=repo_sec,
            baseline=base_sec,
            selected_tasks=selected_sections,
            rejected_candidates=rejected_candidates if profile != "public" else [],
            diversity=diversity_data,
            llm_usage=llm_sec,
            stage_ledger=stage_ledger,
            integrity=EvidenceIntegritySection(
                completeness_passed=completeness_passed,
                checked_artifact_count=len(verified_art_ids),
                verified_artifact_ids=verified_art_ids,
                missing_evidence=missing,
                integrity_errors=integrity_errors,
            ),
            disclosures=disclosures,
        )

        json_bytes = (json.dumps(doc.model_dump(mode="json"), indent=2) + "\n").encode("utf-8")
        md_bytes = render_validation_report_markdown(doc).encode("utf-8")

        ev_art_id = ""
        rep_art_id = ""
        if persist_artifacts:
            ev_art = store.store_bytes(
                db,
                owner_id=str(job.owner_id),
                artifact_type="evidence_bundle",
                logical_name=f"JOB_EVIDENCE_{profile}.json",
                data=json_bytes,
                media_type="application/json; charset=utf-8",
                project_id=str(project.id),
                job_id=str(job.id),
            )
            rep_art = store.store_bytes(
                db,
                owner_id=str(job.owner_id),
                artifact_type="evidence_bundle",
                logical_name=f"VALIDATION_REPORT_{profile}.md",
                data=md_bytes,
                media_type="text/markdown; charset=utf-8",
                project_id=str(project.id),
                job_id=str(job.id),
            )
            ev_art_id = str(ev_art.id)
            rep_art_id = str(rep_art.id)

        return EvidenceReportResult(
            document=doc,
            json_bytes=json_bytes,
            markdown_bytes=md_bytes,
            job_evidence_artifact_id=ev_art_id,
            validation_report_artifact_id=rep_art_id,
            diversity_report_data=diversity_data or None,
            mutation_reports_by_slug=mutation_reports_by_slug,
        )

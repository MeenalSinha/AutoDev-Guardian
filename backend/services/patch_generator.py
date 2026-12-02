"""Reference Patch & `solve.sh` Generator (Phase 11 / DAG Stage 9)."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Optional

from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.artifacts import ArtifactStore
from core.config import Settings, get_settings
from core.models import FeatureCandidate, FeatureSpecification, ReferencePatch
from core.path_manager import PathManager
from core.repositories import TaskRepository
from services.llm import LLMGateway, wrap_untrusted_content
from services.patch_verifier import PatchVerifier, render_solve_sh
from services.repo_intelligence import RepoIntelligenceQuery


class PatchGenerationError(RuntimeError):
    """Raised when reference patch generation cannot produce a verified diff."""


class ImplementationPlanPayload(BaseModel):
    """Structured implementation plan persisted prior to diff synthesis."""

    summary: str = Field(..., min_length=15, max_length=2000)
    target_files: list[str] = Field(..., min_length=1, max_length=25)
    symbols_to_modify: list[str] = Field(default_factory=list)
    new_symbols: list[str] = Field(default_factory=list)
    step_by_step_changes: list[str] = Field(..., min_length=1, max_length=30)
    edge_cases: list[str] = Field(default_factory=list)
    backward_compatibility_notes: list[str] = Field(default_factory=list)


class GeneratedReferencePatchPayload(BaseModel):
    """Structured unified diff returned by the LLM gateway."""

    unified_diff: str = Field(..., min_length=20)
    rationale: str = Field(..., min_length=10, max_length=4000)
    modified_files: list[str] = Field(default_factory=list)


class PatchGenerator:
    """Builds implementation plan, generates verified reference patch & `solve.sh`."""

    def __init__(
        self,
        *,
        gateway: LLMGateway,
        settings: Optional[Settings] = None,
        verifier: Optional[PatchVerifier] = None,
    ) -> None:
        self.gateway = gateway
        self.settings = settings or gateway.settings or get_settings()
        self.verifier = verifier or PatchVerifier(settings=self.settings)

    def _build_repo_context(
        self,
        *,
        candidate: FeatureCandidate,
        repo_query: RepoIntelligenceQuery,
        repo_path: Path,
        target_files: list[str],
    ) -> str:
        blocks: list[str] = []
        ordered_files: list[str] = []
        for fpath in [*(candidate.target_files_json or []), *target_files]:
            clean = fpath.replace("\\", "/").lstrip("/")
            if clean and clean not in ordered_files:
                ordered_files.append(clean)

        hits = repo_query.search(
            f"{candidate.title} {candidate.proposal_summary}",
            top_k=self.settings.patch_context_top_k,
            subsystem=candidate.target_subsystem,
        )
        for h in hits:
            fp = h.file_path.replace("\\", "/").lstrip("/")
            if fp and fp not in ordered_files:
                ordered_files.append(fp)

        repo_resolved = repo_path.resolve(strict=False)
        max_bytes = self.settings.patch_context_max_file_bytes
        for rel in ordered_files[: self.settings.patch_context_top_k]:
            candidate_file = (repo_resolved / rel).resolve(strict=False)
            if not candidate_file.is_relative_to(repo_resolved) or not candidate_file.is_file():
                continue
            raw_bytes = candidate_file.read_bytes()
            excerpt = raw_bytes[:max_bytes].decode("utf-8", errors="replace")
            if len(raw_bytes) > max_bytes:
                excerpt += "\n... [truncated]"
            numbered = "\n".join(
                f"{idx:4d}: {line}" for idx, line in enumerate(excerpt.splitlines(), start=1)
            )
            blocks.append(
                wrap_untrusted_content(
                    numbered,
                    source=rel,
                    label="baseline_source_file",
                )
            )
        return "\n\n".join(blocks)

    def _next_patch_version(self, db: Session, spec_id: str) -> int:
        max_ver = db.scalar(
            select(func.coalesce(func.max(ReferencePatch.version), 0)).where(
                ReferencePatch.spec_id == spec_id
            )
        )
        return int(max_ver or 0) + 1

    def _create_patch_with_retry(self, db: Session, *, spec_id: str, **kwargs: Any) -> ReferencePatch:
        for _ in range(5):
            version = self._next_patch_version(db, spec_id)
            try:
                with db.begin_nested():
                    return TaskRepository.create_reference_patch(
                        db,
                        spec_id=spec_id,
                        version=version,
                        **kwargs,
                    )
            except IntegrityError:
                continue
        raise PatchGenerationError(
            f"Unable to allocate unique ReferencePatch version for spec '{spec_id}' after concurrent retries."
        )

    def generate_for_specification(
        self,
        *,
        db: Session,
        spec: FeatureSpecification,
        candidate: FeatureCandidate,
        repo_query: RepoIntelligenceQuery,
        repo_path: Path,
        repo_slug: str,
        snapshot_id: str,
        base_commit: str,
        job_id: str,
        project_id: str,
        owner_id: str,
        verify_in_docker: bool = True,
        cancel_check: Optional[Callable[[], bool]] = None,
        heartbeat_callback: Optional[Callable[[], None]] = None,
    ) -> ReferencePatch:
        if spec.lint_status != "passed" or not spec.immutable_locked:
            raise PatchGenerationError(
                f"Specification '{spec.id}' must be passed and immutable_locked before patch generation."
            )
        if str(spec.candidate_id) != str(candidate.id) or str(candidate.job_id) != str(job_id):
            raise PatchGenerationError(
                f"Specification '{spec.id}' does not match candidate '{candidate.id}' or job '{job_id}'."
            )
        if not re.fullmatch(r"[0-9a-f]{40}", str(base_commit or "").strip()):
            raise PatchGenerationError(f"Invalid 40-character base_commit SHA: {base_commit!r}")
        if not spec.instruction_md_artifact_id:
            raise PatchGenerationError(
                f"Specification '{spec.id}' has no stored instruction.md artifact."
            )

        spec_id = str(spec.id)
        cand_id = str(candidate.id)
        cand_title = str(candidate.title)
        cand_subsystem = str(candidate.target_subsystem)
        cand_target_files = list(candidate.target_files_json or [])
        instr_art_id = str(spec.instruction_md_artifact_id)

        store = ArtifactStore.from_settings(self.settings)
        _, instr_bytes = store.retrieve_bytes(
            db,
            instr_art_id,
            actor_user_id=owner_id,
            is_admin=True,
        )
        instruction_md = instr_bytes.decode("utf-8")

        initial_context = self._build_repo_context(
            candidate=candidate,
            repo_query=repo_query,
            repo_path=repo_path,
            target_files=[],
        )

        # Step 1: Produce and persist ImplementationPlan artifact
        plan_tmpl = self.gateway.prompts.load("implementation_plan", version="1.0.0")
        plan_sys, plan_user = plan_tmpl.render(
            variables={
                "repo_slug": repo_slug,
                "commit_sha": base_commit,
                "target_subsystem": cand_subsystem,
                "target_files": ", ".join(cand_target_files),
                "instruction_md": instruction_md,
                "repo_context": initial_context,
            }
        )
        plan_res = self.gateway.generate_structured(
            system_prompt=plan_sys,
            user_message=plan_user,
            response_model=ImplementationPlanPayload,
            prompt_id=plan_tmpl.prompt_id,
            prompt_version=plan_tmpl.version,
            db=db,
            job_id=job_id,
            project_id=project_id,
            owner_id=owner_id,
            stage_name="reference_patch_generation",
        )
        plan: ImplementationPlanPayload = plan_res.parsed
        plan_bytes = plan.model_dump_json(indent=2).encode("utf-8")
        plan_art = store.store_bytes(
            db,
            owner_id=owner_id,
            artifact_type="impl_plan",
            logical_name=f"impl_plan_{cand_id}.json",
            data=plan_bytes,
            media_type="application/json",
            project_id=project_id,
            job_id=job_id,
        )
        plan_art_id = str(plan_art.id)

        full_context = self._build_repo_context(
            candidate=candidate,
            repo_query=repo_query,
            repo_path=repo_path,
            target_files=plan.target_files,
        )

        # Step 2: Generate and verify patch with bounded repair preserving failed attempts
        max_attempts = max(1, int(self.settings.patch_max_repair_attempts))
        repair_feedback = "None (initial attempt)."
        attempt_history: list[dict[str, Any]] = []
        total_cost = float(plan_res.estimated_cost_usd or 0.0)
        last_patch_payload: Optional[GeneratedReferencePatchPayload] = None
        last_verification = None
        last_provider: Optional[str] = plan_res.provider
        last_model: Optional[str] = plan_res.model

        patch_tmpl = self.gateway.prompts.load("reference_patch", version="1.0.0")
        for attempt in range(1, max_attempts + 1):
            if cancel_check and cancel_check():
                raise PatchGenerationError("Cancelled during reference patch generation.")
            db.commit()
            if heartbeat_callback:
                heartbeat_callback()

            patch_sys, patch_user = patch_tmpl.render(
                variables={
                    "repo_slug": repo_slug,
                    "commit_sha": base_commit,
                    "instruction_md": instruction_md,
                    "implementation_plan_json": plan.model_dump_json(indent=2),
                    "repair_feedback": repair_feedback,
                    "repo_context": full_context,
                }
            )
            llm_res = self.gateway.generate_structured(
                system_prompt=patch_sys,
                user_message=patch_user,
                response_model=GeneratedReferencePatchPayload,
                prompt_id=patch_tmpl.prompt_id,
                prompt_version=patch_tmpl.version,
                db=db,
                job_id=job_id,
                project_id=project_id,
                owner_id=owner_id,
                stage_name="reference_patch_generation",
            )
            db.commit()
            total_cost += float(llm_res.estimated_cost_usd or 0.0)
            last_patch_payload = llm_res.parsed
            last_provider = llm_res.provider
            last_model = llm_res.model

            normalized_diff = last_patch_payload.unified_diff.replace("\r\n", "\n").replace("\r", "\n")
            if normalized_diff and not normalized_diff.endswith("\n"):
                normalized_diff += "\n"

            verification = self.verifier.verify_patch(
                diff_text=normalized_diff,
                repo_path=repo_path,
                base_commit=base_commit,
                db=db,
                job_id=job_id,
                snapshot_id=snapshot_id,
                owner_id=owner_id,
                verify_in_docker=verify_in_docker,
                cancel_check=cancel_check,
                heartbeat_callback=heartbeat_callback,
            )
            last_verification = verification

            if verification.passed:
                patch_art = store.store_bytes(
                    db,
                    owner_id=owner_id,
                    artifact_type="reference_patch",
                    logical_name=f"reference_{cand_id}.patch",
                    data=normalized_diff.encode("utf-8"),
                    media_type="text/x-diff; charset=utf-8",
                    project_id=project_id,
                    job_id=job_id,
                )
                solve_sh_text = render_solve_sh(normalized_diff)
                solve_art = store.store_bytes(
                    db,
                    owner_id=owner_id,
                    artifact_type="solve_script",
                    logical_name=f"solve_{cand_id}.sh",
                    data=solve_sh_text.encode("utf-8"),
                    media_type="text/x-shellscript; charset=utf-8",
                    project_id=project_id,
                    job_id=job_id,
                )
                report_dict = {
                    **verification.to_dict(),
                    "rationale": last_patch_payload.rationale,
                    "attempt_history": attempt_history,
                }
                return self._create_patch_with_retry(
                    db,
                    spec_id=spec_id,
                    snapshot_id=snapshot_id,
                    base_commit=base_commit,
                    plan_artifact_id=plan_art_id,
                    patch_artifact_id=str(patch_art.id),
                    solve_sh_artifact_id=str(solve_art.id),
                    patch_sha256=verification.patch_sha256,
                    files_changed_json=verification.files_changed,
                    lines_added=verification.lines_added,
                    lines_removed=verification.lines_removed,
                    git_apply_clean=verification.git_apply_clean,
                    sast_passed=verification.sast_passed,
                    verification_status="passed",
                    verification_report_json=report_dict,
                    repair_attempts=attempt - 1,
                    provider=last_provider,
                    model=last_model,
                    llm_cost_usd=round(total_cost, 6),
                )

            # Preserve failed attempt bytes as an audit artifact
            failed_art = store.store_bytes(
                db,
                owner_id=owner_id,
                artifact_type="validation_log",
                logical_name=f"failed_patch_{cand_id}_attempt_{attempt}.patch",
                data=normalized_diff.encode("utf-8"),
                media_type="text/plain; charset=utf-8",
                project_id=project_id,
                job_id=job_id,
            )
            attempt_history.append(
                {
                    "attempt": attempt,
                    "failed_patch_artifact_id": str(failed_art.id),
                    "verification": verification.to_dict(),
                }
            )
            repair_feedback = (
                f"Attempt {attempt} failed verification checks:\n"
                + "\n".join(f"- {err}" for err in verification.errors[:10])
            )

        # Persist failed ReferencePatch row for auditability before raising
        assert last_verification is not None
        self._create_patch_with_retry(
            db,
            spec_id=spec_id,
            snapshot_id=snapshot_id,
            base_commit=base_commit,
            plan_artifact_id=plan_art_id,
            patch_artifact_id=attempt_history[-1]["failed_patch_artifact_id"]
            if attempt_history
            else None,
            solve_sh_artifact_id=None,
            patch_sha256=last_verification.patch_sha256,
            files_changed_json=last_verification.files_changed,
            lines_added=last_verification.lines_added,
            lines_removed=last_verification.lines_removed,
            git_apply_clean=last_verification.git_apply_clean,
            sast_passed=last_verification.sast_passed,
            verification_status="failed",
            verification_report_json={
                **last_verification.to_dict(),
                "attempt_history": attempt_history,
            },
            repair_attempts=max_attempts - 1,
            provider=last_provider,
            model=last_model,
            llm_cost_usd=round(total_cost, 6),
        )
        db.commit()
        raise PatchGenerationError(
            f"Reference patch verification failed after {max_attempts} attempt(s) for "
            f"candidate '{cand_title}': {'; '.join(last_verification.errors[:3])}"
        )

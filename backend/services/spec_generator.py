"""Harbor-Ready Feature Specification Generator (Phase 10 / DAG Stage 8)."""
from __future__ import annotations

import hashlib
import json
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.artifacts import ArtifactStore
from core.config import Settings, get_settings
from core.models import FeatureCandidate, FeatureSpecification
from core.repositories import TaskRepository
from services.llm import LLMGateway, LLMValidationError, wrap_untrusted_content
from services.novelty_verifier import VERIFIED_NOVEL
from services.repo_intelligence import RepoIntelligenceQuery
from services.spec_linter import (
    GeneratedSpecificationPayload,
    SpecLintResult,
    SpecLinter,
    render_instruction_markdown,
)


class SpecGenerationError(RuntimeError):
    """Raised when specification generation violates prerequisites or lint gates."""


class SpecGenerator:
    """Generates versioned, anti-leakage-verified `instruction.md` specs for VERIFIED_NOVEL candidates."""

    def __init__(
        self,
        *,
        gateway: LLMGateway,
        settings: Optional[Settings] = None,
        linter: Optional[SpecLinter] = None,
    ) -> None:
        self.gateway = gateway
        self.settings = settings or gateway.settings or get_settings()
        self.linter = linter or SpecLinter(self.settings)

    def _build_candidate_context(
        self,
        candidate: FeatureCandidate,
        repo_query: RepoIntelligenceQuery,
    ) -> str:
        blocks: list[str] = []
        # Include public symbol signatures in target files/subsystem
        target_files = set(candidate.target_files_json or [])
        pub_syms = [
            s
            for s in repo_query.public_symbols(candidate.target_subsystem)
            if not target_files or s.file_path in target_files
        ][:20]
        if pub_syms:
            sig_text = "\n".join(
                f"{s.file_path}:{s.start_line} | {s.signature or s.qualname}" for s in pub_syms
            )
            blocks.append(
                wrap_untrusted_content(
                    sig_text,
                    source="symbol_signatures",
                    label=f"{candidate.target_subsystem}:public_api",
                )
            )
        hits = repo_query.search(
            f"{candidate.title} {candidate.proposal_summary}",
            top_k=5,
            subsystem=candidate.target_subsystem,
        )
        for h in hits:
            blocks.append(
                wrap_untrusted_content(
                    h.content[:1500],
                    source=f"{h.file_path}:{h.start_line}-{h.end_line}",
                    label=h.chunk_type,
                )
            )
        return "\n\n".join(blocks)

    def generate_for_candidate(
        self,
        *,
        db: Session,
        candidate: FeatureCandidate,
        repo_query: RepoIntelligenceQuery,
        job_id: str,
        project_id: str,
        owner_id: str,
    ) -> FeatureSpecification:
        """Generate, lint, optionally repair cleanly, and persist an immutable FeatureSpecification."""
        if candidate.novelty_status != VERIFIED_NOVEL:
            raise SpecGenerationError(
                f"Cannot generate specification for candidate '{candidate.title}' "
                f"with novelty_status='{candidate.novelty_status}' (must be '{VERIFIED_NOVEL}')."
            )

        # Scope lock keywords from candidate title to verify repairs don't drift features
        repo_ctx = self._build_candidate_context(candidate, repo_query)
        tmpl = self.gateway.prompts.load("feature_specification", version="1.0.0")
        sys_p, base_user_p = tmpl.render(
            variables={
                "repo_slug": repo_query.snapshot.repo_slug,
                "commit_sha": repo_query.snapshot.commit_sha,
                "candidate_title": candidate.title,
                "target_subsystem": candidate.target_subsystem,
                "proposal_summary": candidate.proposal_summary,
                "rationale": candidate.rationale or candidate.proposal_summary,
                "acceptance_outline": json.dumps(candidate.acceptance_criteria_outline_json or []),
                "repo_context": repo_ctx,
            }
        )

        max_repairs = int(self.settings.spec_max_repair_attempts)
        cur_user_p = base_user_p
        spec_payload: Optional[GeneratedSpecificationPayload] = None
        rendered_md = ""
        lint_res: Optional[SpecLintResult] = None
        repairs_used = 0

        for attempt in range(max_repairs + 1):
            llm_res = self.gateway.generate_structured(
                system_prompt=sys_p,
                user_message=cur_user_p,
                response_model=GeneratedSpecificationPayload,
                prompt_id=tmpl.prompt_id,
                prompt_version=tmpl.version,
                db=db,
                job_id=job_id,
                project_id=project_id,
                owner_id=owner_id,
                stage_name="feature_spec_generation",
            )
            spec_payload = llm_res.parsed  # type: ignore[assignment]
            rendered_md = render_instruction_markdown(
                spec_payload,
                repo_slug=repo_query.snapshot.repo_slug,
                target_subsystem=candidate.target_subsystem,
            )
            lint_res = self.linter.lint(
                instruction_md=rendered_md,
                spec=spec_payload,
                repo_query=repo_query,
            )
            if lint_res.passed:
                break
            if attempt >= max_repairs:
                break
            repairs_used += 1
            errors_summary = "\n".join(
                f"- [{f.rule_id}] {f.message} (evidence: {f.evidence})"
                for f in lint_res.findings
            )
            cur_user_p = (
                f"{base_user_p}\n\n"
                f"SPECIFICATION LINTER REJECTED PREVIOUS DRAFT:\n{errors_summary}\n"
                f"Fix all issues WITHOUT changing the core feature scope ('{candidate.title}'), "
                f"removing all hidden test code, diffs, and internal paths."
            )

        assert spec_payload is not None and lint_res is not None
        store = ArtifactStore.from_settings(self.settings)

        # Lock candidate row & allocate next immutable version number safely
        db.scalar(
            select(FeatureCandidate).where(FeatureCandidate.id == candidate.id).with_for_update()
        )
        max_ver = db.scalar(
            select(func.max(FeatureSpecification.version)).where(
                FeatureSpecification.candidate_id == candidate.id
            )
        )
        next_ver = int(max_ver or 0) + 1

        md_bytes = rendered_md.encode("utf-8")
        content_sha = hashlib.sha256(md_bytes).hexdigest()
        slug_safe = "".join(
            ch if ch.isalnum() else "_" for ch in (candidate.candidate_key or candidate.title)[:40]
        ).strip("_")

        md_art = store.store_bytes(
            db,
            owner_id=owner_id,
            artifact_type="feature_spec",
            logical_name=f"{slug_safe}_v{next_ver}_instruction.md",
            data=md_bytes,
            media_type="text/markdown; charset=utf-8",
            project_id=project_id,
            job_id=job_id,
        )
        json_art = store.store_bytes(
            db,
            owner_id=owner_id,
            artifact_type="feature_spec",
            logical_name=f"{slug_safe}_v{next_ver}_spec.json",
            data=json.dumps(
                {
                    "candidate_id": str(candidate.id),
                    "version": next_ver,
                    "specification": spec_payload.model_dump(),
                    "lint_result": lint_res.model_dump(),
                    "instruction_sha256": content_sha,
                },
                indent=2,
            ).encode("utf-8"),
            media_type="application/json",
            project_id=project_id,
            job_id=job_id,
        )

        for _ver_attempt in range(3):
            try:
                with db.begin_nested():
                    row = TaskRepository.create_specification(
                        db,
                        candidate_id=str(candidate.id),
                        version=next_ver,
                        instruction_md_artifact_id=str(md_art.id),
                        spec_json_artifact_id=str(json_art.id),
                        leakage_check_passed=lint_res.leakage_check_passed,
                        lint_status="passed" if lint_res.passed else "failed",
                        lint_findings_json=[f.model_dump() for f in lint_res.findings],
                        clarity_score=lint_res.clarity_score,
                        clarity_breakdown_json=lint_res.clarity_breakdown,
                        repair_attempts=repairs_used,
                        immutable_locked=bool(lint_res.passed),
                        content_sha256=content_sha,
                    )
                    return row
            except IntegrityError:
                max_ver = db.scalar(
                    select(func.max(FeatureSpecification.version)).where(
                        FeatureSpecification.candidate_id == candidate.id
                    )
                )
                next_ver = int(max_ver or 0) + 1
        raise SpecGenerationError(
            f"Concurrent specification version allocation conflict for candidate '{candidate.id}'."
        )

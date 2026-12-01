"""Feature Opportunity Discovery Service (Phase 9 / DAG Stage 6)."""
from __future__ import annotations

import hashlib
import re
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from core.config import Settings, get_settings
from core.models import FeatureCandidate
from core.repositories import TaskRepository
from services.llm import LLMGateway, wrap_untrusted_content
from services.repo_intelligence import RepoIntelligenceQuery

_BUGFIX_PATTERNS = re.compile(
    r"\b("
    r"fix(?:es|ing|ed)?\s+(?:bug|crash|error|exception|regression|issue|typo|race|leak)|"
    r"bug\s*fix|regression\s+fix|hotfix|memory\s+leak|null\s+pointer|traceback|typo\s+in|"
    r"broken\s+edge\s+case"
    r")\b",
    re.IGNORECASE,
)

_REFACTOR_PATTERNS = re.compile(
    r"\b("
    r"refactor\s+(?:only|internal|helper|module|codebase)|"
    r"code\s+cleanup|dead\s+code\s+removal|lint\s+cleanup|"
    r"rename\s+internal|reorganize\s+without\s+changing\s+behavior|"
    r"no\s+behavior(?:al)?\s+change"
    r")\b",
    re.IGNORECASE,
)


class DiscoveryProposalItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(..., min_length=4, max_length=255)
    target_subsystem: str = Field(..., min_length=2, max_length=128)
    target_files: list[str] = Field(default_factory=list)
    proposed_symbols: list[str] = Field(default_factory=list)
    target_parameters: list[str] = Field(default_factory=list)
    proposal_summary: str = Field(..., min_length=15)
    rationale: str = Field(..., min_length=10)
    task_type: Literal["feature", "behavior_change", "bug_fix", "refactor"] = "feature"
    acceptance_criteria_outline: list[str] = Field(..., min_length=1)
    test_strategy: str = Field(..., min_length=8)
    complexity_tier: Literal["low", "medium", "high"] = "medium"
    utility_rationale: str = Field(..., min_length=8)
    user_facing_behavior_addition: bool = True


class DiscoveryProposalBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidates: list[DiscoveryProposalItem] = Field(..., min_length=1)


def classify_non_feature_rejection(item: DiscoveryProposalItem) -> Optional[str]:
    """
    Deterministically reject bug-fix and pure-refactor proposals per competition rules.
    Returns DB novelty_status reason ('rejected_bug_fix' | 'rejected_refactor_only') or None.
    """
    if item.task_type == "bug_fix":
        return "rejected_bug_fix"
    if item.task_type == "refactor" or not item.user_facing_behavior_addition:
        return "rejected_refactor_only"

    combined = f"{item.title} {item.proposal_summary} {item.rationale}".strip()
    if _BUGFIX_PATTERNS.search(combined):
        return "rejected_bug_fix"
    if _REFACTOR_PATTERNS.search(combined):
        return "rejected_refactor_only"
    return None


def _candidate_key(title: str, subsystem: str) -> str:
    norm = re.sub(r"[^a-z0-9]+", "-", f"{subsystem}-{title}".lower()).strip("-")
    digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:10]
    return f"{norm[:96]}-{digest}"


class DiscoveryService:
    """Discovers subsystem-grounded feature opportunities via Phase 7 + Phase 8."""

    def __init__(
        self,
        *,
        gateway: LLMGateway,
        settings: Optional[Settings] = None,
    ) -> None:
        self.gateway = gateway
        self.settings = settings or gateway.settings or get_settings()

    def build_discovery_context(
        self,
        repo_query: RepoIntelligenceQuery,
    ) -> tuple[str, str]:
        """Collect diverse subsystem summaries and sanitized retrieved chunks for prompting."""
        subsystems = repo_query.list_subsystems(exclude_tests=True)[
            : int(self.settings.discovery_max_subsystems_per_prompt)
        ]
        sub_lines: list[str] = []
        for sub in subsystems:
            sub_lines.append(
                f"- {sub.name}: files={sub.module_paths[:6]}, "
                f"public_symbols={sub.public_api_count}, "
                f"mapped_tests={sub.test_file_count}, "
                f"extension_points={sub.extension_points[:5]}"
            )
        subsystems_ctx = "\n".join(sub_lines) or "No subsystems discovered."

        # Gather diverse public extension points + docs across subsystems
        chunks_out: list[str] = []
        per_sub = max(
            1,
            int(self.settings.discovery_max_retrieved_chunks) // max(1, len(subsystems)),
        )
        seen_ids: set[str] = set()
        for sub in subsystems:
            hits = repo_query.search(
                f"{sub.name} extension public option command group format completion",
                top_k=per_sub,
                subsystem=sub.name,
            )
            for h in hits:
                if h.chunk_id in seen_ids:
                    continue
                seen_ids.add(h.chunk_id)
                chunks_out.append(
                    wrap_untrusted_content(
                        h.content,
                        source=f"{h.file_path}:{h.start_line}-{h.end_line}",
                        label=f"{sub.name}:{h.chunk_type}",
                    )
                )
                if len(chunks_out) >= int(self.settings.discovery_max_retrieved_chunks):
                    break
            if len(chunks_out) >= int(self.settings.discovery_max_retrieved_chunks):
                break

        if not chunks_out:
            for doc in repo_query.snapshot.docs[:4]:
                chunks_out.append(
                    wrap_untrusted_content(
                        doc.content[:1500],
                        source=doc.file_path,
                        label=doc.source_type,
                    )
                )
        return subsystems_ctx, "\n\n".join(chunks_out)

    def score_candidate(
        self,
        item: DiscoveryProposalItem,
        *,
        repo_query: RepoIntelligenceQuery,
        prior_subsystems: list[str],
    ) -> tuple[float, dict[str, Any]]:
        """Explainable multi-dimension candidate quality rubric [0.0, 1.0]."""
        indexed_files = set(repo_query.snapshot.indexed_files)
        grounded_files = [f for f in item.target_files if f in indexed_files]

        # Utility [0..1]
        criteria_score = min(1.0, len(item.acceptance_criteria_outline) / 3.0)
        utility = 0.5 * (1.0 if item.user_facing_behavior_addition else 0.0) + 0.5 * criteria_score

        # Novelty prior [0..1]: penalize if proposed symbols already exist cleanly
        existing_hits = sum(
            1 for sym in item.proposed_symbols if repo_query.resolve_public_identifier(sym)
        )
        novelty_prior = max(0.0, 1.0 - (existing_hits / max(1, len(item.proposed_symbols))))

        # Testability [0..1]: existing test mappings on target files + clear strategy
        test_links = 0
        for fp in grounded_files:
            test_links += len(repo_query.get_tests_for_file(fp))
        testability = min(1.0, 0.4 + 0.15 * min(4, test_links) + (0.2 if len(item.test_strategy) >= 20 else 0.0))

        # Feasibility [0..1]: target files verified in index + focused blast radius
        if item.target_files:
            grounding_ratio = len(grounded_files) / len(item.target_files)
        else:
            grounding_ratio = 0.0
        radius_factor = 1.0 if 1 <= len(grounded_files) <= 5 else 0.6
        feasibility = round(grounding_ratio * radius_factor, 4)

        # Subsystem diversity [0..1]
        same_sub_count = prior_subsystems.count(item.target_subsystem)
        diversity = round(1.0 / (1.0 + same_sub_count), 4)

        weights = {
            "utility": float(self.settings.discovery_weight_utility),
            "novelty": float(self.settings.discovery_weight_novelty),
            "testability": float(self.settings.discovery_weight_testability),
            "feasibility": float(self.settings.discovery_weight_feasibility),
            "diversity": float(self.settings.discovery_weight_diversity),
        }
        w_sum = sum(weights.values()) or 1.0
        total = (
            weights["utility"] * utility
            + weights["novelty"] * novelty_prior
            + weights["testability"] * testability
            + weights["feasibility"] * feasibility
            + weights["diversity"] * diversity
        ) / w_sum

        breakdown = {
            "utility": round(utility, 4),
            "novelty_prior": round(novelty_prior, 4),
            "testability": round(testability, 4),
            "feasibility": round(feasibility, 4),
            "diversity": round(diversity, 4),
            "grounded_files": grounded_files,
            "missing_files": [f for f in item.target_files if f not in indexed_files],
            "proposed_symbols": list(item.proposed_symbols),
            "target_parameters": list(item.target_parameters),
            "complexity_tier": item.complexity_tier,
            "test_strategy": item.test_strategy,
            "weights": weights,
            "total_score": round(total, 4),
        }
        return round(total, 4), breakdown

    def discover_candidates(
        self,
        *,
        db: Session,
        job_id: str,
        project_id: str,
        owner_id: str,
        snapshot_id: Optional[str],
        release_ref: str,
        repo_query: RepoIntelligenceQuery,
    ) -> list[FeatureCandidate]:
        """Generate oversampled feature candidates grounded in repo intelligence and persist them."""
        oversample_count = max(
            int(self.settings.discovery_min_candidates),
            int(self.settings.discovery_candidate_oversample_count),
        )
        subsystems_ctx, retrieved_ctx = self.build_discovery_context(repo_query)
        tmpl = self.gateway.prompts.load("feature_discovery", version="1.0.0")
        sys_prompt, user_msg = tmpl.render(
            variables={
                "target_count": oversample_count,
                "repo_slug": repo_query.snapshot.repo_slug,
                "release_ref": release_ref,
                "commit_sha": repo_query.snapshot.commit_sha,
                "subsystems_context": subsystems_ctx,
                "retrieved_context": retrieved_ctx,
            }
        )

        llm_res = self.gateway.generate_structured(
            system_prompt=sys_prompt,
            user_message=user_msg,
            response_model=DiscoveryProposalBatch,
            prompt_id=tmpl.prompt_id,
            prompt_version=tmpl.version,
            db=db,
            job_id=job_id,
            project_id=project_id,
            owner_id=owner_id,
            stage_name="feature_opportunity_discovery",
        )
        batch: DiscoveryProposalBatch = llm_res.parsed  # type: ignore[assignment]

        persisted: list[FeatureCandidate] = []
        prior_subsystems: list[str] = []
        seen_keys: set[str] = set()

        for item in batch.candidates:
            ckey = _candidate_key(item.title, item.target_subsystem)
            if ckey in seen_keys:
                continue
            seen_keys.add(ckey)

            score, breakdown = self.score_candidate(
                item, repo_query=repo_query, prior_subsystems=prior_subsystems
            )
            non_feature_reason = classify_non_feature_rejection(item)
            initial_status = non_feature_reason or "pending"
            evidence: dict[str, Any] = {
                "proposed_symbols": list(item.proposed_symbols),
                "target_parameters": list(item.target_parameters),
                "grounded_files": breakdown["grounded_files"],
                "missing_files": breakdown["missing_files"],
                "complexity_tier": item.complexity_tier,
                "test_strategy": item.test_strategy,
                "utility_rationale": item.utility_rationale,
            }
            if non_feature_reason:
                evidence["pre_filter_rejection"] = non_feature_reason

            row = TaskRepository.create_candidate(
                db,
                job_id=job_id,
                snapshot_id=snapshot_id,
                candidate_key=ckey,
                title=item.title,
                target_subsystem=item.target_subsystem,
                target_files_json=list(item.target_files),
                proposal_summary=item.proposal_summary,
                rationale=item.rationale,
                acceptance_criteria_outline_json=list(item.acceptance_criteria_outline),
                task_type=item.task_type,
                novelty_status=initial_status,
                novelty_evidence_json=evidence,
                score_breakdown_json=breakdown,
                rank_score=score,
                selected_for_generation=False,
            )
            persisted.append(row)
            if non_feature_reason is None:
                prior_subsystems.append(item.target_subsystem)

        persisted.sort(key=lambda c: c.rank_score, reverse=True)
        return persisted

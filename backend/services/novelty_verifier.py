"""Multi-stage deterministic Novelty Verification Service (Phase 9 / DAG Stage 7)."""
from __future__ import annotations

import re
import subprocess  # nosec B404 - fixed argv list, shell=False, read-only git inspection
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from core.config import Settings, get_settings
from core.models import FeatureCandidate
from core.repositories import TaskRepository
from services.discovery_service import _BUGFIX_PATTERNS, _REFACTOR_PATTERNS
from services.llm import LLMGateway, wrap_untrusted_content
from services.repo_intelligence import RepoIntelligenceQuery, SymbolNode

# Canonical Phase 9 taxonomy constants
VERIFIED_NOVEL = "verified_novel"
REJECTED_EXISTING_FEATURE = "rejected_existing_feature"
REJECTED_DUPLICATE = "rejected_duplicate"
REJECTED_BUG_FIX = "rejected_bug_fix"
REJECTED_REFACTOR_ONLY = "rejected_refactor_only"
INSUFFICIENT_EVIDENCE = "insufficient_evidence"
NEEDS_REVIEW = "needs_review"

_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "from", "into", "that", "this", "when", "user",
        "click", "support", "option", "command", "feature", "add", "allow", "enable",
        "provide", "using", "based", "custom", "helper", "mode", "new", "api", "cli",
    }
)


class SemanticNoveltyAudit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    appears_already_implemented: bool = False
    confidence: float = Field(0.5, ge=0.0, le=1.0)
    explanation: str = ""
    matched_evidence: list[str] = Field(default_factory=list)


def _norm_ident(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _keywords(text: str) -> set[str]:
    toks: set[str] = set()
    for raw in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", text):
        low = raw.lower()
        if low not in _STOPWORDS:
            toks.add(low)
        for seg in raw.split("_"):
            if len(seg) >= 3 and seg.lower() not in _STOPWORDS:
                toks.add(seg.lower())
    return toks


def _extract_pascal_or_snake_candidates(text: str) -> list[str]:
    """Extract only identifiers introduced after creation verbs or backticks, not host targets like `for Command`."""
    out: list[str] = []
    # Backtick-quoted identifiers (e.g. `PowerShellComplete` or `custom_version_option`)
    out.extend(re.findall(r"`([A-Za-z_][A-Za-z0-9_]{2,})`", text))
    # Identifiers immediately following creation verbs
    for m in re.finditer(
        r"\b(?:add|introduce|implement|create|define|support)\s+(?:a\s+|an\s+|the\s+)?([A-Z][a-zA-Z0-9]{2,}|[a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b",
        text,
        re.IGNORECASE,
    ):
        out.append(m.group(1))
    seen: set[str] = set()
    unique: list[str] = []
    for sym in out:
        if sym not in seen:
            seen.add(sym)
            unique.append(sym)
    return unique


def _extract_call_param_assertions(text: str) -> list[tuple[str, str]]:
    """Extract `ClassName(param_name=...)` patterns from candidate title/summary."""
    pairs: list[tuple[str, str]] = []
    for m in re.finditer(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]+)\)", text):
        cls_name = m.group(1)
        args_str = m.group(2)
        for p_m in re.finditer(r"\b([a-z_][a-z0-9_]*)\s*=", args_str):
            pairs.append((cls_name, p_m.group(1)))
    return pairs


def _resolve_ancestor_parameters(sym: SymbolNode, graph) -> set[str]:
    """Collect parameter names declared on class methods + inherited base class __init__/methods."""
    params: set[str] = set()
    visited: set[str] = set()
    queue: list[SymbolNode] = [sym]

    while queue:
        cur = queue.pop(0)
        if cur.symbol_id in visited:
            continue
        visited.add(cur.symbol_id)
        for p in cur.parameters:
            params.add(p.name)
        for child in graph.symbols:
            if child.parent_symbol_id == cur.symbol_id:
                for p in child.parameters:
                    params.add(p.name)
        for base_name in cur.bases:
            tail = base_name.split(".")[-1].split("[")[0].strip()
            for base_sym in graph.find_symbol(tail):
                if base_sym.kind == "class":
                    queue.append(base_sym)
    return params


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


class NoveltyVerifier:
    """
    Executes multi-stage deterministic + bounded semantic novelty checks against:
    1. AST symbol & public API index (including inherited class parameters)
    2. CLI decorator / option / parameter signatures
    3. Indexed documentation, README, docstrings, and changelogs
    4. Read-only upstream post-baseline Git commits (never mutating baseline)
    5. Cross-candidate duplicate detection
    """

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        gateway: Optional[LLMGateway] = None,
    ) -> None:
        self.settings = settings or (gateway.settings if gateway else get_settings())
        self.gateway = gateway

    def _scan_post_baseline_git(
        self,
        *,
        repo_path: Optional[Path],
        baseline_commit_sha: str,
    ) -> tuple[list[dict[str, Any]], str]:
        """Read-only git log check for commits strictly after `baseline_commit_sha`."""
        if not self.settings.novelty_upstream_post_baseline_check:
            return [], "disabled"
        if repo_path is None or not (repo_path / ".git").exists():
            return [], "skipped_no_git_history"

        max_scans = int(self.settings.novelty_max_upstream_commits_scan)
        cmd = [
            self.settings.git_executable,
            "-C",
            str(repo_path),
            "log",
            "--all",
            f"--not",
            baseline_commit_sha,
            f"--max-count={max_scans}",
            "--name-only",
            "--pretty=format:__COMMIT__%H\t%s",
        ]
        try:
            proc = subprocess.run(  # nosec B603 - fixed git argv list, shell=False
                cmd,
                capture_output=True,
                text=True,
                timeout=int(self.settings.git_command_timeout_sec),
                check=False,
            )
        except Exception as exc:
            return [], f"error:{type(exc).__name__}"

        if proc.returncode != 0:
            return [], f"git_exit_{proc.returncode}"

        commits: list[dict[str, Any]] = []
        cur: Optional[dict[str, Any]] = None
        for line in proc.stdout.splitlines():
            if line.startswith("__COMMIT__"):
                if cur is not None:
                    commits.append(cur)
                rest = line[len("__COMMIT__") :]
                sha, _, subj = rest.partition("\t")
                cur = {"sha": sha.strip(), "subject": subj.strip(), "files": []}
            elif line.strip() and cur is not None:
                cur["files"].append(line.strip().replace("\\", "/"))
        if cur is not None:
            commits.append(cur)
        return commits, "checked"

    def verify_candidates(
        self,
        *,
        db: Session,
        candidates: list[FeatureCandidate],
        repo_query: RepoIntelligenceQuery,
        repo_path: Optional[Path] = None,
        job_id: Optional[str] = None,
        project_id: Optional[str] = None,
        owner_id: Optional[str] = None,
    ) -> list[FeatureCandidate]:
        """Verify all candidates deterministically, update DB statuses, and select diverse top-K."""
        upstream_commits, git_check_status = self._scan_post_baseline_git(
            repo_path=repo_path,
            baseline_commit_sha=repo_query.snapshot.commit_sha,
        )
        indexed_files = set(repo_query.snapshot.indexed_files)
        accepted_signatures: list[tuple[FeatureCandidate, set[str], set[str]]] = []

        ordered = sorted(candidates, key=lambda c: float(c.rank_score or 0.0), reverse=True)
        for cand in ordered:
            # Already flagged in Stage 6 as bug_fix / refactor -> verify & preserve rejection
            if cand.novelty_status in (REJECTED_BUG_FIX, REJECTED_REFACTOR_ONLY):
                TaskRepository.update_candidate_novelty(
                    db,
                    cand.id,
                    novelty_status=cand.novelty_status,
                    verification_checks_json={
                        "non_feature_guard": {"passed": False, "reason": cand.novelty_status}
                    },
                    selected_for_generation=False,
                )
                continue

            combined_text = f"{cand.title} {cand.proposal_summary} {cand.rationale}"
            if cand.task_type == "bug_fix" or _BUGFIX_PATTERNS.search(combined_text):
                TaskRepository.update_candidate_novelty(
                    db,
                    cand.id,
                    novelty_status=REJECTED_BUG_FIX,
                    novelty_evidence_json={
                        **dict(cand.novelty_evidence_json or {}),
                        "rejection_reason": "Matched bug-fix classification guard.",
                    },
                    verification_checks_json={"non_feature_guard": {"passed": False, "reason": REJECTED_BUG_FIX}},
                    selected_for_generation=False,
                )
                continue
            if cand.task_type == "refactor" or _REFACTOR_PATTERNS.search(combined_text):
                TaskRepository.update_candidate_novelty(
                    db,
                    cand.id,
                    novelty_status=REJECTED_REFACTOR_ONLY,
                    novelty_evidence_json={
                        **dict(cand.novelty_evidence_json or {}),
                        "rejection_reason": "Matched refactor-only classification guard.",
                    },
                    verification_checks_json={"non_feature_guard": {"passed": False, "reason": REJECTED_REFACTOR_ONLY}},
                    selected_for_generation=False,
                )
                continue

            # Evidence completeness check (never default missing evidence to VERIFIED_NOVEL!)
            grounded_files = [f for f in (cand.target_files_json or []) if f in indexed_files]
            if repo_query.snapshot.file_count == 0 or not repo_query.snapshot.symbols or not grounded_files:
                TaskRepository.update_candidate_novelty(
                    db,
                    cand.id,
                    novelty_status=INSUFFICIENT_EVIDENCE,
                    novelty_evidence_json={
                        **dict(cand.novelty_evidence_json or {}),
                        "rejection_reason": "Missing repository index coverage or grounded target files.",
                        "grounded_files": grounded_files,
                    },
                    verification_checks_json={
                        "evidence_completeness": {
                            "passed": False,
                            "index_file_count": repo_query.snapshot.file_count,
                            "grounded_files": grounded_files,
                        }
                    },
                    selected_for_generation=False,
                )
                continue

            ev_meta = dict(cand.novelty_evidence_json or {})
            proposed_symbols = list(ev_meta.get("proposed_symbols") or []) + _extract_pascal_or_snake_candidates(combined_text)
            proposed_symbols = list(dict.fromkeys(proposed_symbols))
            target_params = list(ev_meta.get("target_parameters") or [])

            checks: dict[str, Any] = {
                "non_feature_guard": {"passed": True},
                "evidence_completeness": {"passed": True, "grounded_files": grounded_files},
            }
            existing_matches: list[dict[str, str]] = []

            # Check 1: AST symbol & parameter match (only treat Class in `proposed_symbols` as pre-existing if it has no new target_parameters and is proposed as a brand-new class/function)
            for sym_name in proposed_symbols:
                if len(sym_name) < 4:
                    continue
                hits = repo_query.resolve_public_identifier(sym_name)
                if not hits:
                    # Also check normalized form without 'custom_' prefix (e.g. custom_version_option vs version_option)
                    stripped_prefix = re.sub(r"^(?:custom|enhanced|new|add)_", "", sym_name, flags=re.IGNORECASE)
                    if stripped_prefix != sym_name and len(stripped_prefix) >= 5:
                        hits = repo_query.resolve_public_identifier(stripped_prefix)
                for h in hits:
                    if not h.is_test:
                        # If `target_parameters` were supplied and symbol is an existing host class,
                        # let class+parameter check determine whether those parameters already exist!
                        if h.kind == "class" and target_params:
                            continue
                        existing_matches.append(
                            {
                                "check": "symbol_index",
                                "proposed": sym_name,
                                "existing_qualname": h.qualname,
                                "file_path": h.file_path,
                                "line": str(h.start_line),
                            }
                        )

            # Also check class(param=...) patterns & target_params against class + inherited parameters!
            call_pairs = _extract_call_param_assertions(combined_text)
            for cls_name, param_name in call_pairs:
                for cls_sym in repo_query.resolve_public_identifier(cls_name):
                    if cls_sym.kind == "class":
                        anc_params = _resolve_ancestor_parameters(cls_sym, repo_query.graph)
                        if param_name in anc_params:
                            existing_matches.append(
                                {
                                    "check": "class_parameter_index",
                                    "proposed": f"{cls_name}({param_name}=...)",
                                    "existing_qualname": cls_sym.qualname,
                                    "file_path": cls_sym.file_path,
                                    "line": str(cls_sym.start_line),
                                }
                            )
            for tp in target_params:
                for gf in grounded_files:
                    for sym in repo_query.graph.symbols_in_file(gf):
                        if sym.kind == "class":
                            anc_params = _resolve_ancestor_parameters(sym, repo_query.graph)
                            if tp in anc_params:
                                existing_matches.append(
                                    {
                                        "check": "target_file_class_parameter",
                                        "proposed": tp,
                                        "existing_qualname": sym.qualname,
                                        "file_path": sym.file_path,
                                        "line": str(sym.start_line),
                                    }
                                )

            checks["symbol_and_parameter_index"] = {
                "passed": len(existing_matches) == 0,
                "matches": existing_matches[:10],
            }

            # Check 2: Documentation & Changelog overlap
            doc_hits_evidence: list[dict[str, str]] = []
            title_kws = _keywords(cand.title)
            for doc in repo_query.snapshot.docs:
                related_low = {r.lower() for r in doc.related_symbols}
                for sym_name in proposed_symbols:
                    if sym_name.lower() in related_low or (
                        doc.source_type == "changelog"
                        and len(sym_name) >= 6
                        and sym_name.lower() in doc.content.lower()
                    ):
                        doc_hits_evidence.append(
                            {
                                "file_path": doc.file_path,
                                "source_type": doc.source_type,
                                "section": doc.section_heading,
                                "matched": sym_name,
                            }
                        )
            checks["docs_and_changelog_scan"] = {
                "passed": len(doc_hits_evidence) == 0,
                "matches": doc_hits_evidence[:10],
            }

            # Check 3: Post-baseline upstream Git history check
            git_matches: list[dict[str, str]] = []
            for c_info in upstream_commits:
                subj_low = c_info["subject"].lower()
                subj_kws = _keywords(c_info["subject"])
                sym_hit = any(len(s) >= 6 and s.lower() in subj_low for s in proposed_symbols)
                kw_sim = _jaccard(title_kws, subj_kws)
                if sym_hit or kw_sim >= 0.45:
                    git_matches.append(
                        {
                            "commit_sha": c_info["sha"],
                            "subject": c_info["subject"],
                            "similarity": f"{kw_sim:.2f}",
                        }
                    )
            git_failed = git_check_status.startswith("error:") or git_check_status.startswith("git_exit_")
            checks["post_baseline_upstream_git"] = {
                "status": git_check_status,
                "commits_scanned": len(upstream_commits),
                "passed": (len(git_matches) == 0) and (not git_failed),
                "matches": git_matches[:5],
            }

            if existing_matches or doc_hits_evidence or git_matches:
                TaskRepository.update_candidate_novelty(
                    db,
                    cand.id,
                    novelty_status=REJECTED_EXISTING_FEATURE,
                    novelty_evidence_json={
                        **ev_meta,
                        "existing_matches": existing_matches[:10],
                        "doc_matches": doc_hits_evidence[:10],
                        "upstream_git_matches": git_matches[:5],
                    },
                    verification_checks_json=checks,
                    selected_for_generation=False,
                )
                continue

            if git_failed:
                TaskRepository.update_candidate_novelty(
                    db,
                    cand.id,
                    novelty_status=NEEDS_REVIEW,
                    novelty_evidence_json={
                        **ev_meta,
                        "rejection_reason": f"Upstream git history verification failed ({git_check_status}); cannot certify post-baseline novelty.",
                    },
                    verification_checks_json=checks,
                    selected_for_generation=False,
                )
                continue

            # Check 4: Optional bounded semantic audit via LLMGateway if provided & docs have partial hits
            if self.gateway is not None:
                doc_snippets = repo_query.search_docs(f"{cand.title} {' '.join(proposed_symbols)}", limit=3)
                code_snippets = repo_query.search(f"{cand.title} {cand.target_subsystem}", top_k=3, subsystem=cand.target_subsystem)
                evidence_blocks = [
                    wrap_untrusted_content(d.content[:900], source=d.file_path, label=d.source_type)
                    for d in doc_snippets
                ] + [
                    wrap_untrusted_content(c.content[:900], source=c.file_path, label="code_chunk")
                    for c in code_snippets
                ]
                if evidence_blocks:
                    tmpl = self.gateway.prompts.load("novelty_assessment", version="1.0.0")
                    sys_p, usr_p = tmpl.render(
                        variables={
                            "candidate_title": cand.title,
                            "target_subsystem": cand.target_subsystem,
                            "proposal_summary": cand.proposal_summary,
                            "evidence_context": "\n\n".join(evidence_blocks),
                        }
                    )
                    audit_res = self.gateway.generate_structured(
                        system_prompt=sys_p,
                        user_message=usr_p,
                        response_model=SemanticNoveltyAudit,
                        prompt_id=tmpl.prompt_id,
                        prompt_version=tmpl.version,
                        db=db,
                        job_id=job_id,
                        project_id=project_id,
                        owner_id=owner_id,
                        stage_name="novelty_verification",
                    )
                    audit: SemanticNoveltyAudit = audit_res.parsed  # type: ignore[assignment]
                    checks["semantic_audit"] = audit.model_dump()
                    if audit.appears_already_implemented and audit.confidence >= 0.75:
                        TaskRepository.update_candidate_novelty(
                            db,
                            cand.id,
                            novelty_status=REJECTED_EXISTING_FEATURE,
                            novelty_evidence_json={
                                **ev_meta,
                                "semantic_audit": audit.model_dump(),
                            },
                            verification_checks_json=checks,
                            selected_for_generation=False,
                        )
                        continue

            # Check 5: Cross-candidate duplicate detection
            cand_kws = _keywords(f"{cand.title} {cand.proposal_summary}")
            cand_syms = {_norm_ident(s) for s in proposed_symbols if len(s) >= 4}
            dup_of: Optional[dict[str, Any]] = None
            thresh = float(self.settings.novelty_duplicate_similarity_threshold)
            for prev, prev_kws, prev_syms in accepted_signatures:
                kw_sim = _jaccard(cand_kws, prev_kws)
                sym_sim = _jaccard(cand_syms, prev_syms)
                combined_sim = max(kw_sim, (0.6 * kw_sim + 0.4 * sym_sim) if cand_syms and prev_syms else kw_sim)
                if combined_sim >= thresh or (
                    cand.target_subsystem == prev.target_subsystem
                    and set(cand.target_files_json) == set(prev.target_files_json)
                    and kw_sim >= (thresh * 0.75)
                ):
                    dup_of = {
                        "duplicate_of_candidate_id": str(prev.id),
                        "duplicate_of_title": prev.title,
                        "similarity": round(combined_sim, 4),
                    }
                    break
            checks["cross_candidate_dedup"] = {
                "passed": dup_of is None,
                "duplicate_of": dup_of,
            }
            if dup_of is not None:
                TaskRepository.update_candidate_novelty(
                    db,
                    cand.id,
                    novelty_status=REJECTED_DUPLICATE,
                    novelty_evidence_json={**ev_meta, **dup_of},
                    verification_checks_json=checks,
                    selected_for_generation=False,
                )
                continue

            accepted_signatures.append((cand, cand_kws, cand_syms))
            TaskRepository.update_candidate_novelty(
                db,
                cand.id,
                novelty_status=VERIFIED_NOVEL,
                novelty_evidence_json={**ev_meta, "verified_against_commit": repo_query.snapshot.commit_sha},
                verification_checks_json=checks,
                selected_for_generation=False,
            )

        # Final diverse selection of top `target_task_count` VERIFIED_NOVEL candidates
        novel_cands = [c for c in ordered if c.novelty_status == VERIFIED_NOVEL]
        target_k = int(self.settings.discovery_target_task_count)
        selected: list[FeatureCandidate] = []
        used_subsystems: set[str] = set()

        # Pass 1: One strongest verified candidate per unique subsystem
        for c in novel_cands:
            if len(selected) >= target_k:
                break
            if c.target_subsystem not in used_subsystems:
                used_subsystems.add(c.target_subsystem)
                selected.append(c)

        # Pass 2: Fill remaining slots up to target_k by descending score
        selected_ids = {c.id for c in selected}
        for c in novel_cands:
            if len(selected) >= target_k:
                break
            if c.id not in selected_ids:
                selected.append(c)
                selected_ids.add(c.id)

        for c in selected:
            TaskRepository.update_candidate_novelty(
                db,
                c.id,
                novelty_status=c.novelty_status,
                selected_for_generation=True,
            )

        return TaskRepository.list_candidates_for_job(db, ordered[0].job_id) if ordered else []

"""Multi-modal DiversityVerifier and optimal K-task selector (Phase 15)."""
from __future__ import annotations

import itertools
from typing import Any, Optional

from core.config import Settings, get_settings
from services.llm import LLMGateway
from services.quality.diversity_features import (
    TaskDiversityProfile,
    attach_optional_embeddings,
    compute_pair_metrics,
)
from services.quality.schemas import DiversityVerificationResult, PairwiseDiversityScore


class DiversityVerifier:
    """Computes pairwise multi-modal similarity and selects an optimal diverse task subset."""

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        gateway: Optional[LLMGateway] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.gateway = gateway

    def verify_and_select(
        self,
        *,
        profiles: list[TaskDiversityProfile],
        target_count: int = 5,
    ) -> DiversityVerificationResult:
        sim_max = float(self.settings.diversity_similarity_max)
        beh_max = float(self.settings.diversity_behavioral_overlap_max)
        min_subsystems = min(target_count, int(self.settings.diversity_min_subsystems))
        strategy = str(self.settings.diversity_selection_strategy or "exhaustive_optimal")

        sem_method = attach_optional_embeddings(profiles, gateway=self.gateway)

        pairwise: list[PairwiseDiversityScore] = []
        pair_map: dict[tuple[str, str], PairwiseDiversityScore] = {}
        for idx_a in range(len(profiles)):
            for idx_b in range(idx_a + 1, len(profiles)):
                a = profiles[idx_a]
                b = profiles[idx_b]
                m = compute_pair_metrics(
                    a,
                    b,
                    behavioral_overlap_max=beh_max,
                    semantic_method=sem_method,
                )
                expl = (
                    f"files={m['file_overlap']:.2f}, symbols={m['symbol_overlap']:.2f}, "
                    f"ast={m['structural_similarity']:.2f}, semantic={m['semantic_similarity']:.2f}, "
                    f"test_intent={m['test_intent_similarity']:.2f}, behavioral={m['behavioral_overlap']:.2f}"
                )
                score = PairwiseDiversityScore(
                    task_a_id=a.harbor_task_id,
                    task_b_id=b.harbor_task_id,
                    task_a_slug=a.task_slug,
                    task_b_slug=b.task_slug,
                    shared_files=m["shared_files"],
                    shared_symbols=m["shared_symbols"],
                    file_overlap=m["file_overlap"],
                    symbol_overlap=m["symbol_overlap"],
                    structural_similarity=m["structural_similarity"],
                    semantic_similarity=m["semantic_similarity"],
                    semantic_method=m["semantic_method"],
                    test_intent_similarity=m["test_intent_similarity"],
                    subsystem_overlap=m["subsystem_overlap"],
                    behavioral_overlap=m["behavioral_overlap"],
                    combined_similarity=m["combined_similarity"],
                    diversity_score=m["diversity_score"],
                    is_behavioral_duplicate=m["is_behavioral_duplicate"],
                    explanation=expl,
                )
                pairwise.append(score)
                pair_map[(a.harbor_task_id, b.harbor_task_id)] = score
                pair_map[(b.harbor_task_id, a.harbor_task_id)] = score

        if len(profiles) < target_count:
            return DiversityVerificationResult(
                passed=False,
                strategy=strategy,
                target_count=target_count,
                eligible_pool_count=len(profiles),
                selected_task_ids=[],
                selected_task_slugs=[],
                rejected_alternatives=[
                    {"task_id": p.harbor_task_id, "task_slug": p.task_slug, "reason": "insufficient_pool"}
                    for p in profiles
                ],
                pairwise_comparisons=pairwise,
                distinct_subsystems=sorted({p.subsystem for p in profiles}),
                max_selected_similarity=0.0,
                selection_rationale="Insufficient quality-accepted candidates to select required tasks.",
                failure_reasons=[
                    f"Required {target_count} quality-accepted tasks for diversity selection, found {len(profiles)}."
                ],
            )

        best_subset: Optional[tuple[TaskDiversityProfile, ...]] = None
        best_obj = -10**9
        best_max_sim = 1.0

        def _evaluate_subset(subset: tuple[TaskDiversityProfile, ...]) -> tuple[bool, float, float, list[str]]:
            errs: list[str] = []
            max_sim = 0.0
            sum_div = 0.0
            pairs_cnt = 0
            for i in range(len(subset)):
                for j in range(i + 1, len(subset)):
                    p = pair_map[(subset[i].harbor_task_id, subset[j].harbor_task_id)]
                    max_sim = max(max_sim, p.combined_similarity)
                    sum_div += p.diversity_score
                    pairs_cnt += 1
                    if p.is_behavioral_duplicate:
                        errs.append(
                            f"Behavioral duplicate pair: {p.task_a_slug} <-> {p.task_b_slug} (behavioral={p.behavioral_overlap:.2f})."
                        )
                    if p.combined_similarity > sim_max:
                        errs.append(
                            f"Similarity exceeded threshold: {p.task_a_slug} <-> {p.task_b_slug} ({p.combined_similarity:.2f} > {sim_max:.2f})."
                        )
            subsystems = {t.subsystem for t in subset}
            if len(subsystems) < min_subsystems:
                errs.append(
                    f"Distinct subsystems={len(subsystems)} < min_subsystems={min_subsystems}."
                )
            avg_q = sum(t.quality_score for t in subset) / len(subset)
            avg_m = sum(t.mutation_kill_rate for t in subset) / len(subset)
            avg_d = sum_div / max(1, pairs_cnt)
            obj = 0.45 * avg_q + 0.25 * avg_m + 0.30 * avg_d
            return len(errs) == 0, obj, max_sim, errs

        if strategy == "exhaustive_optimal" and len(profiles) <= 15:
            for combo in itertools.combinations(profiles, target_count):
                ok, obj, max_s, _ = _evaluate_subset(combo)
                if ok and obj > best_obj:
                    best_obj = obj
                    best_subset = combo
                    best_max_sim = max_s
        else:
            # Greedy Maximal Marginal Relevance respecting hard similarity/duplicate gates
            ordered = sorted(
                profiles,
                key=lambda p: (p.quality_score + p.mutation_kill_rate),
                reverse=True,
            )
            chosen: list[TaskDiversityProfile] = [ordered[0]]
            remaining = ordered[1:]
            while len(chosen) < target_count and remaining:
                best_cand = None
                best_cand_score = -10**9
                for cand in remaining:
                    viol = False
                    worst_sim = 0.0
                    for cur in chosen:
                        pr = pair_map[(cand.harbor_task_id, cur.harbor_task_id)]
                        if pr.is_behavioral_duplicate or pr.combined_similarity > sim_max:
                            viol = True
                            break
                        worst_sim = max(worst_sim, pr.combined_similarity)
                    if viol:
                        continue
                    sub_bonus = 0.2 if cand.subsystem not in {c.subsystem for c in chosen} else 0.0
                    mmr = 0.6 * cand.quality_score + 0.4 * (1.0 - worst_sim) + sub_bonus
                    if mmr > best_cand_score:
                        best_cand_score = mmr
                        best_cand = cand
                if best_cand is None:
                    break
                chosen.append(best_cand)
                remaining.remove(best_cand)
            if len(chosen) == target_count:
                tup = tuple(chosen)
                ok, obj, max_s, _ = _evaluate_subset(tup)
                if ok:
                    best_subset = tup
                    best_obj = obj
                    best_max_sim = max_s

        if best_subset is None:
            # Collect exact pairwise failure reasons across top candidates without lowering thresholds!
            top_combo = tuple(
                sorted(profiles, key=lambda p: p.quality_score, reverse=True)[:target_count]
            )
            _, _, max_s, reasons = _evaluate_subset(top_combo)
            return DiversityVerificationResult(
                passed=False,
                strategy=strategy,
                target_count=target_count,
                eligible_pool_count=len(profiles),
                selected_task_ids=[],
                selected_task_slugs=[],
                rejected_alternatives=[
                    {"task_id": p.harbor_task_id, "task_slug": p.task_slug, "reason": "no_valid_diverse_set"}
                    for p in profiles
                ],
                pairwise_comparisons=pairwise,
                distinct_subsystems=sorted({p.subsystem for p in profiles}),
                max_selected_similarity=max_s,
                selection_rationale="Failed diversity verification; thresholds never lowered.",
                failure_reasons=reasons or ["No 5-task subset satisfied pairwise diversity constraints."],
            )

        selected_ids = [t.harbor_task_id for t in best_subset]
        selected_set = set(selected_ids)
        selected_slugs = [t.task_slug for t in best_subset]
        distinct_subs = sorted({t.subsystem for t in best_subset})

        rejected_alts: list[dict[str, Any]] = []
        for prof in profiles:
            if prof.harbor_task_id in selected_set:
                continue
            max_vs_sel = max(
                pair_map[(prof.harbor_task_id, s.harbor_task_id)].combined_similarity
                for s in best_subset
            )
            rejected_alts.append(
                {
                    "task_id": prof.harbor_task_id,
                    "task_slug": prof.task_slug,
                    "quality_score": prof.quality_score,
                    "max_similarity_to_selected": round(max_vs_sel, 4),
                    "reason": "Outranked on joint quality/diversity objective or exceeded pairwise similarity.",
                }
            )

        rationale = (
            f"Selected {len(selected_ids)} distinct tasks via '{strategy}' across "
            f"{len(distinct_subs)} subsystems (max_pairwise_similarity={best_max_sim:.4f} <= {sim_max:.2f}, "
            f"joint_score={best_obj:.4f})."
        )
        return DiversityVerificationResult(
            passed=True,
            strategy=strategy,
            target_count=target_count,
            eligible_pool_count=len(profiles),
            selected_task_ids=selected_ids,
            selected_task_slugs=selected_slugs,
            rejected_alternatives=rejected_alts,
            pairwise_comparisons=pairwise,
            distinct_subsystems=distinct_subs,
            max_selected_similarity=best_max_sim,
            selection_rationale=rationale,
        )

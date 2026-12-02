# Optimal Five-Task Selection (Phase 15)

Implemented in [diversity_verifier.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/services/quality/diversity_verifier.py) and orchestrated in Stage 16 (`diversity_verification`) via [stage_handlers_phase15.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/worker/stage_handlers_phase15.py).

## Selection Constraints

1. Only `QualityReport` candidates with `verdict == "accepted"` enter the candidate pool (up to `settings.diversity_candidate_pool_limit`).
2. Subset size must equal `Project.target_task_count` (5 for competition benchmark jobs). Fewer accepted tasks fail Stage 16 cleanly.
3. No selected pair may satisfy `is_behavioral_duplicate == True` or `combined_similarity >= settings.diversity_similarity_max` (default `0.55`).
4. Distinct subsystems across the 5 chosen tasks must satisfy `len(distinct_subsystems) >= min(target_count, settings.diversity_min_subsystems)` (default `3`).

## Selection Strategies (`settings.diversity_selection_strategy`)

- `exhaustive_optimal` (default): evaluates valid `itertools.combinations(profiles, target_count)` tuples maximizing mean quality score and minimum pairwise `diversity_score` while enforcing duplicate, similarity, and subsystem bounds.
- `mmr_greedy`: Maximal Marginal Relevance selection over valid non-duplicate candidates.

Selected `HarborTask` records are marked `is_final_selected = True` (non-selected are `False`), and corresponding `QualityReport` rows record `selection_status` (`"selected"` vs `"rejected_diversity"` / `"rejected_quality"`), `diversity_score`, and `diversity_report_artifact_id`. Stage 16 persists `DIVERSITY_REPORT.json` and `DIVERSITY_REPORT.md` via `ArtifactStore`.

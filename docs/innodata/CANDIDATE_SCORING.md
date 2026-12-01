# Feature Candidate Scoring & Diversity Selection (Phase 9)

## 1. Explainable Multi-Dimension Scoring Rubric
Every discovered candidate receives an explainable score in `[0.0, 1.0]` stored in `FeatureCandidate.rank_score` and itemized in `FeatureCandidate.score_breakdown_json`, configured via [`Settings`](../../backend/core/config.py):

| Dimension | Default Weight | Signal Used |
|---|---|---|
| `utility` | `0.25` | User-facing behavior addition (`user_facing_behavior_addition`) + acceptance criteria depth |
| `novelty_prior` | `0.25` | Initial non-overlap ratio of `proposed_symbols` against `SymbolGraph` |
| `testability` | `0.20` | Mapped test density (`RepoIntelligenceQuery.get_tests_for_file`) + concrete `test_strategy` |
| `feasibility` | `0.15` | Target file grounding ratio inside `indexed_files` + bounded blast radius (`1–5` files) |
| `diversity` | `0.15` | Penalty factor `1 / (1 + prior_same_subsystem_count)` favoring broad subsystem spread |

---

## 2. Two-Pass Diversity Selection
After Stage 7 novelty verification filters candidates down to `VERIFIED_NOVEL`, `NoveltyVerifier` runs two-pass selection up to `Settings.discovery_target_task_count` (`5`):
1. **Pass 1 (Breadth)**: Pick the highest-scoring `VERIFIED_NOVEL` candidate per distinct `target_subsystem`.
2. **Pass 2 (Depth)**: Fill any remaining slots up to `target_task_count` by descending `rank_score`.

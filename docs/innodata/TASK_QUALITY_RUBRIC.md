# Task Quality Rubric (Phase 15)

Implemented in [quality_rubric.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/services/quality/quality_rubric.py) and [quality_assessor.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/services/quality/quality_assessor.py).

## 7 Evidence-Backed Dimensions

Weights are normalized dynamically via `normalized_rubric_weights(settings)` from `core/config.py`:

| Dimension | Config Weight Field | Default | Evidence Sources |
| --- | --- | --- | --- |
| `novelty` | `quality_weight_novelty` | `0.15` | `FeatureCandidate.novelty_status`, `rank_score` |
| `specification` | `quality_weight_specification` | `0.15` | `FeatureSpecification.leakage_check_passed`, `lint_status`, `clarity_score`, `immutable_locked` |
| `implementation` | `quality_weight_implementation` | `0.15` | `ReferencePatch.git_apply_clean`, `sast_passed`, `verification_status`, `files_changed_json`, `lines_added` |
| `test_quality` | `quality_weight_test_quality` | `0.20` | `TestSuite.offline_policy_passed`, `differential_status`, `fail_to_pass_json`, `pass_to_pass_json` |
| `mutation` | `quality_weight_mutation` | `0.15` | Real `MutationReportPayload` counts & `mutation_kill_rate` |
| `realism` | `quality_weight_realism` | `0.10` | `FeatureCandidate.task_type`, subsystem scope, diff footprint |
| `reproducibility` | `quality_weight_reproducibility` | `0.10` | `HarborTask.lint_passed`, `ValidationRun` `nop` (`0.0`) and `oracle` (`1.0`) results |

## Critical Fail-Closed Overrides

Regardless of weighted average against `settings.quality_min_acceptance_score` (default `0.70`, `quality_rubric_version="project-rubric-v1"`), a task is forced `verdict="rejected"` if any critical gate fails:
- Missing or non-passed `nop` (`reward != 0.0`) or `oracle` (`reward != 1.0`) Harbor validation.
- `ReferencePatch.sast_passed` is `False` or `TestSuite.offline_policy_passed` is `False`.
- `FeatureSpecification.leakage_check_passed` is `False`.
- `mutation_kill_rate is None` or `mutation_kill_rate < settings.mutation_min_kill_rate`.
- `HarborTask.lint_passed` is `False`.

All `QualityReport` rows record `rubric_version`, `mutation_threshold_version`, `mutation_threshold`, per-dimension breakdown (`rubric_breakdown_json`), `evidence_refs_json`, and `overall_score`.

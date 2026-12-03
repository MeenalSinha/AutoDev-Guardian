# Phase 14–17 Mutation Testing, Quality & Diversity Audit

**Audit Branch:** `repotask-forge-phases-14-17-audit`

## 1. Module Consolidation
- `backend/services/mutation_tester.py`, `backend/services/quality_assessor.py`, and `backend/services/diversity_verifier.py` are pure compatibility re-exports pointing to `services.quality.*` with zero divergent duplicate logic.

## 2. Mutation Score Integrity (`backend/services/quality/`)
- **Patch-Scoped Deterministic Mutants (`mutation_operators.py`):** `parse_diff_added_lines` and `_TargetedMutator` (`generate_mutants_for_patched_workspace`) scope mutations deterministically using `mutation_seed` to added/modified lines in the reference patch.
- **Strict 7-State Classification (`mutation_classifier.py`):** `classify_mutant_execution` distinguishes `KILLED`, `SURVIVED`, `INVALID`, `EQUIVALENT`, `TIMED_OUT`, `INFRASTRUCTURE_ERROR`, and `UNRESOLVED`:
  - `INFRASTRUCTURE_ERROR`, `BLOCKED`, `CANCELLED` -> `INFRASTRUCTURE_ERROR` (never `KILLED`).
  - `TIMED_OUT` -> `TIMED_OUT` (never `KILLED`).
  - `__RTF_MUTANT_INSTALL_FAILED__=1` or `rc_marker == 2` -> `INVALID` (never `KILLED`).
  - `counts.errors > 0 and counts.failed == 0 and counts.passed == 0` (pytest collection / `ImportError`) -> `INVALID` (never `KILLED`).
- **Denominator Integrity:** `compute_mutation_kill_rate` computes `KILLED / (KILLED + SURVIVED)` and returns `None` (`NULL`) when `denom == 0` — never `1.0` (`100%`).

## 3. Quality Rubric & Diversity Verification
- **Quality Rubric (`quality_assessor.py`):** 7-dimension weighted rubric (`0.15 / 0.15 / 0.15 / 0.20 / 0.15 / 0.10 / 0.10`, threshold `0.70`, `project-rubric-v1`) with fail-closed critical overrides (`lint_passed`, `harbor_task.status == "packaged"`, NOP/ORACLE/mutation integrity).
- **Diversity (`diversity_verifier.py`, `diversity_features.py`):** `exhaustive_optimal` and `mmr_greedy` subset selection enforcing `0.55` max pairwise similarity and behavioral duplicate rejection, failing transparently when `< 5` tasks pass.

## 4. Executed Verification
| Suite | Scope | Result | Environment Note |
|---|---|---|---|
| `test_phase15_mutation_tester.py -k "not real_docker"` | AST operators + 7-state classifier + null-denom | **2 passed, 1 deselected in 2.07s** | `real_docker` deselected (`com.docker.service` Stopped) |
| `test_phase15_quality_assessor.py` | Weighted rubric + critical overrides | **1 passed** | Included in 3 passed in 108.55s |
| `test_phase15_diversity_verifier.py` | Behavioral duplicate & 5-task selection | **1 passed** | Included in 3 passed in 108.55s |
| `test_phase15_e2e_quality.py` | Coordinator Stages 15–16 & Stage 17 block | **1 passed** | Included in 3 passed in 108.55s |

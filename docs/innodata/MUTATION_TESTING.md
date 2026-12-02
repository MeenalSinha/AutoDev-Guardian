# Mutation Testing Architecture (Phase 15)

## Overview

Phase 15 introduces real patch-scoped AST mutation testing in [mutation_tester.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/services/quality/mutation_tester.py) (re-exported via [services/mutation_tester.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/services/mutation_tester.py)). Mutation testing evaluates whether each packaged Harbor task's feature tests genuinely detect behavioral changes in the task's reference patch rather than passing on tautological assertions.

## Execution Model

1. **Patch-Scoped AST Operators ([mutation_operators.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/services/quality/mutation_operators.py)):**
   - Parses unified diff added lines (`parse_diff_added_lines`) so mutations target only newly added or modified feature logic, not unrelated upstream repository lines.
   - Supports deterministic AST transforms configured by `settings.mutation_operators` with `settings.mutation_seed` and `settings.mutation_max_attempts_per_task`.
2. **Per-Mutant Isolated Docker Execution ([mutation_runner.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/services/quality/mutation_runner.py)):**
   - Prepares a disposable baseline clone at the task's verified `base_commit` and applies the `ReferencePatch`.
   - For each generated `MutantSpec`, creates a fresh temporary workspace inside `PathManager.temp_root`, overlays the single mutated file and feature test suite, and invokes `ExecutionRunner.run_command` inside a `--network=none`, non-root Docker container.
   - Runs editable install (`python -m pip install --user --no-build-isolation --no-deps --no-index -e .`). On install failure, the container exits early emitting `__RTF_MUTANT_INSTALL_FAILED__=1` and `__RTF_MUTANT_RC__=2` without executing `pytest`, preventing false `KILLED` classifications from import errors.
3. **Strict 7-State Classification & Formula ([mutation_classifier.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/services/quality/mutation_classifier.py)):**
   - Classifications: `KILLED`, `SURVIVED`, `INVALID`, `EQUIVALENT`, `TIMED_OUT`, `INFRASTRUCTURE_ERROR`, `UNRESOLVED`.
   - Formula: `mutation_kill_rate = KILLED / (KILLED + SURVIVED)`.
   - `INFRASTRUCTURE_ERROR`, `INVALID`, `EQUIVALENT`, `TIMED_OUT`, and `UNRESOLVED` are excluded from the denominator. When `KILLED + SURVIVED == 0`, `mutation_kill_rate` is `None` (`NULL` in `QualityReport`) and `accepted` is `False` (never inflated to `1.0`).
4. **Calibrated Threshold Policy (`project_calibrated_non_official`):**
   - `settings.mutation_min_kill_rate` (default `0.60`, version `project-calibrated-v1`) is a project-calibrated threshold — no official Innodata competition numeric mutation cutoff is claimed.
5. **Artifacts & Persistence:**
   - Persists `{slug}_MUTATION_REPORT.json`, `{slug}_MUTATION_REPORT.md`, and bounded mutant snapshots via `ArtifactStore`, plus numeric counts and kill rate on `QualityReport`.

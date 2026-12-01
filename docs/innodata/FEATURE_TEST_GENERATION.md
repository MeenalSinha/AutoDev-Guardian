# Phase 12 — Independent Feature Test Generation (`TestGenerator`)

## Spec-Only Independence Guarantee (DAG Stage 10: `feature_test_generation`)
- **Zero Patch Leakage**: `_build_spec_only_context(...)` supplies ONLY the approved `FeatureSpecification` (`instruction.md`), acceptance criteria outline, public API signatures from `RepoIntelligenceQuery.public_symbols(...)`, and up to 2 baseline test files for idiomatic test conventions. `ReferencePatch` diffs and implementation code are excluded from test generation prompts.
- **Criteria Traceability**: Every generated `test_*` suite produces a verified `criteria_mapping` linking each specification requirement/edge case to concrete AST-discovered `test_*` functions.
- **Baseline Fail-Before-Patch Invariant**: In an isolated disposable copy inside `ExecutionRunner` (Docker `--network=none`, non-root UID 10001), generated tests MUST:
  1. Collect cleanly via `pytest --collect-only -q` with zero syntax/collection errors.
  2. Fail behaviorally on the unpatched baseline repository (`counts.failed > 0` or setup failure after clean collection), preventing tautological or vacuously passing tests.
- **Bounded Repair Loop**: Failed drafts are archived in `ArtifactStore` (`validation_log`) inside `selection_report_json["attempt_history"]` and repaired up to `Settings.testgen_max_repair_attempts`.

# Phase 12 — Impact-Based Regression Test Selection (`RegressionSelector`)

Implemented in [regression_selector.py](../../backend/services/regression_selector.py) for DAG Stage 11 (`regression_test_selection`):

1. **Verified Inventory Source**: Loads existing pytest nodeids ONLY from a verified `BaselineVerification` (`status="passed"`) `nodeids_artifact_id` belonging to the exact `RepositorySnapshot`. Never synthesizes or guesses existing test names.
2. **Impact Prioritization**:
   - Direct test mappings via `RepoIntelligenceQuery.get_tests_for_file(...)` across `ReferencePatch.files_changed_json`, weighted by `TestConfidenceTier` (`DIRECT_IMPORT`: 1.0, `EXPLICIT_SYMBOL_REFERENCE`: 0.9, `CALL_RELATIONSHIP`: 0.8, `MODULE_CONVENTION`: 0.6, `HEURISTIC_MATCH`: 0.4).
   - Transitive dependency impact via `SymbolGraph.impact_radius(...)` (`impacted_symbols` and `impacted_files`).
3. **Bounded Selection & Rationale Persistence**: Selects between `Settings.regression_min_tests` and `Settings.regression_max_tests` deterministic baseline nodeids, persisting per-nodeid selection reasoning in `TestSuite.selection_report_json`.

# Static Test-to-Source Mapping (Phase 7)

## 1. Purpose
[`test_mapper.py`](../../backend/services/repo_intelligence/test_mapper.py) computes bidirectional relationships between test files/functions and production source files/symbols purely from static AST inspection—without running pytest or executing target repository tests.

This supports:
- Subsystem test coverage estimation during Feature Opportunity Discovery (Stage 6).
- Existing behavior lookup during Novelty Verification (Stage 7).
- Regression and impact context (and lays deterministic groundwork for Phase 12 regression selection).

---

## 2. Explicit Confidence Tiers

| Tier | Description | Source Signal |
|---|---|---|
| `DIRECT_IMPORT` | Test module or function explicitly imports a source module/symbol | AST `Import` / `ImportFrom` edge into production `SymbolNode` |
| `EXPLICIT_SYMBOL_REFERENCE` | Test subclasses, decorates, uses, or invokes a uniquely resolved production symbol | `CONFIRMED_STATIC_REFERENCE` non-import edge |
| `CALL_RELATIONSHIP` | Test body invokes a call target resolved to production symbols | Call-expression AST edge (`POSSIBLE_REFERENCE`) |
| `MODULE_CONVENTION` | Filename convention matching `tests/test_<mod>.py` or `<mod>_test.py` -> `<mod>.py` | File stem alignment |
| `HEURISTIC_MATCH` | Token overlap fallback when a test file lacks direct AST/convention edges | Normalized stem token overlap (>=3 chars) |

Links are queryable bidirectionally via `RepoIntelligenceQuery.get_tests_for_file`, `get_tests_for_symbol`, and `get_sources_for_test`.

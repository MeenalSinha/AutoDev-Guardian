# Specification Linter & Clarity Scoring (Phase 10)

## 1. Overview
[`SpecLinter`](../../backend/services/spec_linter.py) provides deterministic, non-AI quality and anti-leakage verification over rendered `instruction.md` artifacts before downstream patch/test generation (Phases 11–12).

---

## 2. Deterministic Validation Rules

| Rule ID | Check Description | Severity |
|---|---|---|
| `LEAK_HIDDEN_TEST` | Rejects `def test_...`, `import pytest`, `@pytest.mark.*`, `tests/test_*.py`, and pytest nodeids | `error` |
| `LEAK_REFERENCE_PATCH` | Rejects unified diff headers (`diff --git`, `--- a/`, `+++ b/`, `@@ ... @@`) | `error` |
| `LEAK_VERIFIER_INTERNALS` | Rejects configurable verifier markers (`Settings.spec_forbidden_path_markers`) | `error` |
| `LEAK_INTERNAL_ARTIFACT_PATH` | Rejects `/app/var/...` and internal UUID storage paths | `error` |
| `MISSING_SECTIONS` | Enforces all required structural headings (Problem Statement, Requirements/API, Edge Cases, Compatibility/Non-Goals, Acceptance Criteria) | `error` |
| `INSUFFICIENT_ACCEPTANCE_CRITERIA` / `INSUFFICIENT_EDGE_CASES` | Enforces minimum configurable criteria (`spec_min_acceptance_criteria`) and edge case (`spec_min_edge_cases`) counts | `error` |
| `VAGUE_SPEC_LANGUAGE` | Flags placeholder strings (`TBD`, `TODO`, `FIXME`, `as appropriate`, etc.) | `error` |
| `UNGROUNDED_EXISTING_SYMBOL` | Warns when referenced baseline symbols do not resolve in `RepoIntelligenceQuery` | `warning` |

---

## 3. Clarity Score Formula
`clarity_score` (`0.0–1.0`, itemized in `clarity_breakdown`) weights:
`0.20 * structure_completeness + 0.20 * api_precision + 0.20 * acceptance_criteria_specificity + 0.15 * edge_case_coverage + 0.10 * non_vagueness + 0.15 * leakage_cleanliness`.

A specification passes only when zero error findings exist, `leakage_check_passed == True`, and `clarity_score >= Settings.spec_min_clarity_score` (default `0.70`).

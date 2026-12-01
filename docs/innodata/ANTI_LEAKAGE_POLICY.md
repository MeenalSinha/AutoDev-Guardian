# Benchmark Task Anti-Leakage Policy (Phase 10)

Harbor coding tasks must evaluate an autonomous solver strictly on objective engineering specifications without disclosing hidden test implementations or verifier oracle internals.

## Strictly Forbidden in `instruction.md`
1. Hidden test function definitions (`def test_...`), `pytest` assertions/fixtures, test file paths (`tests/test_*.py`), or pytest nodeids (`::test_...`).
2. Unified diffs, reference implementation patches, or patch file references (`solution.patch`, `reference.patch`).
3. Verifier and runtime harness internals (`/logs/verifier`, `reward.txt`, `fail_to_pass.json`, `pass_to_pass.json`, `/app/var/...`, internal artifact paths).

## Explicitly Permitted in `instruction.md`
- Clear problem motivation and behavioral specifications.
- Public class, method, CLI option/argument, exception, and return-type contracts.
- Concise public API / CLI usage examples demonstrating expected input/output behavior without referencing hidden pytest suites or internal diffs.

Policy markers are centrally configurable via `Settings.spec_forbidden_path_markers` and deterministically enforced by [`SpecLinter`](../../backend/services/spec_linter.py).

# Bounded ORACLE Reference-Patch Repair Workflow

Implemented in [harbor_repair.py](../../backend/services/harbor_repair.py).

## Eligibility Classification (`classify_failure`)

Repair is permitted **only** when:
1. Prior Harbor NOP validation passed cleanly (`status == "passed"`, `reward == 0.0`, `exception_type is None`).
2. Harbor ORACLE validation finished normally with a finite numeric reward `< 1.0` (e.g., `oracle_feature_failure` or `regression_failed`).

Repair is strictly **prohibited** on:
- Infrastructure crashes, timeouts, cancellations (`status == "crashed"` or `reward is None`).
- Harbor `exception_info` / `VerifierOutputParseError` / collection errors.
- Missing verifier evidence or invalid/missing NOP validation.

## Immutable Versioning & Full Revalidation Loop

Bounded by `Settings.harbor_oracle_max_repair_attempts` (default `2`):
1. Synthesizes an updated implementation plan and verified `ReferencePatch` through Phase 11 `PatchGenerator`, keeping the original `FeatureSpecification` and `TestSuite` feature tests (`fail_to_pass` / `pass_to_pass`) unchanged.
2. Re-runs Phase 12 `DifferentialValidator` against the unchanged test suite.
3. Packages a brand-new immutable `HarborTask` (`task_version = v1 + 1`, never mutating or overwriting `v1`).
4. Runs **both** real Harbor NOP (`reward == 0.0`) and real Harbor ORACLE (`reward == 1.0`) against the newly packaged `HarborTask` version before accepting the repair.

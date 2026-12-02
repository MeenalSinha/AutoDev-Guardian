# Harbor Reward & Exception Classification Policy

Implemented in `HarborResultParser` and `HarborRewardValidator` ([harbor_validator.py](../../backend/services/harbor_validator.py)).

## Strict Evaluation Rules

1. **NOP Mode (`-a nop`)**
   - Required to pass: `status == "passed"`, finite numeric `reward == 0.0`, `exception_info is None`, `verifier/test-stdout.txt` present without pytest collection errors, and baseline regression exit code `p2p_exit_code == 0` (when recorded in `verifier_details.json`).
   - Any `reward > 0.0` fails (`status = "failed"`, `failure_case = "Case_A_feature_already_exists_or_weak_tests"`).
   - Any regression failure during NOP fails or marks crashed (`p2p_exit_code >= 2`).

2. **ORACLE Mode (`-a oracle`)**
   - Prerequisite: Same `HarborTask` version must already have a passed NOP `ValidationRun` (`reward == 0.0`, `exception_type is None`).
   - Required to pass: `status == "passed"`, exact numeric `reward == 1.0`, `exception_info is None`, and both feature + regression suites passing cleanly.
   - Any finite reward `< 1.0` (e.g. `0.5`) fails (`status = "failed"`, `failure_case = "oracle_feature_failure"`).

3. **Crash & Null Reward Preservation (Never Converted to 0.0)**
   - Harbor `0.25.0` raises `VerifierOutputParseError` into `result.json["exception_info"]` whenever `reward` is `null`.
   - `HarborResultParser` rejects missing/empty/malformed JSON, `NaN`/`Infinity`, booleans/strings, multiple `-k 1` trial directories, and missing `verifier/test-stdout.txt`.
   - All crashes, timeouts, cancellations, non-null `exception_info`, and pytest collection errors are persisted as `ValidationRun(status="crashed", reward=None)` and are **never** converted to numeric `0.0`.

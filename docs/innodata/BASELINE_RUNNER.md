# Baseline Runner Contract & Result Persistence (Phase 5 + Phase 6)

## 1. Zero-Host-Execution Guarantee

Implemented in [baseline_service.py](../../backend/services/baseline_service.py):

- `BaselineRunner.verify_baseline(...)` requires a container executor (`ContainerExecutorProtocol`, implemented by Phase 6 `ExecutionRunner`).
- If `execution_runner is None`, `BaselineRunner` never runs `pip`, `pytest`, `npm`, or `ctest` via host `subprocess`. It persists `BaselineVerification(status="blocked", failure_classification="INFRASTRUCTURE_ERROR")` and returns cleanly.

## 2. Deterministic Execution & Parsing Flow

1. Inside the hardened `--network=none` Docker container (`ExecutionRunner.execute_baseline`), the workspace copy is installed in editable mode to bounded ephemeral `/tmp/pybase` using offline flags:
   - `python -m pip install --user --no-build-isolation --no-deps --no-index -e .`
2. Node IDs are collected cleanly via `pytest --basetemp=.rtf_tmp --collect-only -q`.
3. The full suite runs with `pytest --basetemp=.rtf_tmp -q --junitxml=.rtf_junit.xml`.
4. Note that pytest uses `--basetemp=.rtf_tmp` inside the ephemeral writable `/workspace` copy rather than `/tmp` so `/tmp` remains mounted `noexec` while tests such as Click's pager executable stub tests run safely without container rootfs writes.
5. `parse_pytest_junit_xml` uses `defusedxml.ElementTree` (preventing CWE-20 XXE/entity attacks from untrusted repository outputs) combined with stdout `deselected` counts (`parse_pytest_summary_line`).
6. Node IDs (`validation_log`) and the structured baseline report JSON ([BASELINE_TEST_RESULTS.json](./BASELINE_TEST_RESULTS.json)) are persisted in SHA-256 `ArtifactStore` and linked to `BaselineVerification` + `ExecutionRun`.

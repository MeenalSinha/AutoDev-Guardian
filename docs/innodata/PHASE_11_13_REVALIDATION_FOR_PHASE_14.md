# Phases 11–13 Independent Revalidation Gate for Phase 14

**Date:** 2026-12-02  
**Branch:** `repotask-forge-phase-14` (branched from verified `repotask-forge-phases-11-13-audit` @ `a6e4fd8`)  
**Revalidation Gate Status:** **PASS** *(All Phases 11–13 components, Click `8.5.1` upstream commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`, PostgreSQL 16 + Alembic `0004_phases_11_13_tasks`, Docker builds, and Harbor `0.25.0` CLI/SDK compatibility independently verified prior to starting Phase 14).*

---

## 1. Revalidation Checklist Summary

| Component | Verification Status | Evidence |
|---|---|---|
| **Baseline & Preservation** | **PASS** | Upstream `pallets/click` tag `8.5.1` verified (`cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`); branch `repotask-forge-phase-14` isolates Phase 14 work cleanly. |
| **Phase 11 — Reference Patch Generation & Verification** | **PASS** | `test_phase11_patch_verifier.py` + `test_phase11_patch_generator.py`: **7 passed**; path traversal, executable modes, renames, duplicates, baseline-delta AST, LF `solve.sh`, and concurrency-safe versioning verified. |
| **Phase 12 — Feature & Regression Tests + Differential Validation** | **PASS** | `test_phase12_test_generator.py` + `test_phase12_regression_and_differential.py`: **5 passed**; spec-only prompting (diff hidden), baseline `--collect-only`, official reward formula (`0.0` regression fail, `passed/total`, `null` crash), and collision protection verified. |
| **Phase 13 — Harbor Packaging (`0.25.0`)** | **PASS** | `test_phase13_harbor_packager.py`: **4 passed**; `harbor` `0.25.0` CLI & SDK match, `_verify_clean_baseline_checkout`, immutable `{task_slug}_v{version}` paths, deterministic `gzip(..., mtime=0)` archives, `Task.is_valid_dir()`, `harbor lint --json`, and real `docker build` (`sha256:4fdb461fa1ebc6d70130982e9f9faa0eed63163b1c25fe40c66e111eff3926d3`) verified. |
| **Five-Task Click `8.5.1` Packages (Stages 1–12)** | **PASS** | `test_e2e_phases_1_to_12_real_click_docker_and_harbor_lint`: **1 passed** (`1097.94s`); `test_postgresql_alembic_0004_and_phases_11_to_13_live_stack`: **1 passed** (`316.53s`) producing 5 validated tasks (`format_help_json`, `NushellComplete`, `DurationParamType`, `format_terminal_link`, `format_unknown_option_suggestions`), leaving Stage 13 (`nop_validation`) ready for Phase 14. |
| **Existing Phase 14 Schema & DAG Foundation** | **PASS** | Inspected `ValidationRun` & `TaskRepository.record_validation_run()` (`entities.py`, `core_repos.py`), `STAGE_DEFINITIONS` (`dag.py`), `harbor.models.trial.result.TrialResult`, `harbor.models.trial.paths.TrialPaths`, and `harbor.environments.docker.DockerEnvironment`. |

---

## 2. Architecture Decisions Derived From Harbor `0.25.0` Inspection

1. **Trial Result & Path Layout:** Harbor `0.25.0` `harbor run -p <task_dir> -a <nop|oracle> -k 1 -o <out_dir> --job-name <run_name> --no-delete -y` writes `<out_dir>/<run_name>/result.json` (job-level summary) and `<out_dir>/<run_name>/<trial_name>/result.json` (`TrialResult`), `trial.log`, `verifier/test-stdout.txt`, `verifier/test-stderr.txt`, `verifier/reward.json`, `verifier/reward.txt`, and `agent/oracle.txt` (ORACLE mode). Note: Harbor `Verifier._parse_reward_json` treats `{"reward": null}` as `VerifierOutputParseError` -> `verifier_result = null` with `exception_info` populated cleanly.
2. **Compose Project Container Ownership:** Harbor `DockerEnvironment` names every trial's Docker Compose project `_sanitize_docker_compose_project_name(f"{trial_name}__env")` (and `__verifier__...` if separate), setting label `com.docker.compose.project` on its containers. `HarborContainerCleanup` can identify and remove ONLY containers whose `com.docker.compose.project` matches that exact trial's sanitized project prefix, never touching unrelated containers or running global prune.
3. **ValidationRun Extensions & DAG Order:** Extend `ValidationRun` via Alembic `0005_phase14_validation_runs` with trial/job/attempt/exit_code/cleanup_status/container_ids/validation_metadata fields (reusing the single canonical `validation_runs` table), and order `oracle_validation` cleanly downstream of `nop_validation` (`harbor_task_packaging -> nop_validation -> oracle_validation -> task_quality_assessment`) so ORACLE acceptance never bypasses NOP validation.

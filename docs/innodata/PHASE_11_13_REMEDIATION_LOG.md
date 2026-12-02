# Phases 11–13 Audit Remediation Log

All remediations below were implemented on audit branch `repotask-forge-phases-11-13-audit` after reproducing each defect against the codebase.

1. **[`backend/services/offline_policy.py`](../../backend/services/offline_policy.py):**
   - Extended `_is_tautological_test_body` to detect `assert not False`, `assert True is True`, `assert 1 != 2`, and `ast.AsyncFunctionDef` tests.
   - Blocked `getattr(..., "eval" | "exec" | "__import__" | "system" | "popen" | "Popen")` obfuscated calls.
2. **[`backend/services/patch_verifier.py`](../../backend/services/patch_verifier.py):**
   - Hardened `_validate_relpath` with case-insensitive `forbidden_prefixes` matching and `//` UNC rejection.
   - Hardened `parse_and_check_unified_diff` to reject duplicate file diff sections, `rename`/`copy` headers, `deleted file mode`, and any non-`100644` file mode (`100755`, `120000`, `160000`).
   - Added 40-char hex `base_commit` validation and post-apply `actual_paths == set(files_changed)` verification in `verify_patch`.
3. **[`backend/services/patch_generator.py`](../../backend/services/patch_generator.py):**
   - Added 40-char hex `base_commit` and `spec.candidate_id == candidate.id` / `candidate.job_id == job_id` verification.
   - Added `_create_patch_with_retry` (`db.begin_nested()` + `IntegrityError` retry) for concurrency-safe `ReferencePatch` version allocation.
4. **[`backend/services/test_generator.py`](../../backend/services/test_generator.py):**
   - Added `_create_suite_with_retry` (`db.begin_nested()` + `IntegrityError` retry) for concurrency-safe `TestSuite` version allocation.
   - Added baseline test filename collision avoidance (`_{cand_id[:6]}` suffixing when `(repo_path / "tests" / safe_filename).exists()`).
5. **[`backend/services/differential_validator.py`](../../backend/services/differential_validator.py):**
   - Updated `render_harbor_test_sh` to emit `--junitxml` and compute exact Harbor reward (`0.0` on regression fail, `passed_f2p / total_f2p` on valid run, `null` in `reward.json` with no numeric `reward.txt` on crash/collection error/malformed XML).
   - Updated `DifferentialValidator` to return `Optional[float]` rewards, classify crashes separately (`status="crashed", reward_computed=None`), and label outputs unambiguously as `NOP_EQUIVALENT` / `ORACLE_EQUIVALENT`.
6. **[`backend/services/harbor_packager.py`](../../backend/services/harbor_packager.py):**
   - Added `_verify_clean_baseline_checkout` (`git rev-parse HEAD == base_commit`, empty `git status --porcelain --untracked-files=all`, zero symlinks) before copying `environment/repo` with `symlinks=True`.
   - Updated `build_task_toml` to strictly validate 40-char `base_commit`, allowlisted `repo_slug`, and non-empty `license_spdx`.
   - Replaced destructive `shutil.rmtree(final_dir)` with immutable versioned directories `{task_slug}_v{task_version}` and savepoint/`IntegrityError` DB persistence + cleanup compensation.
   - Replaced baseline test `unlink()` with explicit `HarborPackagingError` on generated or baseline test collisions.
   - Enforced Harbor `0.25.x` CLI & SDK version check and non-empty `harbor lint --json` output validation.
   - Fixed `_create_deterministic_targz` to pass `gzip.GzipFile(..., mtime=0)` and enforce configurable `max_archive_bytes`.
7. **[`backend/worker/stage_handlers_phase11_13.py`](../../backend/worker/stage_handlers_phase11_13.py):**
   - Removed silent `"pallets/click"` and `"BSD-3-Clause"` fallbacks across Stages 9, 10, and 12; resolved `acq.get("slug") or acq.get("repo_slug")`; enforced `target_k >= 5` competition task count; extracted `summary_art_id` inside the DB session block.
8. **Regression Tests Added:**
   - `backend/tests/test_phase11_patch_verifier.py::test_patch_verifier_audit_hardening_modes_renames_duplicates_and_sha`
   - `backend/tests/test_phase12_regression_and_differential.py::test_differential_reward_partial_regression_failure_and_crash_null`
   - `backend/tests/test_phase13_harbor_packager.py::test_packager_audit_baseline_integrity_version_immutability_collisions_and_determinism`

# Phases 11–13 Comprehensive Independent Debugging & Audit Report

**Audit Date:** 2026-12-02  
**Audit Branch:** `repotask-forge-phases-11-13-audit` (branched from `repotask-forge-phases-11-13` @ `7d3201070820fcd18c2d557fccdd688e7e8228d0`)  
**Target Competition Baseline:** `pallets/click` tag `8.5.1` (`refs/tags/8.5.1^{}` independently verified upstream as `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`)  
**Audit Verdict:** **PASS WITH WARNINGS** *(All Critical/High defects fixed and verified across SQLite, PostgreSQL 16 + Alembic `0004`, Redis 7 + Celery, Docker Engine, Harbor `0.25.0` CLI/SDK, and real `pallets/click` `8.5.1` 5-task E2E; live paid external LLM API calls remain unverified without external keys and Stage 13 `nop_validation` onward remains intentionally `BLOCKED` as Phase 14 scope.)*

---

## 1. Initial Audit Checklist & Final Verification Matrix

| Area | Checklist Item | Initial Audit Status | Final Status | Notes & Evidence |
|---|---|---|---|---|
| **Preservation** | Clean git branch `repotask-forge-phases-11-13-audit` preserving `main` & `repotask-forge-phases-11-13` | PASS | **PASS** | Branched cleanly from `7d3201070820fcd18c2d557fccdd688e7e8228d0`. |
| **Upstream Baseline** | Independent upstream `pallets/click` `8.5.1` SHA verification | PASS | **PASS** | `git ls-remote --tags https://github.com/pallets/click.git "8.5.1*"` -> `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`. |
| **Phases 7–10 Gate** | Revalidate Stages 5–8 before Phase 11–13 remediation | PASS | **PASS** | `22 passed, 1 deselected` (`not postgresql`). |
| **Phase 11 (Stage 9)** | `PatchGenerator`, `PatchVerifier`, path/mode/rename/duplicate-diff security, baseline-delta AST, `solve.sh` | PARTIAL | **PASS** | Fixed duplicate diff entries, executable mode (`100755`), rename/copy rejection, case-insensitive prefix matching, `actual_paths` check, 40-char SHA check, concurrency-safe versioning, and Stage 9 `slug`/`repo_slug` resolution (`7 passed`). |
| **Phase 12 (Stages 10–11)** | `TestGenerator` spec-only prompting, baseline collection, `RegressionSelector`, `DifferentialValidator`, `test.sh` reward policy | PARTIAL | **PASS** | Fixed official reward formula (`0.0` regression fail, `1.0` full pass, `passed/total` partial pass, `null` crash), baseline test collision protection, `NOP_EQUIVALENT`/`ORACLE_EQUIVALENT` labeling, `AsyncFunctionDef` + `getattr` AST policy (`5 passed`). |
| **Phase 13 (Stage 12)** | `HarborPackager` `0.25.0` compliance, baseline cleanliness, version immutability, symlink safety, deterministic `.tar.gz`, `harbor lint` | FAIL | **PASS** | Fixed Priority 1 dirty/mismatched HEAD checkout blind copy, Priority 2 `shutil.rmtree` overwriting `v1` on `v2`, symlink dereferencing, baseline test `unlink()`, empty-output lint false positive, gzip wall-clock `mtime` non-determinism, and Stage 12 silent fallbacks (`4 passed` + real `docker build` + real Click `8.5.1` 5-task E2E). |
| **Stage 13+ Boundary** | Stage 13 (`nop_validation`) onward blocked cleanly | PASS | **PASS** | Confirmed `classification == "BLOCKED"` at `nop_validation`. |

---

## 2. Phase-by-Phase Findings Summary

### Phase 11 Findings
- `parse_and_check_unified_diff()` previously allowed duplicate `diff --git` sections for the same file, executable mode `100755`, `rename`/`copy` headers, and case-sensitive prefix checks; `verify_patch()` collected `actual_paths` from `git status --porcelain` without asserting `actual_paths == set(files_changed)` or validating `base_commit` format.
- `PatchGenerator` lacked savepoint/`IntegrityError` retry protection for concurrent version allocation and referenced a nonexistent `spec.job_id` check until corrected to `candidate.job_id`.
- `stage_handlers_phase11_13.py` Stage 9 fell back to `"pallets/click"` when `acq.get("repo_slug")` was missing because real Stage 1 emits `"slug"`.

### Phase 12 Findings
- `render_harbor_test_sh()` and `DifferentialValidator._run_subset_in_docker()` previously computed only binary `0`/`1` rewards instead of the official `passed_f2p / total_f2p` formula (`0.0` on any regression failure, `null` on crash/collection error/malformed XML).
- `TestGenerator` could collide with existing `tests/<name>.py` files in the baseline repo; `ASTPolicyChecker` omitted `ast.AsyncFunctionDef`, `assert not False`, and `getattr(__builtins__, ...)` dynamic eval/import checks.

### Phase 13 Findings
- **Priority 1 (Baseline Integrity):** `HarborPackager.package_task()` previously copied `repo_path` without verifying `git rev-parse HEAD == base_commit` or `git status --porcelain` cleanliness, and Stage 12 had silent `"pallets/click"` / `"BSD-3-Clause"` fallbacks.
- **Priority 2 (Version Immutability):** `HarborPackager.package_task()` previously used `final_dir = target_parent / task_slug` and `shutil.rmtree(final_dir)` before `os.replace`, destroying prior validated versions on retry.
- **Symlinks, Collisions, Lint & Determinism:** `shutil.copytree` defaulted to `symlinks=False` (dereferencing symlinks), generated tests unlinked colliding baseline tests, `run_harbor_lint()` did not verify Harbor `0.25.x` CLI/SDK compatibility or reject empty stdout, and `tarfile.open(..., mode="w:gz")` embedded wall-clock gzip `MTIME`.

All confirmed defects were fixed, covered by new regression tests, and verified end-to-end. Detailed defect records appear in [`PHASE_11_13_AUDIT_SECURITY_FINDINGS.md`](./PHASE_11_13_AUDIT_SECURITY_FINDINGS.md) and [`PHASE_11_13_REMEDIATION_LOG.md`](./PHASE_11_13_REMEDIATION_LOG.md).

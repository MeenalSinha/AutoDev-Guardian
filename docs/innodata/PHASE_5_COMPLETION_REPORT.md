# Phase 5 Completion Report — Safe Git Acquisition, Identity Verification & Baseline Runner

**Status:** COMPLETE  
**Branch:** `repotask-forge-phases-4-6`  
**Verification Date:** 2026-12-01

## 1. Implemented Deliverables

1. **Repository Acquisition, Cleanliness, Identity & Commit Selection** ([repo_service.py](../../backend/services/repo_service.py))
   - `RepoAcquirer`: enforces competition allowlist (`pallets/click`, `colinhacks/zod`, `open-source-parsers/jsoncpp`), canonical HTTPS GitHub URLs, `PathManager` containment under `REPO_STORAGE_ROOT`, allowlisted `git` subcommands (`shell=False`), stripped environment variables, size quotas (`MAX_REPO_SIZE_MB`), and Windows read-only `.git` cleanup (`_safe_rmtree`). Local mirror fixtures are strictly blocked when `APP_ENV=production` or without `allow_local_fixture=True`, and API payloads reject internal fixture override keys.
   - `CleanRepoVerifier`: verifies worktree validity, single `origin` remote match, `git fsck --no-dangling`, clean `git status --porcelain=v1` (zero dirty/untracked files), zero unexpected submodules, and zero symlink/junction escapes.
   - `RepositoryIdentityVerifier`: verifies `LICENSE.txt` / `LICENSE` SPDX text (`BSD-3-Clause`, `MIT`), static package metadata (`pyproject.toml`, `package.json`, `CMakeLists.txt`), version extraction without importing untrusted code, and test framework presence (`pytest`, `vitest`, `ctest`).
   - `CommitSelector`: rejects flag-injection refs (`validate_git_ref_input`), rejects pre-release/RC/dev tags unless `ALLOW_PRERELEASE_BASELINE=true`, dynamically resolves stable tags (`git rev-parse refs/tags/<tag>^{commit}`), captures tag object SHA and commit timestamp, archives verified commits to SHA-256 `ArtifactStore`, and persists idempotent `RepositorySnapshot` records (`persist_verified_snapshot`).

2. **Baseline Verification Service & DAG Stages 1–4** ([baseline_service.py](../../backend/services/baseline_service.py), [stage_handlers.py](../../backend/worker/stage_handlers.py))
   - `BaselineRunner`: enforces fail-closed isolation (never executes untrusted repo code on the host; marks `status="blocked"` / `INFRASTRUCTURE_ERROR` if `ExecutionRunner` is unavailable), parses `pytest --collect-only` and JUnit XML safely with `defusedxml`, stores node IDs and `BASELINE_TEST_RESULTS.json` in `ArtifactStore`, and records `BaselineVerification`.
   - Stages 1–4 (`repo_acquisition`, `identity_verification`, `stable_commit_selection`, `baseline_test_verification`) are registered on `DEFAULT_STAGE_REGISTRY`.

## 2. Live Verification Evidence (`pallets/click` `8.5.1`)

Executed end-to-end against live `https://github.com/pallets/click.git`, live PostgreSQL 16, and hardened Docker runner (`repotask-forge/python-click-runner:3.12`):
- **Resolved Git Ref:** `8.5.1`
- **Resolved Commit SHA:** `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`
- **Tag Object SHA:** `57292a92a56908efe3fd1e5bfaaea4a658181aa8`
- **Package Version:** `8.5.1` (`BSD-3-Clause`)
- **Isolated Container Baseline Result (`docs/innodata/BASELINE_TEST_RESULTS.json`):** `passed=2434`, `failed=0`, `skipped=24`, `xfailed=1`, `deselected=31000`, `total_collected=2459`, `duration_sec=25.042` ([BASELINE_TEST_RESULTS.json](./BASELINE_TEST_RESULTS.json)).
- **Stages Completed:** Stages 1–4 `completed`; Stage 5 (`repository_intelligence`) stopped transparently with `BLOCKED` (Phase 7+).

## 3. Automated Tests

- `tests/test_phase5_repo_acquisition.py`: **5 passed** (offline bare-Git fixture acquisition, dirty/tamper rejection, pre-release/flag-injection rejection, size quota cleanup, host execution block, `defusedxml` JUnit + nodeid parsers).
- `tests/test_phase5_6_e2e_click.py`: **1 passed** (full coordinator Stages 1–4 -> Docker `ExecutionRunner` -> PostgreSQL/SQLite + ArtifactStore persistence).

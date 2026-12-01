# Repository Acquisition, Verification & Snapshot Pipeline (Phase 5)

## 1. Security & Determinism Architecture

Implemented in [repo_service.py](../../backend/services/repo_service.py) and [repo_allowlist.py](../../backend/core/repo_allowlist.py):

1. **Allowlist & Canonical URL Enforcement**: All target identifiers resolve via `validate_repository_identity` against [config/repositories.yaml](../../config/repositories.yaml). Only `pallets/click`, `colinhacks/zod`, and `open-source-parsers/jsoncpp` HTTPS URLs are permitted. Non-HTTPS schemes, userinfo URLs, and arbitrary hosts fail closed (`RepoAcquisitionError`).
2. **Subprocess & Environment Hardening**: `run_git_command` invokes `git` directly via argument lists (`shell=False`), restricts subcommands to `ALLOWED_GIT_OPERATIONS`, enforces `GIT_COMMAND_TIMEOUT_SEC`, and strips secrets (`GIT_TERMINAL_PROMPT=0`, no API/DB/JWT environment variables).
3. **Filesystem Isolation**: Clones land exclusively under `REPO_STORAGE_ROOT/<owner>/<name>/<scope>` validated by `PathManager`. Size quotas (`MAX_REPO_SIZE_MB`) are enforced after checkout, and `_safe_rmtree` clears read-only `.git` object attributes on cleanup.

## 2. Four-Step Verification Sequence

1. **Stage 1 (`repo_acquisition`)**: Clones cleanly with tags (`git clone --tags -- <url> <dir>`), fetches tags cleanly, verifies size budget.
2. **Stage 2 (`identity_verification`)**:
   - `CleanRepoVerifier`: confirms single `origin` remote URL, `git fsck --no-dangling`, empty `git status --porcelain=v1 --untracked-files=all`, zero submodules, and zero symlink/junction escapes outside repo root.
   - `RepositoryIdentityVerifier`: parses static package metadata (`pyproject.toml` + AST version inspection for Click, `package.json` for Zod, `CMakeLists.txt` for JsonCpp) and validates `LICENSE.txt` / `LICENSE` text against `expected_license_spdx`.
3. **Stage 3 (`stable_commit_selection`)**:
   - `CommitSelector`: validates git ref syntax (`validate_git_ref_input`), rejects pre-release/alpha/beta/rc/dev tags unless `ALLOW_PRERELEASE_BASELINE=true`, resolves `<ref>^{commit}` dynamically via `git rev-parse`, extracts `tag_object_sha` and UTC commit timestamp, re-verifies clean/identity state at checkout, archives commit via `git archive --format=tar.gz` into `ArtifactStore`, and records idempotent `RepositorySnapshot`.
4. **Stage 4 (`baseline_test_verification`)**: Delegates install and test verification exclusively to [baseline_service.py](../../backend/services/baseline_service.py) + Phase 6 `ExecutionRunner`.

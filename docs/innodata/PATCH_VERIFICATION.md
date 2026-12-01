# Phase 11 — Reference Patch Verification (`PatchVerifier`)

Every candidate patch passes a multi-stage verification pipeline inside `backend/services/patch_verifier.py` before being marked `verification_status="passed"`:

1. **Static Diff Safety & Structural Checks (`parse_and_check_unified_diff`)**:
   - Rejects empty diffs, NUL bytes, oversized diffs (`patch_max_bytes`, `patch_max_diff_lines`, `patch_max_files`), binary diffs (`GIT binary patch`), symlink/gitlink modes (`120xxx`, `160xxx`), file deletions (`+++ /dev/null`), and zero-change patches.
   - Enforces POSIX relative path hygiene (rejects `..`, backslashes `\`, leading `/`, Windows drive letters) and `patch_forbidden_path_prefixes` (`.git/`, `tests/`, `test/`, `.github/`, `solution/`, `environment/`, `.env`).
2. **Disposable Git Clone Isolation**:
   - Clones the baseline repository read-only into an ephemeral `PathManager.get_temp_dir(...)` directory under `TEMP_ROOT` and checks out `base_commit` detached. Baseline snapshot directories are **never mutated**.
   - Runs `git apply --check --verbose` followed by `git apply --whitespace=nowarn` (`shell=False`, `GIT_TERMINAL_PROMPT=0`).
3. **AST Offline & Security SAST (`ASTPolicyChecker`)**:
   - Parses every changed/added `.py` file with `ast.parse` and enforces `patch_forbidden_imports`, `patch_forbidden_calls`, and offline URL checks.
4. **Harbor `solve.sh` Roundtrip Check (`validate_solve_sh`)**:
   - Confirms LF-only bytes (zero `\r`), `#!/usr/bin/env bash`, `set -euo pipefail`, and SHA-256 identity between the embedded heredoc diff and `reference.patch`.
5. **Containerized Syntax Verification (`ExecutionRunner`)**:
   - Runs `python -m py_compile ...` (or `compileall`) inside the hardened Docker `ExecutionRunner` container (`--network=none`, `--cap-drop=ALL`, non-root UID 10001). Distinguishes `INFRASTRUCTURE_ERROR` when Docker is unavailable.

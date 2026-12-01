# Security Audit & Findings Report — Phases 11–13

**Audit Scope:** Reference patch static/AST safety, disposable clone & path traversal controls, container non-root offline execution, visibility isolation (`instruction.md` vs hidden tests/solution), Harbor `0.25.0` lint security compliance, Bandit SAST, and API ownership checks across Phases 11–13.

---

## 1. Threat Controls & Mitigations Verified

| Control Area | Mechanism Implemented | Verification Evidence |
|---|---|---|
| **Path Traversal & Forbidden File Modification** | [`parse_and_check_unified_diff`](../../backend/services/patch_verifier.py) validates POSIX normalization, rejects `..`, `/...` absolute paths, symlinks (`120000`), binary diffs, and `PATCH_FORBIDDEN_PATH_PREFIXES` (`.git/`, `tests/`, `.github/`, `solution/`, `environment/`, `.env`). | `test_phase11_patch_verifier.py::test_static_diff_rejects_security_and_path_violations` |
| **Offline & Injection AST Policy (Patches & Feature Tests)** | [`ASTPolicyChecker`](../../backend/services/offline_policy.py) parses Python AST without executing code and blocks forbidden network/install/exec imports (`socket`, `urllib`, `requests`, `httpx`, `pip`, etc.), dangerous calls (`eval`, `exec`, `os.system`, `subprocess.*`), and `__import__` obfuscation. `PatchVerifier` enforces baseline-delta enforcement; `TestGenerator` additionally rejects tautologies and enforces `TESTGEN_MIN_TEST_FUNCTIONS`. | `test_phase11_patch_verifier.py` (`4 passed`), `test_phase12_test_generator.py` (`2 passed`) |
| **Patch Diff Hiding During Test Generation** | Stage 10 [`TestGenerator`](../../backend/services/test_generator.py) builds prompts exclusively from `FeatureSpecification` + baseline `RepoIntelligenceQuery` symbols/excerpts (`patch_diff` never supplied to LLM). | `test_phase12_test_generator.py::test_testgen_rejects_network_tautology_repairs_and_hides_patch_diff` |
| **Ephemeral Non-Root Offline Container Execution** | Patch syntax checks, baseline test failures, and differential regression runs execute inside Docker via `ExecutionRunner` with `--network=none`, read-only rootfs, non-root `UID 10001`, memory/CPU/PID limits, and zero `pip` downloads (`--no-index`). | `test_phase6_execution_runner.py` (`2 passed`), `test_e2e_phases_1_to_12_real_click_docker_and_harbor_lint` (`1 passed`) |
| **Agent Visibility & Solution/Test Isolation** | [`HarborPackager`](../../backend/services/harbor_packager.py) scans `instruction.md` and `environment/` payloads via byte-exact visibility verification to reject leaked `solution/solve.sh` diff content, `tests/` test snippets, or `/logs/verifier/` markers before emitting `.tar.gz` bundles. | `test_phase13_harbor_packager.py::test_visibility_checker_rejects_leaks` |
| **Harbor `0.25.0` Container & Dependency Lint Rules** | `environment/Dockerfile` uses digest-pinned `HARBOR_BASE_DOCKER_IMAGE` (`@sha256:...` -> satisfies `unpinned-image`), non-root `USER rtf` (`UID 10001` -> satisfies `root-agent`), and offline test install (`unpinned-python-dependency`), validated with `TaskConfig.model_validate_toml` (`1.4`), `Task.is_valid_dir()`, and `harbor lint --json`. | `test_phase13_harbor_packager.py` (`3 passed`) |
| **Host Script Permissions (`B103`)** | On-disk `solve.sh` and `tests/test.sh` use restrictive `0o700` permissions while tar archive export preserves executable `0o755` inside the container package. | Verified via `bandit -ll` exit `0` |
| **Tenant Isolation on New API Endpoints** | `GET /api/jobs/{id}/patches*`, `/test-suites*`, and `/harbor-tasks*` enforce `require_active_user` + `authorize_job(...)` and return HTTP `404` on cross-user access. | `test_phase13_harbor_packager.py` & API ownership routes |

---

## 2. Static SAST Scan Result (`bandit`)

- **Command:** `python -m bandit -r backend/api backend/core backend/worker backend/services -ll`
- **Outcome:** **Exit `0`**
- **Scope Scanned:** `21,922` lines across `backend/api`, `backend/core`, `backend/worker`, `backend/services` (`0` files skipped).
- **Findings:** `0` High, `0` Medium (`55` Low severity items outside `-ll` threshold).

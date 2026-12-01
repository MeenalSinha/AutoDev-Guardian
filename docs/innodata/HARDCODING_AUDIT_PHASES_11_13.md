# Hardcoding & Configuration Audit — Phases 11–13

**Scope:** Runtime modules introduced or updated across Phases 11, 12, and 13 (`backend/services/offline_policy.py`, `backend/services/patch_verifier.py`, `backend/services/patch_generator.py`, `backend/services/test_generator.py`, `backend/services/regression_selector.py`, `backend/services/differential_validator.py`, `backend/services/harbor_packager.py`, `backend/worker/stage_handlers_phase11_13.py`).

---

## 1. Automated Pattern Scan Result

Scanned the 8 Phases 11–13 runtime files for embedded credentials, provider model names, `@sha256` digests, Windows host paths, or `/tmp/` scratch paths:

```python
pat = re.compile(r"ghp_|sk-[A-Za-z0-9]|AIza|C:\\\\|/tmp/|gpt-4|gemini-2|claude-|@sha256")
```

- **Credential / Key / Model / Host-Path / Digest Hits:** **0**
- **Container-Internal Scratch Path Matches (`9` lines total across 3 files):**
  - [`test_generator.py`](../../backend/services/test_generator.py) & [`differential_validator.py`](../../backend/services/differential_validator.py): `/tmp/pybase` (`PYTHONUSERBASE`), `/tmp/install.log`, and `/tmp/rtf_f2p` / `/tmp/rtf_p2p` (`pytest --basetemp`), which execute solely inside isolated ephemeral non-root Docker/Harbor Linux containers (`RUNNER_TMPFS_SIZE` `/tmp` mount).
  - [`harbor_packager.py`](../../backend/services/harbor_packager.py): container image name prefix `repotask-forge/{task_slug}` (metadata task identifier; runtime base Docker image & digest come from `Settings.harbor_base_docker_image`).

---

## 2. Externalized Phases 11–13 Configuration Matrix

All Phases 11–13 thresholds, timeouts, denylists, and packaging parameters are externalized on `Settings` in [`config.py`](../../backend/core/config.py) and documented in [`CONFIGURATION_REFERENCE.md`](./CONFIGURATION_REFERENCE.md):

| Stage / Service | Settings Prefix | Key Configurable Fields |
|---|---|---|
| **Stage 9 (`PatchGenerator` / `PatchVerifier`)** | `PATCH_*` | `PATCH_MAX_REPAIR_ATTEMPTS`, `PATCH_MAX_BYTES`, `PATCH_MAX_FILES`, `PATCH_MAX_DIFF_LINES`, `PATCH_CONTEXT_TOP_K`, `PATCH_CONTEXT_MAX_FILE_BYTES`, `PATCH_SYNTAX_CHECK_TIMEOUT_SEC`, `PATCH_REQUIRE_CLEAN_GIT_APPLY`, `PATCH_FORBIDDEN_PATH_PREFIXES`, `PATCH_FORBIDDEN_IMPORTS`, `PATCH_FORBIDDEN_CALLS` |
| **Stage 10 (`TestGenerator`)** | `TESTGEN_*` | `TESTGEN_MAX_REPAIR_ATTEMPTS`, `TESTGEN_MAX_FILE_BYTES`, `TESTGEN_EXECUTION_TIMEOUT_SEC`, `TESTGEN_MIN_TEST_FUNCTIONS`, `TESTGEN_FORBIDDEN_IMPORTS`, `TESTGEN_FORBIDDEN_CALLS` |
| **Stage 11 (`RegressionSelector` / `DifferentialValidator`)** | `REGRESSION_*` | `REGRESSION_MIN_TESTS`, `REGRESSION_MAX_TESTS`, `REGRESSION_TIMEOUT_SEC` |
| **Stage 12 (`HarborPackager`)** | `HARBOR_*` | `HARBOR_OUTPUT_ROOT`, `HARBOR_CLI_EXECUTABLE`, `HARBOR_SCHEMA_VERSION`, `HARBOR_BASE_DOCKER_IMAGE`, `HARBOR_RUNNER_DOCKERFILE_USER`, `HARBOR_RUNNER_UID`, `HARBOR_RUNNER_GID`, `HARBOR_VERIFIER_ENVIRONMENT_MODE`, `HARBOR_LINT_IGNORED_RULES`, `HARBOR_LINT_TIMEOUT_SEC`, `HARBOR_MAX_TASKS_PER_JOB` |
| **Prompt Templates** | `LLM_PROMPTS_DIR` | External YAML prompts [`implementation_plan_v1.yaml`](../../backend/services/llm/prompts/implementation_plan_v1.yaml), [`reference_patch_v1.yaml`](../../backend/services/llm/prompts/reference_patch_v1.yaml), [`feature_test_generation_v1.yaml`](../../backend/services/llm/prompts/feature_test_generation_v1.yaml) |

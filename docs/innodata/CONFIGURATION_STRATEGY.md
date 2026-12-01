# Configuration Strategy & Hardcoding Audit

## 1. Hardcoding Audit of Existing AutoDev-Guardian

Inspection of AutoDev-Guardian revealed extensive hardcoded operational assumptions that violate RepoTask Forge's configuration principles:

| Category | Current Hardcoded Value | Exact Location(s) | Problem |
|---|---|---|---|
| **AI Model & Provider** | `HF_MODEL = "mistralai/Mistral-7B-Instruct-v0.3"`, `"model": "mistral"`, `OLLAMA_URL` read at import time | `backend/core/mistral_client.py:22-23,54` | Cannot switch providers (OpenAI, Gemini, Anthropic, vLLM) or models without code edits. |
| **Silent Demo Mode** | `DEMO_MODE` defaults to `"true"` and silently triggers `_demo_mock()` even when `"false"` if providers fail | `backend/core/mistral_client.py:27,35-48`; `backend/main.py:106` | Unsafe default for production; hides real integration failures. |
| **Authentication Secrets** | `JWT_SECRET_KEY` defaults to `"CHANGE_ME_IN_PRODUCTION_..."`, `DEFAULT_ADMIN_PASSWORD` defaults to `"AdminPass123!"` | `backend/core/auth.py:33-36,186`; `frontend/src/pages/Login.js:78` | Allows predictable JWT forgery and default-credential login if misconfigured. |
| **Dotenv Discovery** | `load_dotenv(override=False)` without explicit path | `backend/main.py:16` | Walks up parent dirs into user home (`C:\Users\<user>\.env`), causing `PermissionError` in sandbox and non-deterministic config. |
| **Repository & Requirements** | `_DEFAULT_REQUIREMENTS` hardcoded 8 outdated packages; `_KNOWN_CVES` hardcoded 10 packages; no repo URL/allowlist config | `backend/agents/dependency_agent.py:27-74` | Operates on static template rather than configurable target repositories. |
| **Docker & Execution Limits** | Hardcoded `"autodev-guardian/service:latest"`, `image_size_mb: 142.3`, `timeout=30` / `timeout=20` / `timeout=120`, `http://localhost:8080`, `256m`/`0.5` CPU | `backend/agents/deployment_agent.py:56,115-122`; `test_runner.py:101,159`; `research_agent.py:109`; `sandbox/Dockerfile:6` | Cannot tune timeouts, base images, or resource limits per environment or target repository. |
| **Pipeline Stages & Iteration Counts** | Hardcoded 7-stage dict in `PipelineState`; hardcoded `num_iterations=4` in `orchestrator.py`; hardcoded 7 seed docs in `vector_db.py` | `backend/core/state.py:87-95`; `orchestrator.py:148`; `vector_db.py:76-105` | Pipeline topology and generation counts cannot be configured externally. |
| **Database & CORS Defaults** | `sqlite:///./autodev_guardian.db`, `http://localhost:3000,http://127.0.0.1:3000` | `backend/core/database.py:21`; `backend/main.py:56-59` | Mixes dev defaults with runtime code instead of environment profiles. |
| **Frontend API URL & Branding** | Fallback `'http://localhost:8000/api'`, hardcoded `"Powered by Mistral 7B"` | `frontend/src/utils/api.js:5`; `frontend/src/pages/Login.js:114` | Couples UI build to local backend port and single model name. |

---

## 2. Target Configuration Architecture (`RepoTask Forge`)

1. **Centralized Typed Settings:** Use `pydantic-settings` (`BaseSettings`) with explicit environment profiles (`APP_ENV=development|test|production`), loaded once from explicit config path (`REPO_TASK_FORGE_ENV_FILE` or project `.env`, never parent-dir traversal).
2. **Fail-Fast Validation:** In `production`, missing `JWT_SECRET_KEY`, missing database/Redis URLs, or missing active LLM API credentials must fail startup immediately with actionable error messages—never silently fall back to demo mode.
3. **Immutable Protocol Constants vs. Configuration:** Harbor protocol paths (`/logs/verifier/reward.txt`, `/solution/solve.sh`, `/tests/test.sh`), Harbor `schema_version`, and competition-mandated 40-char SHA format remain domain constants; operational parameters (provider, model, timeouts, resource quotas, paths, repository allowlist) are externalized.

---

## 3. Configuration Inventory

| Setting Name | Purpose | Type | Safe Default | Source / Env Var | Validation Rule | Secret? | Varies by Env? |
|---|---|---|---|---|---|---|---|
| `APP_ENV` | Runtime environment profile | `Literal["development","test","production"]` | `"development"` | `RTF_APP_ENV` | Enum check; disables demo/debug helpers in `production` | No | Yes |
| `DATABASE_URL` | PostgreSQL / SQLite connection string | `str` (DSN) | `None` in prod (`sqlite:///...` in dev/test only) | `RTF_DATABASE_URL` | Must be PostgreSQL DSN when `APP_ENV=production` | Yes (contains creds) | Yes |
| `REDIS_URL` | Celery broker & SSE pub/sub URL | `str` (Redis URL) | `"redis://localhost:6379/0"` (dev only) | `RTF_REDIS_URL` | Valid `redis://` or `rediss://` URL | May contain password | Yes |
| `ARTIFACT_STORAGE_DIR` | Root path for cloned repos, patches, Harbor bundles, trial logs | `Path` | `./var/artifacts` (dev) | `RTF_ARTIFACT_STORAGE_DIR` | Writable directory, resolved canonical path, outside web root | No | Yes |
| `JWT_SECRET_KEY` | Signing key for auth tokens | `SecretStr` | `None` (required) | `RTF_JWT_SECRET_KEY` | `len >= 32`, reject known placeholders (`CHANGE_ME...`) | **Yes** | Yes |
| `JWT_EXPIRE_MINUTES` | Access token TTL | `int` | `60` | `RTF_JWT_EXPIRE_MINUTES` | `5 <= val <= 1440` | No | Yes |
| `ALLOWED_ORIGINS` | CORS allowed frontend origins | `list[str]` | `["http://localhost:3000"]` (dev) | `RTF_ALLOWED_ORIGINS` | Valid HTTP/HTTPS origins; `*` forbidden in `production` | No | Yes |
| `SUPPORTED_REPOSITORIES` | Allowlisted target repositories & test runner profiles | `dict[str, RepoProfile]` | `pallets/click`, `colinhacks/zod`, `open-source-parsers/jsoncpp` | `config/repositories.yaml` or `RTF_REPO_CONFIG_PATH` | HTTPS GitHub URLs matching competition allowlist; valid test commands | No | Rarely |
| `LLM_PROVIDER` | Active model provider adapter | `Literal["openai","anthropic","gemini","ollama","openai_compatible"]` | `"gemini"` (or configured) | `RTF_LLM_PROVIDER` | Must match registered provider adapter | No | Yes |
| `LLM_MODEL` | Model identifier for generation stages | `str` | Required when running jobs | `RTF_LLM_MODEL` | Non-empty string | No | Yes |
| `LLM_API_KEY` | Provider API key | `SecretStr` | `None` | `RTF_LLM_API_KEY` (or provider-specific env) | Required unless provider is local `ollama` | **Yes** | Yes |
| `LLM_BASE_URL` | Optional custom inference endpoint | `HttpUrl \| None` | `None` | `RTF_LLM_BASE_URL` | Valid HTTP/HTTPS URL if set | No | Yes |
| `LLM_TIMEOUT_SEC` | Per-request LLM HTTP timeout | `float` | `120.0` | `RTF_LLM_TIMEOUT_SEC` | `5.0 <= val <= 600.0` | No | Yes |
| `LLM_MAX_RETRIES` | Structured output / transport retries | `int` | `3` | `RTF_LLM_MAX_RETRIES` | `0 <= val <= 10` | No | Yes |
| `LLM_MAX_COST_USD_PER_JOB` | Hard spend ceiling per generation job | `float` | `10.0` | `RTF_LLM_MAX_COST_USD_PER_JOB` | `val > 0` | No | Yes |
| `TASKS_PER_JOB` | Number of validated Harbor tasks required per run | `int` | `5` | `RTF_TASKS_PER_JOB` | `1 <= val <= 20` | No | Yes |
| `CANDIDATE_OVERSAMPLING_FACTOR` | Multiplier for initial candidates before filtering | `float` | `1.6` (e.g., 8 candidates for 5 tasks) | `RTF_CANDIDATE_OVERSAMPLING` | `1.0 <= val <= 4.0` | No | Yes |
| `HARBOR_BIN` | Path/command for Harbor `0.25.x` CLI | `str` | `"harbor"` | `RTF_HARBOR_BIN` | Executable exists & `--version` matches `0.25.*` | No | Yes |
| `DOCKER_HOST` / `DOCKER_CONTEXT` | Docker daemon endpoint for runner & Harbor | `str \| None` | `None` (system default) | `DOCKER_HOST` | `docker info` succeeds at runner preflight | No | Yes |
| `RUNNER_CONTAINER_CPUS` | CPU quota for sandboxed runner containers | `float` | `2.0` | `RTF_RUNNER_CPUS` | `0.25 <= val <= 16.0` | No | Yes |
| `RUNNER_CONTAINER_MEMORY_MB` | Memory limit (MB) for runner containers | `int` | `2048` | `RTF_RUNNER_MEMORY_MB` | `256 <= val <= 32768` | No | Yes |
| `RUNNER_CONTAINER_PIDS_LIMIT` | Max PIDs inside execution containers | `int` | `256` | `RTF_RUNNER_PIDS_LIMIT` | `32 <= val <= 4096` | No | Yes |
| `BASELINE_TIMEOUT_SEC` | Max duration for baseline repo test suite | `float` | `300.0` | `RTF_BASELINE_TIMEOUT_SEC` | `30.0 <= val <= 3600.0` | No | Yes |
| `HARBOR_TRIAL_TIMEOUT_SEC` | Timeout passed to `task.toml` `[verifier]`/`[agent]` | `float` | `600.0` | `RTF_HARBOR_TRIAL_TIMEOUT_SEC` | `60.0 <= val <= 3600.0` | No | Yes |
| `LOG_LEVEL` & `LOG_FORMAT` | Logging verbosity and `"json"`/`"console"` format | `str` | `"INFO"` / `"json"` in prod | `RTF_LOG_LEVEL`, `RTF_LOG_FORMAT` | Valid Python log level & renderer | No | Yes |

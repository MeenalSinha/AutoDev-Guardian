# Configuration Reference — RepoTask Forge

This document describes all centralized configuration settings validated by `backend/core/config.py` (`Settings`) and `config/repositories.yaml`.

---

## 1. Environment File Loading Rules

1. **No Parent-Directory Traversal:** RepoTask Forge never searches parent directories for `.env` files.
2. **Explicit File Resolution:**
   - If `RTF_ENV_FILE` (or an explicit `env_file` argument to `load_settings()`) is provided, that exact file is loaded and **must exist** (otherwise startup fails with `ConfigurationError`).
   - Otherwise, only `backend/.env` is loaded if it already exists as a regular file.
3. **Precedence:** Process environment variables (`os.environ`) **always** take precedence over values in `.env`, which take precedence over Pydantic defaults.
4. **Secret Safety:** Secrets are stored as `SecretStr`, never printed in `ConfigurationError` messages, and scrubbed by `backend/core/redaction.py`.

---

## 2. Settings Inventory

### Application
| Variable | Description | Required | Type | Default | Validation / Behavior | Secret |
|---|---|---|---|---|---|---|
| `APP_ENV` (`RTF_APP_ENV`) | Runtime profile | Optional | `development \| test \| production` | `development` | Enforces strict security checks in `production`. | No |
| `APP_NAME` (`RTF_APP_NAME`) | Service display name | Optional | `str` | `RepoTask Forge` | Length 1..100. | No |
| `APP_VERSION` (`RTF_APP_VERSION`) | Service version | Optional | `str` | `1.0.0` | Length 1..32. | No |
| `DEBUG` (`RTF_DEBUG`) | Debug mode flag | Optional | `bool` | `false` | **Must be `false` in `production`.** | No |
| `HOST` (`RTF_HOST`) | Bind host | Optional | `str` | `127.0.0.1` | Non-empty. | No |
| `PORT` (`RTF_PORT`) | Bind port | Optional | `int` | `8000` | `1 <= port <= 65535`. | No |
| `ALLOWED_ORIGINS` (`RTF_ALLOWED_ORIGINS`) | CORS allowed origins | Optional | `list[str]` (CSV or JSON) | `http://localhost:3000,http://127.0.0.1:3000` | Wildcard `*` **forbidden in `production`**. | No |
| `MAX_REQUEST_SIZE_BYTES` (`RTF_MAX_REQUEST_SIZE_BYTES`) | Max HTTP request body bytes | Optional | `int` | `10485760` (10 MiB) | `1024 <= val <= 536870912`. | No |

### Security & Authentication
| Variable | Description | Required | Type | Default | Validation / Behavior | Secret |
|---|---|---|---|---|---|---|
| `JWT_SECRET_KEY` (`RTF_JWT_SECRET_KEY`) | HS256 JWT signing key | **Required in `production`** | `SecretStr` | Ephemeral per-process random in dev/test; `None` in prod | In `production`: `len >= 32`, rejects weak/placeholder strings. | **Yes** |
| `JWT_EXPIRE_MINUTES` (`RTF_JWT_EXPIRE_MINUTES`) | Access token TTL (minutes) | Optional | `int` | `60` | `5 <= val <= 1440`. | No |
| `PASSWORD_MIN_LENGTH` (`RTF_PASSWORD_MIN_LENGTH`) | Minimum user password length | Optional | `int` | `8` | `8 <= val <= 128`. | No |
| `REGISTRATION_POLICY` (`RTF_REGISTRATION_POLICY`) | Public registration policy | Optional | `open \| disabled \| admin_only` | `open` | Controls `/api/auth/register`. | No |
| `BOOTSTRAP_ADMIN_USERNAME` (`RTF_BOOTSTRAP_ADMIN_USERNAME`) | Bootstrap admin username | Optional | `str` | `admin` | Length 3..32. | No |
| `BOOTSTRAP_ADMIN_EMAIL` (`RTF_BOOTSTRAP_ADMIN_EMAIL`) | Bootstrap admin email | Optional | `str` | `admin@repotask.local` | Length 5..255. | No |
| `BOOTSTRAP_ADMIN_PASSWORD` (`RTF_BOOTSTRAP_ADMIN_PASSWORD`, `DEFAULT_ADMIN_PASSWORD`) | Non-prod bootstrap password | Optional (never default) | `SecretStr \| None` | `None` | Ignored in `production`; never logged. | **Yes** |
| `SESSION_COOKIE_SECURE` (`RTF_SESSION_COOKIE_SECURE`) | Secure cookie flag | Optional | `bool` | `true` in prod, `false` in dev/test | Environment-derived when unset. | No |

### Database
| Variable | Description | Required | Type | Default | Validation / Behavior | Secret |
|---|---|---|---|---|---|---|
| `DATABASE_URL` (`RTF_DATABASE_URL`) | SQLAlchemy DSN | **Required in `production`** | `SecretStr` | `sqlite:///./autodev_guardian.db` (dev), `sqlite:///./test_autodev.db` (test) | In `production`: **must** be `postgresql://`, `postgresql+psycopg://`, or `postgresql+psycopg2://`. | **Yes** |
| `DB_POOL_SIZE` (`RTF_DB_POOL_SIZE`) | SQLAlchemy pool size | Optional | `int` | `10` | `1 <= val <= 100`. | No |
| `DB_MAX_OVERFLOW` (`RTF_DB_MAX_OVERFLOW`) | Max overflow connections | Optional | `int` | `20` | `0 <= val <= 200`. | No |
| `DB_POOL_TIMEOUT` (`RTF_DB_POOL_TIMEOUT`) | Pool checkout timeout (sec) | Optional | `int` | `30` | `1 <= val <= 300`. | No |
| `DB_POOL_RECYCLE` (`RTF_DB_POOL_RECYCLE`) | Connection recycle interval (sec) | Optional | `int` | `1800` | `30 <= val <= 86400`. | No |
| `DB_ECHO` (`RTF_DB_ECHO`) | Echo SQL statements | Optional | `bool` | `false` | Should remain `false` in `production`. | No |

### Storage & Workspace Isolation
| Variable | Description | Required | Type | Default | Validation / Behavior | Secret |
|---|---|---|---|---|---|---|
| `DATA_ROOT` (`RTF_DATA_ROOT`) | Base runtime data directory | Optional | `Path` | `<repo_root>/var` | Canonicalized; cannot be filesystem root. | No |
| `WORKSPACE_ROOT` (`RTF_WORKSPACE_ROOT`) | Repository workspace root | Optional | `Path` | `<DATA_ROOT>/workspaces` | Canonicalized; symlink escapes rejected. | No |
| `ARTIFACT_STORAGE_ROOT` (`RTF_ARTIFACT_STORAGE_ROOT`, `ARTIFACT_STORAGE_DIR`) | Artifact store root | Optional | `Path` | `<DATA_ROOT>/artifacts` | Canonicalized; path traversal rejected. | No |
| `TEMP_ROOT` (`RTF_TEMP_ROOT`) | Bounded temp operation root | Optional | `Path` | `<DATA_ROOT>/tmp` | Cleanup strictly bounded inside `TEMP_ROOT`. | No |
| `MAX_ARTIFACT_SIZE_BYTES` (`RTF_MAX_ARTIFACT_SIZE_BYTES`) | Max single artifact bytes | Optional | `int` | `104857600` (100 MiB) | `1024 <= val <= 2147483648`. | No |

### AI Provider
| Variable | Description | Required | Type | Default | Validation / Behavior | Secret |
|---|---|---|---|---|---|---|
| `DEMO_MODE` (`RTF_DEMO_MODE`) | Enable explicit dev/test mock AI | Optional | `bool` | `false` | **Forbidden (`false` required) in `production`.** Never activated silently. | No |
| `AI_PROVIDER` (`RTF_AI_PROVIDER`, `RTF_LLM_PROVIDER`) | Active AI adapter | Optional | `ollama \| huggingface \| openai \| anthropic \| gemini \| openai_compatible \| demo \| none` | `ollama` | `demo` forbidden in `production`. | No |
| `AI_MODEL` (`RTF_AI_MODEL`, `RTF_LLM_MODEL`) | Model identifier | Required for live calls | `str \| None` | `None` | Required when calling live providers. | No |
| `AI_ENDPOINT` (`RTF_AI_ENDPOINT`, `OLLAMA_URL`) | Provider base URL | Optional | `str \| None` | `None` | Required for `ollama`. | No |
| `AI_API_KEY` (`RTF_AI_API_KEY`, `HF_API_KEY`) | Provider credential | Required for hosted APIs | `SecretStr \| None` | `None` | Missing key raises `AIConfigurationError` on call. | **Yes** |
| `AI_TIMEOUT_SEC` (`RTF_AI_TIMEOUT_SEC`) | Request timeout (sec) | Optional | `float` | `120.0` | `1.0 <= val <= 600.0`. | No |
| `AI_MAX_RETRIES` (`RTF_AI_MAX_RETRIES`) | Retry count | Optional | `int` | `3` | `0 <= val <= 10`. | No |
| `AI_MAX_TOKENS` (`RTF_AI_MAX_TOKENS`) | Max output tokens | Optional | `int` | `4096` | `64 <= val <= 131072`. | No |
| `AI_MAX_COST_USD_PER_JOB` (`RTF_AI_MAX_COST_USD_PER_JOB`) | Per-job budget limit | Optional | `float` | `10.0` | `0.0 < val <= 1000.0`. | No |

### Repository Allowlist
| Variable | Description | Required | Type | Default | Validation / Behavior | Secret |
|---|---|---|---|---|---|---|
| `REPO_ALLOWLIST_PATH` (`RTF_REPO_CONFIG_PATH`) | Path to `repositories.yaml` | Optional | `Path` | `<repo_root>/config/repositories.yaml` | Must exist and match official allowlist slugs (`pallets/click`, `colinhacks/zod`, `open-source-parsers/jsoncpp`). | No |
| `DEFAULT_REPO_SLUG` (`RTF_DEFAULT_REPO_SLUG`) | Initial repository selection | Optional | `str` | `pallets/click` | Validated against allowlist. | No |
| `MAX_REPO_SIZE_MB` (`RTF_MAX_REPO_SIZE_MB`) | Max cloned repo size (MiB) | Optional | `int` | `500` | `10 <= val <= 10240`. | No |
| `ALLOWED_GIT_OPERATIONS` (`RTF_ALLOWED_GIT_OPERATIONS`) | Permitted Git subcommands | Optional | `list[str]` | `clone,fetch,checkout,rev-parse,status,diff,apply,show,remote,fsck,tag,ls-files,submodule,archive,log,bundle` | CSV or list. | No |

### Redis, Celery & Durable Worker Orchestration (Phase 4)
| Variable | Description | Required | Type | Default | Validation / Behavior | Secret |
|---|---|---|---|---|---|---|
| `REDIS_URL` (`RTF_REDIS_URL`) | Redis broker & cancellation URL | **Required in `production`** | `SecretStr` | `redis://localhost:6379/0` (dev/test) | Fails closed (`503`) if unreachable during job dispatch. | **Yes** |
| `CELERY_BROKER_URL` (`RTF_CELERY_BROKER_URL`) | Explicit Celery broker URL override | Optional | `SecretStr \| None` | Falls back to `REDIS_URL` | Redacted in logs/health output. | **Yes** |
| `CELERY_RESULT_BACKEND` (`RTF_CELERY_RESULT_BACKEND`) | Explicit Celery result backend | Optional | `SecretStr \| None` | Falls back to broker URL | Redacted in logs/health output. | **Yes** |
| `CELERY_DEFAULT_QUEUE` (`RTF_CELERY_DEFAULT_QUEUE`) | Primary Celery queue name | Optional | `str` | `repotask_jobs` | Non-empty queue identifier. | No |
| `CELERY_STAGE_QUEUE` (`RTF_CELERY_STAGE_QUEUE`) | Stage execution queue name | Optional | `str` | `repotask_stages` | Non-empty queue identifier. | No |
| `CELERY_WORKER_CONCURRENCY` (`RTF_CELERY_WORKER_CONCURRENCY`) | Worker concurrency limit | Optional | `int` | `2` | `1 <= val <= 64`. | No |
| `CELERY_PREFETCH_MULTIPLIER` (`RTF_CELERY_PREFETCH_MULTIPLIER`) | Late-ack prefetch multiplier | Optional | `int` | `1` | Keeps one claimed task per worker slot. | No |
| `CELERY_TASK_SOFT_TIME_LIMIT_SEC` | Soft task timeout (sec) | Optional | `int` | `1800` | Must be `<= CELERY_TASK_TIME_LIMIT_SEC`. | No |
| `CELERY_TASK_TIME_LIMIT_SEC` | Hard task kill timeout (sec) | Optional | `int` | `2100` | Hard Celery limit. | No |
| `JOB_LEASE_DURATION_SEC` | Worker lease validity (sec) | Optional | `int` | `300` | `10 <= val <= 7200`. | No |
| `STAGE_DEFAULT_TIMEOUT_SEC` | Default DAG stage timeout | Optional | `int` | `600` | `10 <= val <= 7200`. | No |
| `OUTBOX_MAX_PUBLISH_ATTEMPTS` | Outbox dispatch retry cap | Optional | `int` | `5` | `1 <= val <= 50`; dead-letters thereafter. | No |
| `REDIS_CANCEL_TTL_SEC` | Redis cancel signal TTL (sec) | Optional | `int` | `86400` | PG `cancel_requested` stays permanent. | No |
| `LEGACY_ORCHESTRATOR_USE_CELERY` | Route legacy 7-stage tasks to Celery | Optional | `bool` | `false` | Daemon thread fallback blocked in `production`. | No |

### Git Acquisition & Baseline Runner (Phase 5)
| Variable | Description | Required | Type | Default | Validation / Behavior | Secret |
|---|---|---|---|---|---|---|
| `REPO_STORAGE_ROOT` (`RTF_REPO_STORAGE_ROOT`) | Verified Git clone storage root | Optional | `Path` | `<DATA_ROOT>/repos` | Canonicalized via `PathManager`. | No |
| `GIT_EXECUTABLE` (`RTF_GIT_EXECUTABLE`) | Git CLI binary name/path | Optional | `str` | `git` | Executed with `shell=False` and arg lists. | No |
| `GIT_COMMAND_TIMEOUT_SEC` | Git subprocess timeout (sec) | Optional | `int` | `120` | `5 <= val <= 600`. | No |
| `GIT_MAX_RETRIES` | Transient clone retry count | Optional | `int` | `2` | `0 <= val <= 5`. | No |
| `BASELINE_TIMEOUT_SEC` | Baseline container timeout (sec) | Optional | `int` | `600` | `30 <= val <= 3600`. | No |
| `ALLOW_PRERELEASE_BASELINE` | Permit RC/dev baseline tags | Optional | `bool` | `false` | Strictly `false` by default. | No |

### Isolated Docker Execution Runner (Phase 6)
| Variable | Description | Required | Type | Default | Validation / Behavior | Secret |
|---|---|---|---|---|---|---|
| `DOCKER_HOST` (`RTF_DOCKER_ENDPOINT`) | Docker Engine socket/URI | Optional | `str \| None` | `None` (SDK `from_env`) | Fails closed if daemon unreachable. | No |
| `RUNNER_CLICK_IMAGE` | Python Click isolated runner image | Optional | `str` | `repotask-forge/python-click-runner:3.12` | Must match approved allowlist. | No |
| `RUNNER_DEFAULT_PYTHON_IMAGE` | Fallback allowed Python image | Optional | `str` | `python:3.12-slim` | Approved image allowlist entry. | No |
| `RUNNER_UID` / `RUNNER_GID` | Container non-root UID/GID | Optional | `int` | `10001` / `10001` | Must never be `0` (root). | No |
| `RUNNER_CPU_LIMIT` | CPU quota per container | Optional | `float` | `2.0` | Enforced via `nano_cpus`. | No |
| `RUNNER_MEMORY_LIMIT` | Memory + swap hard cap | Optional | `str` | `1g` | Enforced via `mem_limit` & `memswap_limit`. | No |
| `RUNNER_PIDS_LIMIT` | Max processes per container | Optional | `int` | `128` | Prevents fork bombs. | No |
| `RUNNER_NETWORK_MODE` | Container network mode | Fixed | `none` | `none` | Must remain `none`. | No |
| `RUNNER_READONLY_ROOTFS` | Mount container rootfs read-only | Optional | `bool` | `true` | Writable scratch restricted to `/tmp` & `/workspace`. | No |
| `RUNNER_TMPFS_SIZE` | Size cap on `/tmp` tmpfs | Optional | `str` | `128m` | Prevents tmpfs memory exhaustion. | No |
| `RUNNER_MAX_OUTPUT_BYTES` | Captured stdout/stderr cap | Optional | `int` | `2097152` (2 MiB) | Truncates oversized logs safely. | No |

### Repository Intelligence (Phase 7)
| Variable | Description | Required | Type | Default | Validation / Behavior | Secret |
|---|---|---|---|---|---|---|
| `REPO_INTEL_PARSER_VERSION` (`RTF_REPO_INTEL_PARSER_VERSION`) | Static parser cache key | Optional | `str` | `ast-py-1.0.0` | Invalidates stale cached indexes automatically. | No |
| `REPO_INTEL_CHUNKING_VERSION` (`RTF_REPO_INTEL_CHUNKING_VERSION`) | Retrieval chunking schema key | Optional | `str` | `chunk-1.0.0` | Drives deterministic index rebuilds on bump. | No |
| `REPO_INTEL_MAX_FILE_BYTES` (`RTF_REPO_INTEL_MAX_FILE_BYTES`) | Max single file parsed (bytes) | Optional | `int` | `524288` (512 KiB) | `1024 <= val <= 10485760`. | No |
| `REPO_INTEL_CHUNK_MAX_CHARS` / `REPO_INTEL_CHUNK_OVERLAP_CHARS` | Chunk size & overlap window | Optional | `int` | `1800` / `200` | `400..16000` / `0..4000`. | No |
| `REPO_INTEL_BM25_K1` / `REPO_INTEL_BM25_B` | BM25 lexical scoring constants | Optional | `float` | `1.5` / `0.75` | Configurable retrieval tuning parameters. | No |
| `REPO_INTEL_LEXICAL_WEIGHT` / `REPO_INTEL_DENSE_WEIGHT` | Hybrid fusion weights | Optional | `float` | `0.65` / `0.35` | Blended when dense embeddings are configured. | No |
| `REPO_INTEL_IGNORED_DIRS` (`RTF_REPO_INTEL_IGNORED_DIRS`) | Excluded workspace directories | Optional | `list[str]` (CSV/JSON) | `.git,__pycache__,.pytest_cache,...` | Skips build/VCS artifacts during traversal. | No |
| `REPO_INTEL_EMBEDDING_PROVIDER` / `REPO_INTEL_EMBEDDING_MODEL` | Dense embedding adapter & model | Optional | `str` | `none` / `""` | Zero fake/random embeddings when `none`. | No |
| `REPO_INTEL_EMBEDDING_BATCH_SIZE` / `REPO_INTEL_EMBEDDING_DIMENSIONS` | Embedding batching & dim hint | Optional | `int` | `32` / `0` | Batch cap & optional fixed vector dimension. | No |

### AI Gateway Controls (Phase 8)
| Variable | Description | Required | Type | Default | Validation / Behavior | Secret |
|---|---|---|---|---|---|---|
| `LLM_PRICING_PATH` (`RTF_LLM_PRICING_PATH`) | Model pricing YAML path | Optional | `Path` | `<repo_root>/config/llm_pricing.yaml` | Marks unpriced models `cost_status="unavailable"`. | No |
| `LLM_PROMPTS_DIR` (`RTF_LLM_PROMPTS_DIR`) | External YAML prompts directory | Optional | `Path` | `<repo_root>/backend/services/llm/prompts` | Loads versioned `{id}_v*.yaml` templates. | No |
| `LLM_MAX_CONCURRENT_CALLS` (`RTF_LLM_MAX_CONCURRENT_CALLS`) | Per-worker in-flight concurrency | Optional | `int` | `4` | `1 <= val <= 128`. | No |
| `LLM_RATE_LIMIT_RPM` / `LLM_RATE_LIMIT_TPM` | Distributed rate limit caps | Optional | `int` | `60` / `200000` | Backed by Redis sliding windows or local limiter. | No |
| `LLM_MAX_REPAIR_ATTEMPTS` (`RTF_LLM_MAX_REPAIR_ATTEMPTS`) | Structured schema repair cap | Optional | `int` | `2` | `0 <= val <= 5`; raises `LLMValidationError` thereafter. | No |
| `LLM_RETRY_BASE_DELAY_SEC` / `LLM_RETRY_MAX_DELAY_SEC` | Exponential backoff bounds | Optional | `float` | `0.25` / `8.0` | Respects HTTP `Retry-After` up to cap. | No |
| `LLM_OPENAI_BASE_URL` / `LLM_ANTHROPIC_BASE_URL` / `LLM_GEMINI_BASE_URL` | Provider base URL defaults | Optional | `str` | Official v1/v1beta URLs | Overridden globally by `AI_ENDPOINT` when set. | No |
| `LLM_MAX_RESPONSE_BYTES` (`RTF_LLM_MAX_RESPONSE_BYTES`) | Max provider HTTP JSON body size | Optional | `int` | `2097152` (2 MiB) | `1024 <= val <= 52428800`; rejects oversized payloads before JSON parsing. | No |

### Feature Discovery & Novelty Verification (Phase 9)
| Variable | Description | Required | Type | Default | Validation / Behavior | Secret |
|---|---|---|---|---|---|---|
| `DISCOVERY_TARGET_TASK_COUNT` | Required final selected tasks | Optional | `int` | `5` | `5 <= val <= 20`. | No |
| `DISCOVERY_CANDIDATE_OVERSAMPLE_COUNT` / `DISCOVERY_MIN_CANDIDATES` | Oversampling batch targets | Optional | `int` | `10` / `8` | `5..30` / `5..25`. | No |
| `DISCOVERY_MAX_SUBSYSTEMS_PER_PROMPT` / `DISCOVERY_MAX_RETRIEVED_CHUNKS` | Discovery context budget | Optional | `int` | `12` / `24` | Bounds prompt token size safely. | No |
| `DISCOVERY_WEIGHT_*` (`UTILITY`, `NOVELTY`, `TESTABILITY`, `FEASIBILITY`, `DIVERSITY`) | 5-factor rubric weights | Optional | `float` | `0.25, 0.25, 0.20, 0.15, 0.15` | Drives deterministic explainable ranking. | No |
| `NOVELTY_DUPLICATE_SIMILARITY_THRESHOLD` | Pairwise dedup threshold | Optional | `float` | `0.68` | `0.2 <= val <= 0.99`. | No |
| `NOVELTY_UPSTREAM_POST_BASELINE_CHECK` / `NOVELTY_MAX_UPSTREAM_COMMITS_SCAN` | Post-baseline git history scan | Optional | `bool` / `int` | `true` / `200` | Read-only `git log` / `git show` inspection only. | No |

### Feature Specification & Anti-Leakage Linter (Phase 10)
| Variable | Description | Required | Type | Default | Validation / Behavior | Secret |
|---|---|---|---|---|---|---|
| `SPEC_MIN_CLARITY_SCORE` | Minimum clarity acceptance score | Optional | `float` | `0.70` | `0.1 <= val <= 1.0`. | No |
| `SPEC_MAX_REPAIR_ATTEMPTS` | Spec linter repair loop limit | Optional | `int` | `2` | `0 <= val <= 5`. | No |
| `SPEC_MIN_ACCEPTANCE_CRITERIA` / `SPEC_MIN_EDGE_CASES` | Minimum structural item counts | Optional | `int` | `3` / `2` | Prevents vague under-specified tasks. | No |
| `SPEC_MAX_INSTRUCTION_CHARS` | Max rendered `instruction.md` size | Optional | `int` | `24000` | `1000 <= val <= 100000`. | No |
| `SPEC_FORBIDDEN_PATH_MARKERS` | Blocked Harbor/verifier markers | Optional | `list[str]` (CSV/JSON) | `/logs/verifier,reward.txt,fail_to_pass.json,pass_to_pass.json,solution.patch,reference.patch,solution/solve.sh,tests/test.sh` | Triggers `LEAK_VERIFIER_INTERNALS` finding. | No |

### Reference Patch Generation & Verification (Phase 11)
| Variable | Description | Required | Type | Default | Validation / Behavior | Secret |
|---|---|---|---|---|---|---|
| `PATCH_MAX_REPAIR_ATTEMPTS` (`RTF_PATCH_MAX_REPAIR_ATTEMPTS`) | Patch generation repair attempts | Optional | `int` | `3` | `1 <= val <= 10`. | No |
| `PATCH_MAX_BYTES` (`RTF_PATCH_MAX_BYTES`) | Maximum patch payload bytes | Optional | `int` | `524288` | `4096 <= val <= 5242880`. | No |
| `PATCH_MAX_FILES` / `PATCH_MAX_DIFF_LINES` | Patch file and line count ceilings | Optional | `int` | `25` / `2500` | Prevents overly broad reference diffs. | No |
| `PATCH_CONTEXT_TOP_K` / `PATCH_CONTEXT_MAX_FILE_BYTES` | Baseline context budget per task | Optional | `int` | `8` / `32768` | Bounded per-file retrieval excerpts. | No |
| `PATCH_SYNTAX_CHECK_TIMEOUT_SEC` | Docker `py_compile` syntax timeout | Optional | `int` | `120` | `10 <= val <= 900`. | No |
| `PATCH_REQUIRE_CLEAN_GIT_APPLY` | Enforce `git apply --check` clean | Optional | `bool` | `true` | Disposable clone under `TEMP_ROOT`. | No |
| `PATCH_FORBIDDEN_PATH_PREFIXES` | Protected repository path prefixes | Optional | `list[str]` | `.git/,tests/,test/,.github/,solution/,environment/,.env` | Rejected before git apply. | No |
| `PATCH_FORBIDDEN_IMPORTS` / `PATCH_FORBIDDEN_CALLS` | AST offline/security policy denylists | Optional | `list[str]` | `socket,urllib,urllib3,requests,httpx,...` / `eval,exec,...` | Enforced on patch AST delta. | No |

### Feature Test Generation & Differential Validation (Phase 12)
| Variable | Description | Required | Type | Default | Validation / Behavior | Secret |
|---|---|---|---|---|---|---|
| `TESTGEN_MAX_REPAIR_ATTEMPTS` | Feature test generation repair limit | Optional | `int` | `3` | `1 <= val <= 10`. | No |
| `TESTGEN_MAX_FILE_BYTES` | Maximum generated pytest file size | Optional | `int` | `262144` | `4096 <= val <= 2097152`. | No |
| `TESTGEN_EXECUTION_TIMEOUT_SEC` | Docker baseline failure check timeout | Optional | `int` | `180` | `15 <= val <= 1800`. | No |
| `TESTGEN_MIN_TEST_FUNCTIONS` | Minimum non-tautological `test_*` functions | Optional | `int` | `3` | `1 <= val <= 50`. | No |
| `TESTGEN_FORBIDDEN_IMPORTS` / `TESTGEN_FORBIDDEN_CALLS` | Test AST offline/security denylists | Optional | `list[str]` | `socket,requests,...,pip` / `eval,exec,subprocess.*,...` | Enforced before Docker baseline run. | No |
| `REGRESSION_MIN_TESTS` / `REGRESSION_MAX_TESTS` | Baseline `pass_to_pass` selection bounds | Optional | `int` | `5` / `30` | Impact-ranked via Phase 7 graph. | No |
| `REGRESSION_TIMEOUT_SEC` | Docker differential subset timeout | Optional | `int` | `240` | `15 <= val <= 1800`. | No |

### Harbor Packaging & Lint Validation (Phase 13)
| Variable | Description | Required | Type | Default | Validation / Behavior | Secret |
|---|---|---|---|---|---|---|
| `HARBOR_OUTPUT_ROOT` (`RTF_HARBOR_OUTPUT_ROOT`) | Output directory for packaged tasks | Optional | `Path` | `<DATA_ROOT>/generated_tasks` | Canonicalized non-root output path. | No |
| `HARBOR_CLI_EXECUTABLE` / `HARBOR_SCHEMA_VERSION` | Harbor CLI binary and TOML schema version | Optional | `str` | `harbor` / `1.4` | Validated via `TaskConfig` & `harbor lint`. | No |
| `HARBOR_BASE_DOCKER_IMAGE` | Digest-pinned base Dockerfile image | Optional | `str` | `python:3.12-slim@sha256:423ed6ab...` | Pinned digest satisfies `unpinned-image`. | No |
| `HARBOR_RUNNER_DOCKERFILE_USER` / `UID` / `GID` | Non-root container user settings | Optional | `str` / `int` | `rtf` / `10001` / `10001` | Satisfies Harbor `root-agent` lint check. | No |
| `HARBOR_VERIFIER_ENVIRONMENT_MODE` / `HARBOR_LINT_IGNORED_RULES` | Shared verifier config & lint ignore list | Optional | `str` / `list[str]` | `shared` / `shared-verifier` | Written to `[metadata.harbor.lint]`. | No |
| `HARBOR_LINT_TIMEOUT_SEC` / `HARBOR_MAX_TASKS_PER_JOB` | Harbor CLI timeout and task ceiling | Optional | `int` | `60` / `5` | `5..300` / `1..20`. | No |

### Harbor NOP & ORACLE Validation Engine (Phase 14)
| Variable | Description | Required | Type | Default | Validation / Behavior | Secret |
|---|---|---|---|---|---|---|
| `HARBOR_VALIDATION_ENABLED` (`RTF_HARBOR_VALIDATION_ENABLED`) | Enables real Harbor trial execution in Stages 13–14 | Optional | `bool` | `true` | Fails fast if `false`. | No |
| `HARBOR_VALIDATION_OUTPUT_ROOT` | Root directory for per-attempt Harbor `run` outputs | Optional | `Path` | `<DATA_ROOT>/harbor_validations` | Canonicalized non-root output path. | No |
| `HARBOR_NOP_TIMEOUT_SEC` / `HARBOR_ORACLE_TIMEOUT_SEC` | Per-trial Harbor CLI execution timeout | Optional | `int` | `600` / `600` | `30..3600` seconds. | No |
| `HARBOR_VALIDATION_MAX_CONCURRENCY` | Max parallel Harbor validation trials on PostgreSQL | Optional | `int` | `2` | `1..8` (`1` enforced automatically on SQLite). | No |
| `HARBOR_VALIDATION_RETRY_LIMIT` | Retry ceiling on transient validation infrastructure errors | Optional | `int` | `1` | `0..3`. | No |
| `HARBOR_ORACLE_MAX_REPAIR_ATTEMPTS` | Bounded reference-patch repair attempts after ORACLE fail | Optional | `int` | `2` | `0..5`; prohibited on crashes / `null` reward. | No |
| `HARBOR_CLEANUP_ENABLED` | Enable ownership-verified trial container cleanup | Optional | `bool` | `true` | Removes only trial-owned containers after evidence persistence. | No |
| `HARBOR_CLEANUP_GRACEFUL_TIMEOUT_SEC` / `FORCE_TIMEOUT_SEC` / `RETRY_LIMIT` | Container stop/force/retry controls | Optional | `int` | `15` / `10` / `2` | `1..120` / `1..60` / `0..5`. | No |
| `HARBOR_MAX_LOG_BYTES` / `HARBOR_MAX_RESULT_JSON_BYTES` | Maximum captured trial log / `result.json` size | Optional | `int` | `2097152` / `1048576` | Bounds memory/DB artifact payloads. | No |
| `CELERY_VALIDATION_QUEUE` (`RTF_CELERY_VALIDATION_QUEUE`) | Dedicated queue consumed by `harbor-worker` | Optional | `str` | `repotask.validation` | Isolates Harbor Docker access from `backend`. | No |

### Mutation Testing, Quality Rubric & Diversity Verification (Phase 15)
| Variable | Description | Required | Type | Default | Validation / Behavior | Secret |
|---|---|---|---|---|---|---|
| `MUTATION_MIN_KILL_RATE` (`RTF_MUTATION_MIN_KILL_RATE`) | Project-calibrated mutation kill rate cutoff | Optional | `float` | `0.60` | `0.0 <= val <= 1.0` (`project_calibrated_non_official`). | No |
| `MUTATION_MAX_ATTEMPTS_PER_TASK` / `MUTATION_SEED` / `MUTATION_TIMEOUT_SEC` | Per-task mutant cap, deterministic RNG seed, Docker timeout | Optional | `int` | `20` / `20261202` / `120` | Bounds isolated Docker mutant execution. | No |
| `QUALITY_MIN_ACCEPTANCE_SCORE` | Weighted 7-dimension quality rubric threshold | Optional | `float` | `0.70` | Subject to critical fail-closed overrides. | No |
| `DIVERSITY_SIMILARITY_MAX` / `DIVERSITY_BEHAVIORAL_OVERLAP_MAX` / `DIVERSITY_MIN_SUBSYSTEMS` | Pairwise similarity & subsystem spread constraints | Optional | `float` / `int` | `0.55` / `0.50` / `3` | Enforces 5 genuinely distinct selected tasks. | No |

### Evidence Bundling, Secret Scanning & ZIP Export (Phase 16)
| Variable | Description | Required | Type | Default | Validation / Behavior | Secret |
|---|---|---|---|---|---|---|
| `EVIDENCE_EXPORT_ROOT` (`RTF_EVIDENCE_EXPORT_ROOT`) | Output root for exported ZIP bundles | Optional | `Path` | `<DATA_ROOT>/evidence_exports` | Canonicalized non-root path. | No |
| `EVIDENCE_EXPORT_PROFILE` | Default export visibility profile | Optional | `reviewer \| public \| internal` | `reviewer` | Scrubs internal logs/calls on `public`. | No |
| `EVIDENCE_MAX_FILE_COUNT` / `EVIDENCE_MAX_ARTIFACT_BYTES` / `EVIDENCE_MAX_ARCHIVE_BYTES` | Bundle size/count bounds | Optional | `int` | `500` / `33554432` / `268435456` | Enforced pre-packaging and pre-save. | No |
| `EVIDENCE_EXTRA_SECRET_PATTERNS` | Additional regex patterns scanned by `THR-06` | Optional | `list[str]` (CSV/JSON) | `[]` | Applied on staged copies only. | No |

### API Pagination, Durable SSE, Health & Prometheus Metrics (Phase 17)
| Variable | Description | Required | Type | Default | Validation / Behavior | Secret |
|---|---|---|---|---|---|---|
| `API_DEFAULT_PAGE_LIMIT` / `API_MAX_PAGE_LIMIT` | List endpoint pagination defaults & ceiling | Optional | `int` | `50` / `200` | Bounds `/api/jobs`, snapshots, bundles & reports. | No |
| `SSE_HEARTBEAT_INTERVAL_SEC` / `SSE_MAX_CONNECTION_DURATION_SEC` / `SSE_REPLAY_WINDOW` / `SSE_MAX_CONCURRENT_CLIENTS` | SSE stream lifecycle & resource limits | Optional | `float` / `int` | `10.0` / `300.0` / `200` / `50` | Enforces heartbeat, replay & `429` slot caps. | No |
| `METRICS_ENABLED` / `METRICS_AUTH_REQUIRED` / `METRICS_DURATION_BUCKETS` | Prometheus `/metrics` controls | Optional | `bool` / `list[float]` | `true` / `false` / `[0.01..60.0]` | Positive sorted buckets for HTTP latency histogram. | No |
| `RATE_LIMIT_REPO_ACQUIRE` / `HARBOR_VALIDATE` / `EVIDENCE_EXPORT` / `SSE_CONNECT` | SlowAPI endpoint rate limits | Optional | `str` | `15/m`, `20/m`, `20/m`, `30/m` | Evaluated per active FastAPI app config. | No |

### Observability
| Variable | Description | Required | Type | Default | Validation / Behavior | Secret |
|---|---|---|---|---|---|---|
| `LOG_LEVEL` (`RTF_LOG_LEVEL`) | Python/structlog level | Optional | `DEBUG \| INFO \| WARNING \| ERROR \| CRITICAL` | `INFO` | Case-insensitive, normalized uppercase. | No |
| `LOG_FORMAT` (`RTF_LOG_FORMAT`) | Log output format | Optional | `console \| json` | `json` in prod, `console` in dev/test | Automatically `json` in `production` if unset. | No |
| `REQUEST_ID_HEADER` (`RTF_REQUEST_ID_HEADER`) | Correlation HTTP header | Optional | `str` | `X-Request-ID` | Validated format `^[a-zA-Z0-9._-]{1,64}$`. | No |
| `REDACT_SECRETS` (`RTF_REDACT_SECRETS`) | Enable centralized secret scrubbing | Optional | `bool` | `true` | Redacts Bearer tokens, JWTs, API keys, passwords, DB URLs, cookies. | No |
| `LOG_OUTPUT` (`RTF_LOG_OUTPUT`) | Log stream destination | Optional | `stdout \| stderr` | `stdout` | Stream-based (no hardcoded log directory). | No |

---

## 3. Safe Example Production `.env`

```dotenv
APP_ENV=production
APP_NAME=RepoTask Forge
HOST=0.0.0.0
PORT=8000
ALLOWED_ORIGINS=https://forge.example.com
JWT_SECRET_KEY=<generate-with-openssl-rand-hex-32>
JWT_EXPIRE_MINUTES=60
DATABASE_URL=postgresql+psycopg://repotask:<strong-db-password>@postgres:5432/repotask_forge
DATA_ROOT=/var/lib/repotask-forge
DEMO_MODE=false
AI_PROVIDER=openai
AI_MODEL=gpt-4o
AI_API_KEY=<provider-api-key>
LOG_LEVEL=INFO
LOG_FORMAT=json
GITLAB_MOCK=false
```

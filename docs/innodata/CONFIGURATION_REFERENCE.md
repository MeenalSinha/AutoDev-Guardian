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
| `ALLOWED_GIT_OPERATIONS` (`RTF_ALLOWED_GIT_OPERATIONS`) | Permitted Git subcommands | Optional | `list[str]` | `clone,fetch,checkout,rev-parse,status,diff,apply,show` | CSV or list. | No |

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

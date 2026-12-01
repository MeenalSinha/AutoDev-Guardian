# Hardcoding Audit — Phases 1–3

**Audit Date:** `2026-12-01`  
**Scope:** Full repository scan of `backend/core/`, `backend/api/`, `backend/gitlab/`, `backend/agents/`, `backend/main.py`, `config/`, `docker-compose.yml`, and `frontend/src/`.

---

## 1. Remediated Hardcoding Findings (Phases 1–3)

| Category | Previous Hardcoded Value | Action Taken | Verification |
|---|---|---|---|
| **JWT Secret** | `"CHANGE_ME_IN_PRODUCTION_use_openssl_rand_hex_32"` (`core/auth.py`, `docker-compose.yml`) | Removed literal fallback; production requires `JWT_SECRET_KEY >= 32` chars; dev/test generates ephemeral random key if unset. | `test_production_startup_requires_strong_secrets_and_postgres` |
| **Default Admin Password** | `"AdminPass123!"` (`core/auth.py`, `.env.example`, `docker-compose.yml`, `Login.js`) | Removed from backend, `.env.example`, `docker-compose.yml`, and frontend UI bundle; replaced by explicit `manage.py bootstrap-admin`. | `test_registration_policy_and_bootstrap_security`, `manage.py` CLI test |
| **Dotenv Traversal** | Bare `load_dotenv(override=False)` (`main.py`) | Replaced with explicit file resolution (`RTF_ENV_FILE` or `backend/.env` only) in `core/config.py`. | `test_parent_directory_dotenv_cannot_alter_config` |
| **AI Provider / Model / Silent Demo** | `HF_MODEL`, `OLLAMA_URL`, `DEMO_MODE="true"`, silent `_demo_mock()` fallback (`mistral_client.py`) | Externalized via `Settings` (`AI_PROVIDER`, `AI_MODEL`, `AI_ENDPOINT`, `AI_API_KEY`, `DEMO_MODE=false` default); silent fallback removed. | `test_demo_mode_rejected_in_production`, `test_missing_provider_credentials_and_errors_never_fallback_to_demo` |
| **Repository Allowlist** | None (implicit) | Externalized in `config/repositories.yaml` and validated by `core/repo_allowlist.py` without hardcoded operational commit SHAs. | `test_repository_allowlist_valid_and_rejected_identities` |
| **Scattered `os.getenv` Calls** | `os.getenv` in `main.py`, `auth.py`, `database.py`, `logging_config.py`, `mistral_client.py`, `gitlab/client.py` | Consolidated into `core/config.py` (`get_settings()`). | Repository `Select-String` scan shows zero operational `os.getenv`/`os.environ` reads outside `config.py` / `manage.py`. |
| **Database URL** | Direct `sqlite:///./autodev_guardian.db` in `database.py` & `docker-compose.yml` | Externalized in `Settings`; production enforces PostgreSQL DSN (`postgresql*`). | `test_production_startup_requires_strong_secrets_and_postgres`, live PG16 test |

---

## 2. Classification of Remaining Matches

| Match Location | Value | Classification | Rationale |
|---|---|---|---|
| `backend/core/config.py` | `["http://localhost:3000", "http://127.0.0.1:3000"]`, `sqlite:///./autodev_guardian.db` | **Acceptable Dev/Test Default** | Used ONLY when `APP_ENV != "production"` and overridden by env vars; production strictly rejects SQLite and wildcard CORS. |
| `backend/core/repo_allowlist.py` | `OFFICIAL_ALLOWED_REPOS` (`pallets/click`, `colinhacks/zod`, `open-source-parsers/jsoncpp`) | **Acceptable Domain Rule** | Immutable competition-mandated allowlist preventing arbitrary repository ingestion. |
| `backend/core/models/base.py` | `USER_ROLES`, `JOB_STATUSES`, `ARTIFACT_TYPES`, etc. | **Acceptable Protocol/Domain Constant** | Immutable schema enums and state machine definitions. |
| `backend/core/mistral_client.py` (lines 385–415) & `agents/security_agent.py` (line 135) | `os.getenv(...)` inside demo output / remediation advice strings | **Acceptable Text Fixture / Legacy Agent** | String literals inside remediation text and dev-only mock; not executed in production. |
| `backend/agents/dependency_agent.py`, `deployment_agent.py`, `vector_db.py`, `orchestrator.py` | Legacy 7-stage snippet agent defaults & mock values | **Deferred to Phases 5–15 (Expected)** | Legacy snippet agents remain only for backward-compatible Phase 1–3 tests and are slated for replacement in Phases 5, 6, 7, 8, 9–15 per `IMPLEMENTATION_ROADMAP.md`. |
| `frontend/src/utils/api.js:5` | `'http://localhost:8000/api'` fallback when `VITE_API_URL` unset | **Deferred to Phase 18** | Frontend redesign and build configuration overhaul belong to Phase 18. |

---

## 3. Post-Audit Re-Scan (`2026-12-01`)

Re-ran repository scan across `backend/core/`, `backend/api/`, `backend/gitlab/`, and `backend/agents/` after Phase 1–3 audit fixes:
- Zero `AdminPass123!`, `CHANGE_ME`, bare `load_dotenv(`, or hardcoded Click commit SHA defaults in operational code.
- Zero operational `os.getenv` / `os.environ` reads outside `core/config.py`, `manage.py`, and test/remediation string fixtures (`core/mistral_client.py:385,397,411,415`, `agents/security_agent.py:135`).
- Verified `frontend/src/pages/Login.js` contains zero demo credential hints.

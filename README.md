# RepoTask Forge (formerly AutoDev-Guardian)

> Automated, repository-aware coding benchmark and Harbor `0.25.x` task-generation platform — Phases 1–3 foundation, persistence, and security architecture implemented and verified.

RepoTask Forge transforms an officially allowlisted target repository (`pallets/click`, `colinhacks/zod`, or `open-source-parsers/jsoncpp`) into five substantively different feature-development benchmark tasks without mutating or conflating the target benchmark repository with the Forge application codebase.

---

## Current Implementation Status (Phases 0–3 Complete)

- **Phase 0 — Verification & Baseline Selection:**
  - Verified benchmark baseline: `pallets/click` tag `8.5.1`, commit SHA `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1` (recorded in [`docs/innodata/BASELINE_METADATA.json`](docs/innodata/BASELINE_METADATA.json)).
  - Verified Harbor `0.25.0` container workflow (`nop` reward `0.0` / `oracle` reward `1.0`) and documented Docker WSL2 constraints in [`docs/innodata/HARBOR_025_COMPATIBILITY.md`](docs/innodata/HARBOR_025_COMPATIBILITY.md).
- **Phase 1 — Core Configuration, Secret Hygiene & Repository Isolation:**
  - Centralized Pydantic v2 `Settings` (`backend/core/config.py`) with isolated in-memory source loading (`load_settings()` never mutates `os.environ`) and fail-fast production validation.
  - Explicit dotenv loading (`RTF_ENV_FILE` or `backend/.env` only; never walks parent directories).
  - Centralized log/audit secret redaction (`backend/core/redaction.py`), `PathManager` canonical confinement (`backend/core/path_manager.py`), externalized repository allowlist (`config/repositories.yaml`, `backend/core/repo_allowlist.py`), explicit AI/GitLab error propagation (no silent demo fallback), and pure-ASGI `RequestCorrelationMiddleware` (`X-Request-ID`).
- **Phase 2 — Database Layer, Alembic Migrations & Content-Addressed Artifact Storage:**
  - SQLAlchemy 2.0 ORM (`16` core RepoTask Forge tables + `3` legacy AutoDev-Guardian compatibility tables) and `DatabaseManager` (`backend/core/database.py`).
  - Alembic schema migrations (`backend/alembic/versions/0001_initial_repotask_schema.py`) verified against live PostgreSQL 16 (`alembic upgrade head` and zero-drift `alembic check`).
  - Persistent database-backed `PipelineState` (`backend/core/state.py`, zero in-memory cache) and `ArtifactStore` (`backend/core/artifacts.py`) with SHA-256 deduplication, atomic temp-file writes (`fsync` + `os.replace`), corruption checks, fail-closed access checks, and compensating orphan-blob cleanup.
  - Idempotent, least-privilege legacy SQLite migration helper (`backend/core/legacy_migration.py`, defaulting unmapped users to `viewer`).
- **Phase 3 — Authentication, RBAC, Ownership & Audit Logging:**
  - Argon2id password hashing + HS256 JWT authentication requiring `exp` and `type="access"` claims plus live `is_active` DB verification (`backend/core/auth.py`).
  - Policy-controlled user registration (`REGISTRATION_POLICY=open|disabled|admin_only`, assigning `viewer` role) and shared SlowAPI rate limiting (`backend/core/rate_limit.py`).
  - RBAC guards (`admin`, `operator`, `viewer`), anti-IDOR resource ownership checks (`404` on cross-user access), explicit CLI admin bootstrap with concurrency locking (`backend/manage.py bootstrap-admin`, `backend/core/bootstrap.py`), durable secret-redacted `AuditLog` persistence (`backend/core/audit.py`), and pure-ASGI `RequestBodySizeLimitMiddleware` (`400`/`413`).
- **Phases 4–18:** Repository intelligence, feature generation, Harbor packaging, and NOP/ORACLE pipeline automation are scheduled for upcoming phases; legacy AutoDev-Guardian agent modules remain preserved for backward-compatible testing.

---

## Architecture Overview

```text
AutoDev-Guardian/
├── config/
│   └── repositories.yaml          # Competition allowlist (click, zod, jsoncpp)
├── backend/
│   ├── alembic/                   # Alembic env & initial 19-table PostgreSQL/SQLite migration
│   ├── api/
│   │   ├── auth_routes.py         # /api/auth/{token,register,me}
│   │   ├── dependencies.py        # RBAC & resource ownership authorization guards
│   │   ├── forge_routes.py        # /api/{repositories,projects,jobs,artifacts,admin/*}
│   │   └── routes.py              # Authenticated & ownership-scoped pipeline/research/metrics API
│   ├── core/
│   │   ├── artifacts.py           # Content-addressed SHA-256 ArtifactStore
│   │   ├── audit.py               # Durable & isolated AuditService
│   │   ├── auth.py                # Argon2id + JWT + active-user resolution
│   │   ├── bootstrap.py           # Concurrency-safe initial admin bootstrap
│   │   ├── config.py              # Validated Pydantic v2 Settings
│   │   ├── database.py            # DatabaseManager, PostgreSQL pooling, SQLite pragmas
│   │   ├── legacy_migration.py    # Idempotent legacy SQLite data importer
│   │   ├── middleware.py          # ASGI X-Request-ID & request body size enforcement
│   │   ├── models/                # 16 core entities + 3 legacy pipeline models
│   │   ├── path_manager.py        # Canonical path containment & Windows device/junction guards
│   │   ├── rate_limit.py          # Shared SlowAPI limiter instance
│   │   ├── redaction.py           # Secret scrubbing for logs, errors, and audits
│   │   ├── repo_allowlist.py      # Repository URL/slug canonical validation
│   │   └── repositories/          # ORM repository/locking layer
│   ├── main.py                    # FastAPI app factory (`create_app`) & lifespan wiring
│   ├── manage.py                  # Management CLI (`bootstrap-admin`)
│   └── tests/                     # Phase 1–3, audit, offline, and authenticated API tests
├── frontend/
│   ├── src/                       # React + Vite dashboard UI & Vitest auth/API tests
│   └── vite.config.js
└── docs/innodata/                 # Architecture, audit, security & verification artifacts
```

---

## Quick Start (Local Development)

### 1. Configure Backend Environment

```bash
cd backend
cp .env.example .env
# Edit backend/.env to set a strong JWT_SECRET_KEY (>= 32 chars) and DATABASE_URL
```

In `production`, startup enforces:
- `DATABASE_URL` pointing to PostgreSQL (`postgresql://`, `postgresql+psycopg://`, or `postgresql+psycopg2://`)
- `JWT_SECRET_KEY` at least 32 characters without placeholder substrings
- `DEMO_MODE=false`, `AI_PROVIDER != "demo"`, `GITLAB_MOCK=false`, `DEBUG=false`, and explicit `ALLOWED_ORIGINS` (no `"*"`)
- Schema managed via Alembic (`python -m alembic upgrade head`; `create_tables()` raises `RuntimeError` in production)

### 2. Install Dependencies & Apply Database Migrations

```bash
cd backend
python -m pip install -r requirements.txt
python -m alembic upgrade head
```

### 3. Bootstrap Initial Administrator Account

There is no default seeded admin password. Create the first administrator explicitly:

```bash
cd backend
python manage.py bootstrap-admin --username rootadmin --email admin@repotask.local
# Or non-interactively via an environment variable:
python manage.py bootstrap-admin --username rootadmin --email admin@repotask.local --password-env ADMIN_PW
```

### 4. Start Backend & Frontend Servers

```bash
# Terminal 1 — Backend
cd backend
python -m uvicorn main:app --host 127.0.0.1 --port 8000 --reload

# Terminal 2 — Frontend
cd frontend
npm install --legacy-peer-deps
npm start
```

---

## Running Tests & Security Verification

### Backend Tests (SQLite Offline & Authenticated API Suites)

Run test modules cleanly without cross-process SQLite file collisions:

```bash
cd backend
python -m compileall -q .
python -m pytest tests/test_phase1_foundation.py tests/test_phase2_persistence.py tests/test_phase3_security.py tests/test_phase1_3_audit.py tests/test_offline.py -v
python -m pytest tests/test_api.py -k "not test_real_pypi_fetch" -v
```

> Note: `test_api.py::test_real_pypi_fetch` queries live `pypi.org` and requires outbound internet access. Run full `pytest tests/test_api.py -v` in network-enabled CI or host environments.

### Live PostgreSQL & Alembic Drift Verification

```bash
cd backend
export DATABASE_URL="postgresql+psycopg://postgres:password@localhost:5432/repotask_forge"
export RTF_TEST_POSTGRES_URL="$DATABASE_URL"
python -m alembic upgrade head
python -m alembic check
python -m pytest tests/test_phase2_persistence.py tests/test_phase1_3_audit.py -k postgresql -v
```

### Static Security Scan (Bandit) & Frontend Tests

```bash
cd backend
python -m bandit -r api core -ll

cd ../frontend
npm test
npm run build
```

---

## API Surface Summary

| Category | Endpoints | Access Policy |
|---|---|---|
| **Public Health & Auth** | `GET /health`, `GET /health/ready`, `POST /api/auth/token`, `POST /api/auth/register` | Public (registration governed by `REGISTRATION_POLICY`; rate-limited) |
| **User Profile** | `GET /api/auth/me` | Any active authenticated user |
| **Allowlist & Projects** | `GET /api/repositories`, `GET /api/projects`, `GET /api/projects/{project_id}` | Authenticated (`owner` or `admin`; cross-user access returns `404`) |
| **Project / Job / Artifact Mutation** | `POST/PATCH/DELETE /api/projects*`, `POST /api/projects/{id}/jobs`, `POST/DELETE /api/projects/{id}/artifacts*` | `operator` or `admin` + resource ownership |
| **Artifact Download** | `GET /api/artifacts/{artifact_id}` | Authenticated owner or `admin` + SHA-256 verification |
| **Admin Governance** | `GET /api/admin/users`, `PATCH /api/admin/users/{id}/role`, `GET /api/admin/audit-logs` | `admin` only (`403` + `rbac.denied` audit otherwise) |
| **Legacy Operational Routes** | `POST /api/pipeline/start`, `GET /api/pipelines`, `GET/POST /api/pipeline/{id}*`, `/api/research*`, `/api/gitlab*`, `/api/deploy/{id}`, `/api/agents/status`, `/api/rag/*`, `/api/metrics`, `/api/stats` | Authenticated + RBAC (`operator`/`admin` for mutations) + ownership scoping |

Detailed specifications live in [`docs/innodata/`](docs/innodata/).

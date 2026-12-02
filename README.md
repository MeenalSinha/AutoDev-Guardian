# RepoTask Forge (formerly AutoDev-Guardian)

> Automated, repository-aware coding benchmark and Harbor `0.25.x` task-generation platform — Phases 1–17 implemented and verified (full 18-stage backend DAG from repository acquisition through Harbor NOP/ORACLE validation, Docker AST mutation testing, 7-dimension quality rubric, pairwise diversity verification, secret-scanned ZIP evidence bundling, REST APIs, durable SSE + Redis Pub/Sub, health endpoints, and Prometheus metrics).

RepoTask Forge transforms an officially allowlisted target repository (`pallets/click`, `colinhacks/zod`, or `open-source-parsers/jsoncpp`) into five substantively different feature-development benchmark tasks without mutating or conflating the target benchmark repository with the Forge application codebase.

---

## Current Implementation Status (Phases 0–17 Complete)

- **Phase 0 — Verification & Baseline Selection:**
  - Verified benchmark baseline: `pallets/click` tag `8.5.1`, commit SHA `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1` (recorded in [`docs/innodata/BASELINE_METADATA.json`](docs/innodata/BASELINE_METADATA.json)).
  - Verified Harbor `0.25.0` container workflow (`nop` reward `0.0` / `oracle` reward `1.0`) and documented Docker WSL2 constraints in [`docs/innodata/HARBOR_025_COMPATIBILITY.md`](docs/innodata/HARBOR_025_COMPATIBILITY.md).
- **Phase 1 — Core Configuration, Secret Hygiene & Repository Isolation:**
  - Centralized Pydantic v2 `Settings` (`backend/core/config.py`) with isolated in-memory source loading (`load_settings()` never mutates `os.environ`) and fail-fast production validation.
  - Explicit dotenv loading (`RTF_ENV_FILE` or `backend/.env` only; never walks parent directories).
  - Centralized log/audit secret redaction (`backend/core/redaction.py`), `PathManager` canonical confinement (`backend/core/path_manager.py`), externalized repository allowlist (`config/repositories.yaml`, `backend/core/repo_allowlist.py`), explicit AI/GitLab error propagation (no silent demo fallback), and pure-ASGI `RequestCorrelationMiddleware` (`X-Request-ID`).
- **Phase 2 — Database Layer, Alembic Migrations & Content-Addressed Artifact Storage:**
  - SQLAlchemy 2.0 ORM (`24` Forge & legacy tables via Alembic `0004_phases_11_13_tasks.py`) and `DatabaseManager` (`backend/core/database.py`).
  - Alembic schema migrations (`0001_initial_repotask_schema.py`, `0002_phases_4_6_runner.py`, `0003_phases_7_10_features.py`, `0004_phases_11_13_tasks.py`) verified against live PostgreSQL 16 (`alembic upgrade head`, round-trip downgrade/upgrade, and zero-drift `alembic check`).
  - Persistent database-backed `PipelineState` (`backend/core/state.py`) and SHA-256 `ArtifactStore` (`backend/core/artifacts.py`).
- **Phase 3 — Authentication, RBAC, Ownership & Audit Logging:**
  - Argon2id + HS256 JWT authentication, policy-controlled registration, SlowAPI rate limiting, RBAC guards (`admin`, `operator`, `viewer`), anti-IDOR resource ownership (`404`), admin bootstrap CLI (`backend/manage.py bootstrap-admin`), secret-redacted `AuditLog`, and ASGI body size limits (`400`/`413`).
- **Phase 4 — Distributed Execution, Redis, Celery & Durable 18-Stage Orchestration:**
  - Redis 7 broker & cancellation control plane + Celery (`acks_late`, JSON-only, boot reconciliation) in `backend/worker/`.
  - Transactional `JobOutbox`, 18-stage DAG registry (`worker/dag.py`), lease-fenced coordinator (`worker/coordinator.py`), stale lease recovery (`worker/recovery.py`), cooperative cancellation (`worker/cancellation.py`), and honest `BLOCKED` reporting for unimplemented Phases 7–18 stages.
- **Phase 5 — Safe Git Acquisition, Cleanliness, Identity & Stable Commit Selection:**
  - Allowlist-enforced `RepoAcquirer`, `CleanRepoVerifier`, `RepositoryIdentityVerifier`, `CommitSelector`, tar archival, and idempotent `RepositorySnapshot` + `BaselineVerification` persistence (`backend/services/repo_service.py`, `backend/services/baseline_service.py`, `backend/worker/stage_handlers.py`).
- **Phase 6 — Isolated Docker Execution Runner & Security Hardening:**
  - Non-root offline `runner/python-click-runner/Dockerfile` (`USER 10001:10001`, `git`, `less`, `pytest`, `flit-core`).
  - Hardened Docker SDK `ExecutionRunner` (`backend/services/execution_runner.py`) enforcing `--cap-drop=ALL`, `no-new-privileges:true`, `--network=none`, read-only rootfs, bounded `/tmp` tmpfs, CPU/RAM/PID quotas, host secret scrubbing, timeouts, cancellation kill, `defusedxml` JUnit XML parsing, and label-scoped orphan cleanup.
  - Verified live `pallets/click` `8.5.1` (`cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`) inside isolated container: **`2434 passed, 0 failed, 24 skipped, 1 xfailed, 31000 deselected`** ([`docs/innodata/BASELINE_TEST_RESULTS.json`](docs/innodata/BASELINE_TEST_RESULTS.json)).
- **Phase 7 — Language-Aware Repository Intelligence (Stage 5):**
  - Pure-AST Python analyzer, symbol & call/inheritance graph (`SymbolGraph`), documentation & changelog indexer (`DocIndexer`), test-to-source mapper (`TestSourceMapper`), and hybrid BM25 + optional embedding retrieval persisted to PostgreSQL `RepositoryIndex` + SHA-256 `ArtifactStore` (`backend/services/repo_intelligence/`). Zero host import/execution of target repository code.
- **Phase 8 — Provider-Independent AI Gateway & Telemetry:**
  - Multi-provider HTTPX gateway (`openai`, `anthropic`, `gemini`, `ollama`, `openai_compatible`) in `backend/services/llm/` with external YAML prompts (`backend/services/llm/prompts/`), `<untrusted_repo_content>` anti-injection delimiters, Pydantic v2 structured output repair, Redis+PG rate limiting, budget guards, and `LLMCallLog` accounting. Zero silent demo fallback.
- **Phase 9 — Feature Opportunity Discovery & Novelty Verification (Stages 6–7):**
  - Subsystem-grounded `DiscoveryService` (`backend/services/discovery_service.py`) with deterministic bug-fix/refactor rejection and 5-dimension explainable scoring; deterministic `NoveltyVerifier` (`backend/services/novelty_verifier.py`) checking AST symbols & inherited parameters, decorators, docs/changelogs, read-only upstream Git history, and pairwise deduplication to select `>=5` diverse `verified_novel` tasks.
- **Phase 10 — Feature Specification & Anti-Leakage Linter (Stage 8):**
  - `SpecGenerator` & `SpecLinter` (`backend/services/spec_generator.py`, `backend/services/spec_linter.py`) producing immutable, SHA-256 locked `instruction.md` artifacts guaranteed free of hidden tests, diffs, verifier paths, internal workspace IDs, or vague acceptance criteria.
- **Phase 11 — Reference Patch Generation & Verification (Stage 9):**
  - `PatchGenerator` & `PatchVerifier` (`backend/services/patch_generator.py`, `backend/services/patch_verifier.py`, `backend/services/offline_policy.py`) emitting `ImplementationPlan`, SHA-256-verified unified diffs, and LF `solution/solve.sh` scripts validated via static path/binary/symlink rules, disposable git clone `git apply --check`, AST delta offline/security policy, and isolated Docker `py_compile`.
- **Phase 12 — Feature Test Generation, Regression Selection & Differential Validation (Stages 10–11):**
  - Spec-only `TestGenerator` (`backend/services/test_generator.py`), Phase 7 impact-ranked `RegressionSelector` (`backend/services/regression_selector.py`), offline LF `tests/test.sh` reward script, and `DifferentialValidator` (`backend/services/differential_validator.py`) proving `NOP=0` (baseline feature fail & regression pass) and `ORACLE=1` (patched full pass) inside isolated Docker containers.
- **Phase 13 — Harbor `0.25.x` Task Packager & Lint Gate (Stage 12):**
  - `HarborPackager` (`backend/services/harbor_packager.py`) atomically emitting Harbor `0.25.0` schema `1.4` directories (`instruction.md`, `tomli_w` `task.toml`, digest-pinned non-root `environment/Dockerfile`, `solution/`, `tests/`), deterministic `.tar.gz` SHA-256 manifests, visibility separation checks, and live `harbor lint --json` + `Task.is_valid_dir()` validation.
- **Phase 14 — Automated Harbor NOP & ORACLE Validation Engine (Stages 13–14):**
  - Real `harbor 0.25.0` CLI orchestration (`HarborValidator`, `HarborContainerCleanup`, `HarborValidationRepairService`, `backend/worker/stage_handlers_phase14.py`, Alembic `0005_phase14_validation_runs.py`) executing `harbor run -a nop -k 1 --no-delete -y` (`reward == 0.0`) and `harbor run -a oracle -k 1 --no-delete -y` (`reward == 1.0`), persisting trial logs prior to ownership-verified container cleanup, isolating Docker socket behind `harbor-docker-proxy` + `harbor-worker`, and running bounded ORACLE patch repair (`v2+`).
- **Phase 15 — Mutation Testing, Task Quality Rubric & Diversity Verification (Stages 15–16):**
  - Patch-scoped AST `MutationTester` (`backend/services/quality/`) executing per-mutant `--network=none` Docker runs via `ExecutionRunner`, strict 7-state classification (`KILLED / (KILLED + SURVIVED)` excluding `INFRASTRUCTURE_ERROR`/`INVALID`, `NULL` on zero valid denominator), `QualityAssessor` 7-dimension rubric with fail-closed overrides, and multi-modal `DiversityVerifier` selecting 5 non-duplicate tasks.
- **Phase 16 — Evidence Bundling, Secret Scanning & Reproducibility Export (Stages 17–18):**
  - `EvidenceReporter` (`JOB_EVIDENCE.json`, `VALIDATION_REPORT.md`) validating complete provenance and artifact SHA-256 integrity, `SecretScanner` copy-only redaction & `THR-06` blocking, and `BundleExporter` emitting deterministic ZIP archives (`reviewer`/`public`/`internal`), `SHA256SUMS.json`, round-trip extraction verification, and immutable `EvidenceBundle` records.
- **Phase 17 — API Surface, Durable SSE, Health & Prometheus Observability:**
  - Modular FastAPI routers (`repo_routes.py`, `job_routes.py`, `task_routes.py`, `event_routes.py`, `health_routes.py`, `metrics_routes.py`), durable `JobEvent` + Redis Pub/Sub `Last-Event-ID` streaming, `/health/{live,ready,infrastructure}`, and bounded-cardinality `/metrics` (`prometheus-client==0.26.0`).
- **Phases 18–19:** Frontend UI redesign (`frontend/`) and final competition submission assembly remain scheduled next.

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
│   ├── core/                      # Config, auth/RBAC, redaction, PathManager, ORM, repos
│   ├── services/                  # Repo acquisition, Docker runner, AST intel, AI Gateway, discovery & specs
│   ├── worker/                    # Phase 4 Celery app, outbox, 18-stage DAG coordinator (Stages 1–8 wired)
│   ├── main.py                    # FastAPI app factory (`create_app`) & lifespan wiring
│   ├── manage.py                  # Management CLI (`bootstrap-admin`)
│   └── tests/                     # Phase 1–10, audit, offline, Docker security & API tests
├── runner/
│   └── python-click-runner/       # Non-root offline Click Dockerfile (UID 10001)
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
python -m pytest tests/test_phase1_foundation.py tests/test_phase2_persistence.py tests/test_phase3_security.py tests/test_phase1_3_audit.py tests/test_phase4_orchestration.py tests/test_phase5_repo_acquisition.py tests/test_phase7_repo_intelligence.py tests/test_phase8_llm_gateway.py tests/test_phase9_discovery.py tests/test_phase9_novelty.py tests/test_phase10_spec_linter.py tests/test_phase10_spec_generator.py tests/test_phase7_10_e2e_click.py tests/test_offline.py -k "not live_redis and not postgresql" -v
python -m pytest tests/test_phase6_execution_runner.py tests/test_phase5_6_e2e_click.py -v
python -m pytest tests/test_api.py -k "not test_real_pypi_fetch" -v
```

> Note: `test_api.py::test_real_pypi_fetch` queries live `pypi.org` and `test_phase6_execution_runner.py` / `test_phase5_6_e2e_click.py` run live Docker containers (`docker build -t repotask-forge/python-click-runner:3.12 runner/python-click-runner`).

### Live PostgreSQL, Redis & Celery Worker Verification

```bash
cd backend
export DATABASE_URL="postgresql+psycopg://postgres:password@localhost:5432/repotask_forge"
export RTF_TEST_POSTGRES_URL="$DATABASE_URL"
export RTF_TEST_REDIS_URL="redis://:password@localhost:6379/0"
python -m alembic upgrade head
python -m alembic check
python -m pytest tests/test_phase2_persistence.py tests/test_phase1_3_audit.py -k postgresql -v
python -m pytest tests/test_phase4_orchestration.py -k live_redis -v
```

### Static Security Scan (Bandit) & Frontend Tests

```bash
cd backend
python -m bandit -r api core worker services -ll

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
| **Repo Intelligence, LLM, Candidates & Specs** | `GET /api/jobs/{id}/repository-index*`, `/llm-usage`, `/candidates*`, `/specifications*` | Authenticated owner or `admin` (`404` on cross-user access) |
| **Harbor Tasks & Validation Matrix** | `GET /api/jobs/{id}/harbor-tasks*`, `/validations*`, `/validation-summary` | Authenticated owner or `admin` (`404` on cross-user access) |
| **Admin Governance** | `GET /api/admin/users`, `PATCH /api/admin/users/{id}/role`, `GET /api/admin/audit-logs` | `admin` only (`403` + `rbac.denied` audit otherwise) |
| **Legacy Operational Routes** | `POST /api/pipeline/start`, `GET /api/pipelines`, `GET/POST /api/pipeline/{id}*`, `/api/research*`, `/api/gitlab*`, `/api/deploy/{id}`, `/api/agents/status`, `/api/rag/*`, `/api/metrics`, `/api/stats` | Authenticated + RBAC (`operator`/`admin` for mutations) + ownership scoping |

Detailed specifications live in [`docs/innodata/`](docs/innodata/).

# Existing Project Audit: AutoDev-Guardian

**Audit Scope:** Complete static and empirical audit of `c:\Users\Meenal Sinha\Downloads\AutoDev-Guardian` conducted on `2026-12-01`.  
**Key Principle:** Every assessment below is grounded in direct inspection of source files and actual execution results, ignoring unverified claims in `README.md`.

---

## 1. Documentation vs. Reality Discrepancies

| Area | Claim in `README.md` / Docstrings | Actual Verified Reality | Evidence |
|---|---|---|---|
| **Test count** | "54 tests. Zero mocks in core logic. Real implementations throughout." | **91 tests** across two files: `backend/tests/test_offline.py` (**30 tests**) and `backend/tests/test_api.py` (**61 tests**). `test_api.py` fails to collect from workspace root in sandbox due to `load_dotenv()`, and fails 4/61 tests in an offline/global environment. | `backend/tests/test_offline.py`, `backend/tests/test_api.py`, pytest output |
| **Frontend tests** | CI workflow (`ci.yml`) implies full verification | `frontend/package.json` `"test"` script is `echo "Tests skipped in Vite build" && exit 0`. **0 frontend tests exist.** | `frontend/package.json:20` |
| **Vector DB / RAG** | "FAISS-backed store for code, docs, and past MRs" (`vector_db.py:2`) | `SimpleVectorStore` is **always** instantiated (`vector_db.py:72`) using word-set overlap on 7 hardcoded seed strings (`vector_db.py:76-105`). `faiss` is imported at module top (`vector_db.py:15`, throwing Windows SEH `0xc0000008` in Python 3.14) and exposed in `stats()`, **never actually used for indexing or search**. | `backend/core/vector_db.py:14-166` |
| **Deployment Agent** | "Builds a Docker image... Runs health checks against the deployed service" (`deployment_agent.py:6-7`) | `_simulate_docker_build()` only checks 6 string literals (`FROM`, `WORKDIR`, etc.) in a generated Dockerfile, adds `+ 1.8` seconds to duration, and hardcodes `image_size_mb: 142.3, layers: 7`. `_run_health_checks()` catches connection errors to `localhost:8080` and returns `healthy: True, simulated: True`. | `backend/agents/deployment_agent.py:87-142` |
| **Docker Sandbox** | `sandbox/Dockerfile` and `docker-compose.yml` describe isolated execution | `backend/` **never invokes** `sandbox/Dockerfile` or `sandbox/run_benchmark.py`. `test_runner.py` and `research_agent.py` execute AI-generated code directly on the host via `subprocess.run([sys.executable, ...])`. | `backend/agents/test_runner.py:112`, `backend/agents/research_agent.py:108` |
| **Test Coverage** | `test_runner.py` reports `coverage_pct` | Never runs `pytest --cov`. If `pytest_cov` is importable, it fabricates `round((passed / max(passed + failed, 1)) * 85 + 10, 1)`. | `backend/agents/test_runner.py:247-257` |
| **Security Triage** | "AI patch generation" (`README.md:47`) + Bandit SAST | Runs Bandit if in `PATH`; otherwise silently falls back to 8 regexes while still setting `"real_sast": True` (`security_agent.py:235`). If Bandit returns 0 findings, sets `"sast_tool": "regex"` (`security_agent.py:236`). AI-generated patched code in `analysis` is **never applied** or passed to `test_runner`. | `backend/agents/security_agent.py:79-246` |
| **Dependency Healer** | "Live CVE database check" (`README.md:40`) | Queries live PyPI JSON API for latest versions, but CVE checking uses a **hardcoded dict of 10 packages** (`_KNOWN_CVES`). When no `requirements_txt` is supplied, scans a hardcoded vulnerable `_DEFAULT_REQUIREMENTS`. | `backend/agents/dependency_agent.py:27-74` |
| **Auto-Research Demo** | "Real iterative benchmarks" | In `DEMO_MODE=true` (or silent fallback), `_research_agent_mock()` returns the exact same hardcoded `find_duplicates` O(n) rewrite regardless of input code, and `orchestrator.py` does not pass the final optimized code back into tests or export. | `backend/core/mistral_client.py:352-464`, `backend/core/orchestrator.py:148-160` |
| **GitLab Integration** | "Issue -> Branch -> MR -> CI Pipeline" | Mock mode by default (`GITLAB_MOCK=true`); even in real mode, `simulate_full_workflow()` **never creates a git branch or commits code** — it calls `create_merge_request` with `source_branch=f"autodev/feature-{pipeline_id}"` without pushing code, and falls back silently to in-memory dicts on API failure. | `backend/gitlab/client.py:144-148,227-294` |

---

## 2. Actual Backend Architecture & Module Classification

| Module | File Path | Actual Responsibility | Classification | Rationale |
|---|---|---|---|---|
| **App Entrypoint** | `backend/main.py` | FastAPI lifespan, `load_dotenv()`, CORS, slowapi rate limiter, 10MB body size check, `/health`. | `REUSABLE_AFTER_REFACTORING` | `load_dotenv(override=False)` without explicit path walks parent dirs (causing `PermissionError` in sandbox); needs structured Pydantic settings. |
| **API Routes** | `backend/api/routes.py` | Pipeline CRUD/SSE/ZIP export, research trigger, GitLab proxy, stats/metrics. | `REUSABLE_AFTER_REFACTORING` | **Zero authentication** (`require_user` is missing on all routes); uses raw `threading.Thread`; domain is snippet SDLC rather than repo-to-Harbor tasks. |
| **Auth Routes** | `backend/api/auth_routes.py` | `/auth/token`, `/auth/register`, `/auth/me`. | `REUSABLE_AFTER_REFACTORING` | Solid OAuth2 + Pydantic validation; lacks RBAC, refresh tokens, and user-ownership enforcement on resources. |
| **Auth Core** | `backend/core/auth.py` | Argon2id hashing (`argon2-cffi`), JWT HS256 (`python-jose`), `seed_default_user()`. | `REUSABLE_AFTER_REFACTORING` | Good Argon2id parameters; insecure hardcoded fallback `SECRET_KEY` and `DEFAULT_ADMIN_PASSWORD`, and logs plaintext admin password (`auth.py:191-195`). |
| **Database** | `backend/core/database.py` | SQLAlchemy 2.0 models (`users`, `pipelines`, `pipeline_logs`, `research_sessions`) + repositories. | `REUSABLE_AFTER_REFACTORING` | Clean SQLAlchemy 2.0 patterns, but schema is wrong for RepoTask Forge (no repos, snapshots, baseline runs, tasks, Harbor trials, artifacts) and has no Alembic migrations. |
| **State Store** | `backend/core/state.py` | Thread-safe `RLock` in-memory cache with write-through to SQLite. | `REQUIRES_REPLACEMENT` | In-memory cache + daemon threads break multi-worker horizontal scaling (Celery/Redis) and orphan `running` jobs across restarts; `_write_db` swallows errors silently. |
| **Orchestrator** | `backend/core/orchestrator.py` | Runs 7 sequential stages in a daemon `threading.Thread` with per-stage `try/except`. | `REQUIRES_REPLACEMENT` | Hardcoded 7-stage linear snippet flow; swallows stage failures and continues; no durable queue, retries, or DAG dependencies. |
| **AI Client** | `backend/core/mistral_client.py` | Calls Ollama (`mistral`) -> HF Inference -> `_demo_mock()`. | `REQUIRES_REPLACEMENT` | Hardcoded models/URLs, no structured JSON schema enforcement, no token/cost tracking, silent fallback to fake demo mocks even when `DEMO_MODE=false`. |
| **Vector DB** | `backend/core/vector_db.py` | In-memory word-overlap search with 7 hardcoded examples. | `REQUIRES_REPLACEMENT` | Not real vector/AST retrieval; unsuitable for indexing full repositories like `pallets/click`. |
| **Logging** | `backend/core/logging_config.py` | `structlog` JSON/console config + `request_id_var`. | `REUSABLE` | Clean `structlog` setup; needs secret redaction processor and `request_id_var` middleware binding. |
| **Reasoning Logger** | `backend/core/reasoning.py` | Formats `[DECISION]`, `[ANALYSIS]`, `[AUTONOMOUS CHOICE]` log entries. | `REUSABLE_AFTER_REFACTORING` | Good structured event concept; should persist structured events to DB/Celery instead of `PipelineState` string formatting. |
| **Feature Agent** | `backend/agents/feature_agent.py` | Keyword-based domain classifier + single prompt to `call_mistral`. | `REQUIRES_REPLACEMENT` | Designed for standalone FastAPI snippets, not repository-aware feature discovery, specs, or unified git patches. |
| **Dependency Agent** | `backend/agents/dependency_agent.py` | Parses `requirements.txt`, queries PyPI JSON API in parallel, checks 10 hardcoded CVEs. | `NOT_APPLICABLE` (partial utility) | RepoTask Forge must install target repo dependencies (`pyproject.toml`/`flit_core`) inside isolated containers, not rewrite a snippet's `requirements.txt`. |
| **Security Agent** | `backend/agents/security_agent.py` | Runs `bandit` CLI (or regex fallback) + AI report on a single code string. | `REUSABLE_AFTER_REFACTORING` | Bandit/SAST scanning can be adapted as a safety gate for generated patches/tests, provided silent regex fallback and fake `real_sast` flags are removed. |
| **Test Runner** | `backend/agents/test_runner.py` | Extracts ````python` blocks, generates smoke tests, runs `pytest --json-report` on host. | `REQUIRES_REPLACEMENT` | Executes untrusted code on host, swallows `pytest` CLI errors as `0/0` passed, fabricates `coverage_pct`. Must be replaced by Dockerized repo test runner + Harbor verifier. |
| **Deployment Agent** | `backend/agents/deployment_agent.py` | Writes hardcoded FastAPI Dockerfile, simulates build & health checks. | `REQUIRES_REPLACEMENT` | Simulated build/healthchecks (`+1.8s`, fake `142.3MB`) and `UnboundLocalError` bug when `test_result` is falsy. Replaced by real Harbor `environment/Dockerfile` builder & Docker runner. |
| **Research Agent** | `backend/agents/research_agent.py` | Runs `timeit` + `tracemalloc` in host subprocesses over 4 LLM iterations. | `NOT_APPLICABLE` | Performance micro-benchmarking loop is unrelated to RepoTask Forge's benchmark-task generation factory. |
| **GitLab Client** | `backend/gitlab/client.py` | Mock/real GitLab REST v4 client (`issues`, `mrs`, `pipelines`). | `NOT_APPLICABLE` (or optional export) | RepoTask Forge uses GitHub/Git locally for `pallets/click` and exports Harbor packages, not GitLab MRs. |
| **Sandbox** | `sandbox/Dockerfile`, `sandbox/run_benchmark.py` | Unused container template with `network none`, `256m` RAM, non-root user. | `REUSABLE_AFTER_REFACTORING` | Good conceptual flags (`--network none`, `--read-only`, non-root), but completely unwired and only supports single-file `timeit`. |

---

## 3. Frontend Audit (`frontend/`)

- **Stack:** React 18.2, React Router 6.21.3 (declared in `package.json`, though `App.js` uses `useState('command')` instead of URL routing!), Recharts 2.10.3, Vite 5.4.21.
- **Build & Test Reality:**
  - Lockfile: **None** (`package-lock.json`, `pnpm-lock.yaml`, `yarn.lock` all absent).
  - `npm install --legacy-peer-deps` succeeds (152 packages, 4 npm audit vulnerabilities: 3 moderate, 1 high).
  - `npm test` is a no-op (`echo "Tests skipped in Vite build" && exit 0`).
  - `npm run build` succeeds in `5.30s`, producing `build/` (`639 modules`, `main-IbltYl5T.js` 624.58 kB > 500 kB warning).
- **UI/UX & Integration Findings:**
  - `App.js` authenticates on boot via `tokenStore.get()` -> `api.me()`, defaulting to `CommandCenter`.
  - `Login.js:78` displays hardcoded default credentials (`admin / AdminPass123!`) directly in the UI.
  - `CommandCenter.js` and `Pipelines.js` implement useful log-streaming/polling patterns (`usePolling.js`), filterable decision feeds, and ZIP artifact download, which can be adapted for RepoTask Forge job monitoring.
  - `Research.js`, `Deployment.js`, `GitLab.js`, `Security.js`, and `KnowledgeBase.js` are tightly coupled to AutoDev-Guardian's 7-stage snippet pipeline and must be redesigned in Phase 18 for RepoTask Forge (Repositories, Baseline Verification, Feature Candidates, Reference Patches, Harbor Validation Matrix, Quality/Diversity Reports).
  - `frontend/Dockerfile` healthcheck runs `curl -f http://localhost/` (which fails if `curl` isn't in `nginx:1.25-alpine`, while `docker-compose.yml` overrides healthcheck to `http://localhost/nginx-health`).

---

## 4. Evidence-Based Capability Matrix

| Feature | Claimed Functionality | Actual Implementation | Verification Performed | Status |
|---|---|---|---|---|
| **Auth (Login/Register/JWT)** | Argon2id + JWT HS256 auth | Real Argon2id + HS256 JWT in `core/auth.py`; routes `/api/auth/*` work, but **other API routes lack auth guards**. | `test_offline.py` + `test_api.py` executed | **Partial** (works on `/auth/*`, missing on `/api/*`) |
| **Feature Code Generation** | Mistral 7B + RAG generates feature code & tests | `DEMO_MODE=true` default + silent fallback returns hardcoded FastAPI snippet regardless of prompt. | Static trace + `test_mistral_demo_feature_mock_returns_code` | **Partial / Simulated by default** |
| **RAG / Vector DB** | FAISS-backed semantic code retrieval | In-memory set-intersection over 7 static examples; `faiss` never used. | Static trace + `test_vector_db_*` | **Simulated / Misleading** |
| **Dependency Healing** | Live PyPI + CVE DB check | Real `pypi.org` HTTP query + hardcoded 10-package CVE dict. | Static trace + `test_api.py` (`test_real_pypi_fetch` failed offline) | **Partial** |
| **Security Triage (SAST)** | Real Bandit SAST + AI patching | Calls `bandit` CLI; silently falls back to regex if `bandit` missing; AI patch is never applied. | `test_api.py` ran regex fallback (`bandit` not installed) | **Partial** |
| **Test Execution** | Real pytest subprocess with JSON report & coverage | Runs `pytest` on host; silently returns `0/0` when `pytest-json-report` missing; fabricates `coverage_pct`. | `test_api.py` failed (`test_real_pytest_passes`: `0 == 2`) | **Broken / Partial** |
| **Deployment** | Docker build + live health checks | Pure simulation (`_simulate_docker_build` + fake `healthy: True`); `UnboundLocalError` if `test_result` empty. | Static trace + `test_deployment_agent_direct` | **Simulated** |
| **Auto-Research** | Iterative `timeit` optimization | Real `timeit` subprocess on host, but demo mock always supplies pre-canned O(n) rewrite. | Static trace + `test_real_benchmark_*` | **Partial (unsafe host exec)** |
| **GitLab Workflow** | Issue -> Branch -> MR -> CI | In-memory mock by default; never creates git branches or commits. | Static trace + `test_gitlab_*` | **Simulated** |
| **State Persistence** | SQLite write-through | Real SQLAlchemy write-through, but non-atomic with in-memory dict; daemon threads lost on restart. | `test_database_write_through` passed; `test_zzz_cleanup` failed WinError 32 | **Partial** |
| **Repo-to-Harbor Task Factory** | Target RepoTask Forge mission | Does not exist anywhere in AutoDev-Guardian. | Full codebase audit | **Missing** |

---

## 5. Test Execution Summary

Detailed machine-readable execution logs are recorded in [`BASELINE_TEST_RESULTS.json`](./BASELINE_TEST_RESULTS.json).

- **Backend Offline Suite (`tests/test_offline.py`):** `30 passed, 0 failed` in `17.71s` (with `Windows fatal exception: code 0xc0000008` emitted to stderr by `faiss` on Python 3.14.2 and 1,232 deprecation warnings).
- **Backend API Suite (`tests/test_api.py`):**
  - From workspace root without `.env`: **0 collected, 1 error** (`PermissionError: 'C:\\Users\\Meenal Sinha\\.env'`).
  - In isolated scratch copy with `.env`: **61 collected: 57 passed, 4 failed** (`42.12s`). Failures: `test_real_pypi_fetch` (sandbox blocks network), `test_real_pytest_passes` & `test_real_pytest_detects_failures` (`pytest-json-report` missing + silent error swallowing in `test_runner.py`), `test_zzz_cleanup` (`PermissionError [WinError 32]` deleting open SQLite DB).
- **Frontend:** `npm test` = skipped (`exit 0`); `npm run build` = passed (`5.30s`).

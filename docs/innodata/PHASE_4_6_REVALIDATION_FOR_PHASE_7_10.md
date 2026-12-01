# Phase 4–6 Independent Revalidation (Gate Before Phases 7–10)

**Branch:** `repotask-forge-phases-7-10`  
**Status:** **PASS — REMEDIATED AND READY FOR PHASES 7–10**

---

## 1. Revalidation Scope

Before beginning Phases 7–10, all Phase 1–6 foundations, worker orchestration, repository acquisition/verification, hardened Docker execution runner, frontend build/tests, static checks, and the full multi-container Docker Compose stack were independently re-executed and verified.

---

## 2. Multi-Container Docker Compose Defects Found & Fixed

Running `docker compose -p rtf_reval up -d --build --wait` exposed five production-blocking defects in the pre-existing container packaging and Compose topology that had not been exercised end-to-end before:

| # | Defect Observed | Root Cause | Fix Applied | Verified Result |
|---|---|---|---|---|
| 1 | `backend` failed startup with `PermissionError: [Errno 13] Permission denied: '/app/var/workspaces'` | `backend_data:/app/var` initialized owned by `root:root` because `/app/var/*` was absent in [Dockerfile](../../backend/Dockerfile) before switching to `USER appuser` | Pre-created `/app/var/{workspaces,artifacts,tmp,repos}` and ran `chown -R appuser:appgroup /app` | `backend`, `worker`, and `beat` start cleanly as non-root `appuser` |
| 2 | `git` binary missing inside `backend` and `worker` containers | [Dockerfile](../../backend/Dockerfile) installed only `curl` via `apt-get` | Installed `curl git ca-certificates` in [Dockerfile](../../backend/Dockerfile) | `shutil.which('git') -> /usr/bin/git` inside `worker` |
| 3 | `worker` crashed on Beat tasks with `UndefinedTable: relation "generation_jobs" does not exist` | Fresh Compose PostgreSQL volumes had no pre-startup Alembic migration step | Added dedicated one-shot `migrate` service (`python -m alembic upgrade head`) in [docker-compose.yml](../../docker-compose.yml) with `service_completed_successfully` dependencies on `backend`, `worker`, and `beat` | Schema migrated cleanly before `backend`/`worker`/`beat` boot |
| 4 | `./config/repositories.yaml` was not mounted into `backend`, `worker`, or `beat` | Compose services had `DATA_ROOT: /app/var` without `./config:/config:ro` or `RTF_REPO_ALLOWLIST_PATH` | Mounted `./config:/config:ro` and set `RTF_REPO_ALLOWLIST_PATH: /config/repositories.yaml` in [docker-compose.yml](../../docker-compose.yml) | Live Compose `GET /api/repositories` returned all 3 allowlisted repositories |
| 5 | Remote Docker runner inside `worker` (`tcp://docker-proxy:2375`) failed with `403 Forbidden` on `/volumes/create` | `docker-proxy` set `VOLUMES: 0`, blocking ephemeral remote volume creation used by `ExecutionRunner` | Enabled `VOLUMES: 1` (keeping `EXEC: 0`, `NETWORKS: 0`, `BUILD: 0`, `SWARM: 0`, `AUTH: 0`, `SECRETS: 0`) in [docker-compose.yml](../../docker-compose.yml) | Live `worker` -> `docker-proxy` -> isolated `--network=none` container returned `CLASSIFICATION: SUCCESS`, `EXIT: 0`, `STDOUT: '42'` |

In addition, `backend/.dockerignore` and `frontend/.dockerignore` were added (and obsolete top-level `version: "3.9"` removed from [docker-compose.yml](../../docker-compose.yml)) so `frontend` builds do not transfer local `node_modules/` into Docker build context.

---

## 3. Revalidation Check Results (Observed After Compose Fixes)

| Suite / Check | Scope | Result |
|---|---|---|
| Docker Compose Multi-Container Stack (`rtf_reval`) | `postgres`, `redis`, `migrate`, `backend`, `docker-proxy`, `worker`, `beat`, `frontend` | All runtime services healthy; `migrate` exited `0`; `/health/ready` returned `200`; frontend `/` returned `200`; `/api/auth/register` + `/api/auth/token` + `/api/repositories` returned `200`; `worker` executed hardened `--network=none` container via `tcp://docker-proxy:2375` (`EXIT: 0`); torn down cleanly (`down -v`) |
| Phases 1–4 Backend Tests (SQLite / API / Offline) | `test_phase1_foundation.py`, `test_phase2_persistence.py`, `test_phase3_security.py`, `test_phase1_3_audit.py`, `test_offline.py`, `test_api.py`, `test_phase4_orchestration.py` (`-k "not test_real_pypi_fetch and not live_redis and not postgresql"`) | **134 passed**, 4 deselected (`203.80s`) |
| Phases 5–6 Git, Docker Security & Click Baseline Tests | `test_phase5_repo_acquisition.py`, `test_phase6_execution_runner.py`, `test_phase5_6_e2e_click.py` | **11 passed** (`103.83s`) |
| Backend Bytecode & Bandit SAST | `python -m compileall -q ...` & `bandit -r backend/api backend/core backend/worker backend/services -ll -q` | Exit `0` (0 Medium/High findings) |
| Frontend Unit Tests & Production Build | `vitest run` & `vite build` | **2 test files, 6 passed**; Vite production bundle built (`639` modules transformed) |

---

## 4. Gate Decision

Phases 4–6 (plus Compose packaging and remote Docker socket proxy execution) are verified and stabilized. Proceeding to **Phase 7 — Repository Intelligence**.

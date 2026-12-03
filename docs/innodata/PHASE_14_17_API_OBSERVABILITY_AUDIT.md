# Phase 14–17 API, SSE, Health & Metrics Audit

**Audit Branch:** `repotask-forge-phases-14-17-audit`

## 1. API Routes, RBAC, IDOR & Rate Limiting
- **Routes Audited:** `backend/api/repo_routes.py`, `backend/api/job_routes.py`, `backend/api/task_routes.py`, `backend/api/event_routes.py`, `backend/api/health_routes.py`, `backend/api/metrics_routes.py`, and `backend/core/rate_limit.py`.
- **Authorization & Ownership:**
  - Operator-only mutating actions (`POST /repositories/{owner}/{repo}/acquire`, `POST /jobs/{job_id}/evidence/export`, `POST /jobs/{job_id}/harbor-tasks/{task_id}/validate`) enforce `require_operator`.
  - Job/task/bundle endpoints enforce `authorize_job` / `authorize_harbor_task` and filter `GET /jobs` by `GenerationJob.owner_id == current_user.id` for non-admin users.
- **Rate Limiting (`backend/core/rate_limit.py`):** `ACTIVE_RATE_LIMIT_SETTINGS` `ContextVar` isolates per-app `Settings` across ASGI test/runtime instances.

## 2. Durable SSE & Cursor Handling
- **`backend/api/event_routes.py` & `JobEventRepository.list_for_job` (`backend/core/repositories/core_repos.py`):**
  - Query-string auth tokens (`token`, `access_token`, `jwt`, `auth`) are explicitly rejected with `401`.
  - `Last-Event-ID` lookup filters strictly by `(JobEvent.job_id == job_id, JobEvent.event_id == after_event_id)` — malformed or cross-job cursors never leak other jobs' events or raise 500s.
  - Redis Pub/Sub subscription (`redis_channel_for_job`) degrades cleanly to DB polling when Redis is unavailable.
  - Concurrent SSE client cap (`SSE_CONNECTION_REGISTRY`) releases cleanly in `finally` and updates `repotask_sse_active_connections`.

## 3. Health & Prometheus Observability
- **`/health` and `/health/live`:** Public liveness returning only `status`, `service`, `version`.
- **`/health/ready`:** Public DB readiness returning `503` on DB failure.
- **`/health/infrastructure`:** Operator-only; never imports or connects directly to Docker socket.
- **`/metrics`:** Low-cardinality route templates (`normalize_path_template` scrubs UUIDs and numeric IDs), configurable `metrics_enabled` and `metrics_auth_required`.

## 4. Executed Verification (All 8 Phase 17 Suites Passed)
| Suite | Result |
|---|---|
| `test_phase17_health.py` | **1 passed in 9.57s** |
| `test_phase17_job_api.py` | **1 passed in 9.75s** |
| `test_phase17_metrics.py` | **1 passed in 6.00s** |
| `test_phase17_openapi.py` | **1 passed in 5.28s** |
| `test_phase17_repo_api.py` | **1 passed in 5.18s** |
| `test_phase17_security.py` | **1 passed in 12.53s** |
| `test_phase17_sse.py` | **1 passed in 6.47s** |
| `test_phase17_task_api.py` | **1 passed in 9.32s** |

# Worker Operations Guide (Phase 4)

## 1. Required Services & Configuration

RepoTask Forge requires PostgreSQL 16+ and Redis 7+ (with authentication and AOF persistence in production).

Relevant settings in [config.py](../../backend/core/config.py) and [backend/.env.example](../../backend/.env.example):

- `REDIS_URL`, `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND`
- `CELERY_DEFAULT_QUEUE`, `CELERY_STAGE_QUEUE`, `CELERY_WORKER_CONCURRENCY`, `CELERY_PREFETCH_MULTIPLIER`
- `JOB_LEASE_DURATION_SEC`, `STAGE_DEFAULT_TIMEOUT_SEC`, `STAGE_MAX_RETRIES`, `STAGE_RETRY_BACKOFF_SEC`
- `OUTBOX_MAX_PUBLISH_ATTEMPTS`, `RECOVERY_RECONCILE_INTERVAL_SEC`
- `REDIS_CANCEL_KEY_PREFIX`, `REDIS_CANCEL_TTL_SEC`, `LEGACY_ORCHESTRATOR_USE_CELERY`

## 2. Starting Workers

From `backend/`:

```bash
celery -A worker.pipeline_tasks:celery_app worker --loglevel=info --concurrency=2
```

Via Docker Compose ([docker-compose.yml](../../docker-compose.yml)):

```bash
docker compose up -d postgres redis backend worker
```

On startup (`@worker_ready`), [pipeline_tasks.py](../../backend/worker/pipeline_tasks.py) initializes logging and database connectivity and triggers `recover_stale_jobs(...)` plus `reconcile_pending_outbox(...)`.

## 3. Operational API Endpoints

All routes live under `/api` via `forge_router` in [forge_routes.py](../../backend/api/forge_routes.py):

| Method & Path | Purpose |
| :--- | :--- |
| `POST /api/projects/{project_id}/jobs` | Create job + 18 stages + outbox record and enqueue `worker.run_generation_job` (`503` if broker unreachable). |
| `GET /api/jobs/{job_id}` | Fetch job state, failure classification, lease metadata, and stage summary. |
| `GET /api/jobs/{job_id}/stages` | List all 18 `PipelineStage` records ordered by `stage_order`. |
| `GET /api/jobs/{job_id}/stages/{stage_name}` | Inspect single stage inputs, outputs, attempts, error details, and timestamps. |
| `POST /api/jobs/{job_id}/cancel` | Request cooperative cancellation across PostgreSQL and Redis. |
| `POST /api/jobs/{job_id}/stages/{stage_name}/retry` | Retry a `failed`, `blocked`, `cancelled`, or `timed_out` stage and re-dispatch via outbox. |
| `GET /api/jobs/{job_id}/logs` | Retrieve persisted `JobLog` execution entries. |
| `GET /api/workers/health` | Inspect Redis reachability, Celery worker ping status, and outbox/recovery counts. |

## 4. Production Rules

- `LEGACY_ORCHESTRATOR_USE_CELERY` must be enabled if legacy pipelines run, because unsafe daemon-thread legacy fallback is blocked when `APP_ENV=production`.
- Redis port is kept internal to the Docker Compose network (no public host binding in production Compose).
- All Celery task arguments are JSON-only scalar IDs (`job_id`, `project_id`), never ORM objects or secrets.

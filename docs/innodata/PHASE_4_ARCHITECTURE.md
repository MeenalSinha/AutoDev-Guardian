# Phase 4 Architecture — Distributed Execution, Redis, Celery & Durable Pipeline Engine

## 1. Overview

Phase 4 replaces the legacy synchronous/in-memory daemon-thread execution path with a durable, distributed Celery + Redis worker architecture backed by PostgreSQL state, leases, transactional outbox dispatch, structured job logs, and cooperative cancellation.

```text
API (FastAPI /api/projects/{id}/jobs)
  |  (1) Atomic PostgreSQL transaction:
  |      - Insert GenerationJob (queued)
  |      - Insert 18 PipelineStage rows (pending)
  |      - Insert JobOutbox row (pending)
  v
PostgreSQL 16 (System of Record)
  |  (2) Publish outbox entry to Celery/Redis broker
  v
Redis 7 Broker & Cancellation Control Plane
  |  (3) Late-ack Celery delivery (worker.run_generation_job)
  v
Celery Worker Coordinator (backend/worker/coordinator.py)
  |  (4) Claim lease + worker_id + lease_expires_at
  |  (5) Execute ready DAG stages sequentially with stage fencing & checkpoints
  |  (6) Renew lease & check cancellation before/between stages
  v
ArtifactStore & PostgreSQL Status / JobLogs
```

## 2. Core Components

| Component | Source Module | Responsibility |
| :--- | :--- | :--- |
| Celery & Redis Control | [celery_app.py](../../backend/worker/celery_app.py) | JSON-only serialization, `acks_late=True`, `reject_on_worker_lost=True`, Redis health check, worker ping. |
| 18-Stage DAG Registry | [dag.py](../../backend/worker/dag.py) | Declarative `STAGE_DEFINITIONS` (Stages 1–18), acyclic dependency validation (`validate_dag`), ready-stage resolution (`get_ready_stages`). |
| Outbox Dispatcher | [outbox.py](../../backend/worker/outbox.py) | Publishes `JobOutbox` entries (`publish_outbox_entry`, `reconcile_pending_outbox`) and surfaces explicit `OutboxDispatchError` when Redis is down. |
| DAG Coordinator | [coordinator.py](../../backend/worker/coordinator.py) | Claims `GenerationJob` execution leases (`claim_job_execution`), renews leases (`renew_job_lease`), executes stages via `StageHandlerRegistry`, enforces fencing and checkpoints. |
| Recovery Service | [recovery.py](../../backend/worker/recovery.py) | Reclaims expired/orphaned leases (`recover_stale_jobs`) without duplicating completed stages. |
| Cancellation Service | [cancellation.py](../../backend/worker/cancellation.py) | Propagates cancellation flags across PostgreSQL + Redis and tracks active container IDs per job. |
| Celery Tasks | [pipeline_tasks.py](../../backend/worker/pipeline_tasks.py) | `worker.run_generation_job`, `worker.reconcile_outbox_and_recovery`, `worker.run_legacy_pipeline`, and `worker_ready` boot reconciliation. |
| API Endpoints | [forge_routes.py](../../backend/api/forge_routes.py) | Job dispatch (`POST /api/projects/{project_id}/jobs`), inspection, stage retry, cooperative cancellation, logs, and `/api/workers/health`. |

## 3. Architectural Guarantees

1. **PostgreSQL as Authoritative State**: Redis acts strictly as the Celery broker, result backend, and low-latency cancellation signal channel; durable state transitions, leases, outbox status, and logs reside in PostgreSQL (`generation_jobs`, `pipeline_stages`, `job_outbox`, `job_logs`).
2. **Failure Transparency**: Submitting a job when Redis is unavailable returns HTTP `503` (`INFRASTRUCTURE_ERROR`), rolls back active job startup assumptions cleanly, and tracks the failure in `JobOutbox` instead of fabricating background progress.
3. **Strict Phase Separation**: Legacy single-file snippet orchestration ([orchestrator.py](../../backend/core/orchestrator.py)) is decoupled from the 18-stage Forge pipeline and blocks unsafe daemon fallbacks in `production`.
4. **Unimplemented Stage Honesty**: Stages without registered handlers fail deterministically with `BLOCKED` status rather than returning synthetic `COMPLETED` results.

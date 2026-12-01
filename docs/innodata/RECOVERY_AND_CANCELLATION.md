# Recovery, Lease Fencing & Cooperative Cancellation (Phase 4)

## 1. Execution Leases & Fencing

Implemented in [core_repos.py](../../backend/core/repositories/core_repos.py) and [coordinator.py](../../backend/worker/coordinator.py):

- `claim_job_execution(db, job_id, worker_id, lease_duration_sec)`: atomically acquires execution ownership when a job is `queued` or when an existing lease has expired past `lease_expires_at`, writing a unique `lease_token`, `worker_id`, and `lease_expires_at`.
- `renew_job_lease(db, job_id, lease_token, lease_duration_sec)`: validates `lease_token` on every stage boundary; raises `StaleExecutionLeaseError` if another worker preempted an expired lease.
- `claim_stage_execution` / `complete_stage` / `fail_stage`: guard per-stage transitions so duplicate Celery redeliveries (`acks_late=True`) never execute an already-completed or currently-owned stage twice.

## 2. Outbox Dispatch & Re-reconciliation

Implemented in [outbox.py](../../backend/worker/outbox.py):

- Job creation inserts a `JobOutbox` row inside the exact same SQLAlchemy transaction as `GenerationJob` and its 18 `PipelineStage` rows (`create_with_outbox`).
- `publish_outbox_entry` checks broker health and dispatches the Celery task, marking the outbox row `published`.
- If Redis is unreachable, `OutboxDispatchError` is raised (`POST /api/.../jobs` returns HTTP `503`), recording the error and retry metadata in PostgreSQL rather than silently pretending the job started.
- `reconcile_pending_outbox` scans due `pending`/`failed` outbox records (on worker boot or periodic task) up to `OUTBOX_MAX_ATTEMPTS`, dead-lettering permanently undeliverable messages.

## 3. Stale Job Recovery (`recover_stale_jobs`)

Implemented in [recovery.py](../../backend/worker/recovery.py):

- Queries `running`/`cancelling` jobs whose `lease_expires_at` plus `STALE_LEASE_GRACE_SEC` has elapsed (`list_stale_running_jobs`).
- Resets any interrupted `running` stage back to `pending` (unless cancellation was requested, in which case remaining work transitions cleanly to `cancelled`), preserves already `completed` stages, clears the stale worker lease, and re-enqueues `worker.run_generation_job` via outbox.

## 4. Cooperative Cancellation & Container Tracking

Implemented in [cancellation.py](../../backend/worker/cancellation.py):

- `POST /api/jobs/{job_id}/cancel` calls `request_cancel` in PostgreSQL and `signal_redis_cancellation` in Redis.
- Coordinators check `ctx.is_cancelled()` before launching each stage and during bounded long-running operations.
- Active sandbox container IDs are registered in Redis (`register_active_container` / `unregister_active_container` / `list_active_containers`) with TTL expiration so downstream runners (Phase 6) can terminate running containers immediately upon cancellation.

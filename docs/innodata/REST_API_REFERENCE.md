# REST API Reference (Phase 17 Extensions)

## Repositories
- `POST /api/repositories/{owner}/{repo}/acquire` (`201`, Operator/Admin, rate-limited `rate_limit_repo_acquire`): Verifies allowlisted repository identity, acquires/verifies clean checkout & resolves tag/commit SHA (`422` for non-allowlisted repos or rejected fixture fields).
- `GET /api/repositories/{owner}/{repo}/snapshots` (`200`, Active User, paginated `limit`/`offset` bounded by `api_max_page_limit`).

## Jobs & Evidence
- `GET /api/jobs` (`200`, Active User, owner-scoped unless `admin`, filter `?status=`, paginated `limit`/`offset`).
- `GET /api/jobs/{job_id}/quality-reports` (`200`, Owner/Admin, paginated `QualityReport` scores & verdicts).
- `GET /api/jobs/{job_id}/diversity-report` (`200`, Owner/Admin, persisted `DIVERSITY_REPORT.json`).
- `POST /api/jobs/{job_id}/evidence/export` (`201`, Operator/Admin owner, rate-limited `rate_limit_evidence_export`): Runs `BundleExporter.export_job_bundle` (`reviewer`/`public`/`internal`), failing `422` on incomplete evidence or secret scanner block.
- `GET /api/jobs/{job_id}/evidence` (`200`, Owner/Admin, paginated `EvidenceBundle` versions).
- `GET /api/jobs/{job_id}/evidence/{bundle_id}/download` (`200`, Owner/Admin, `application/zip` + `X-Bundle-SHA256`).

## Harbor Tasks
- `POST /api/jobs/{job_id}/harbor-tasks/{task_id}/validate` (`202`, Operator/Admin owner, rate-limited `rate_limit_harbor_validate`): Enqueues `worker.validate_harbor_task` onto `celery_validation_queue`; fails `503` if Redis is unreachable.
- `GET /api/jobs/{job_id}/harbor-tasks/{task_id}/mutation-report` (`200`, Owner/Admin).
- `GET /api/jobs/{job_id}/harbor-tasks/{task_id}/package/download` (`200`, Owner/Admin, `application/gzip` + `X-Package-SHA256`).

## Observability & Streaming
- `GET /api/jobs/{job_id}/events` (`text/event-stream`, Owner/Admin, `Last-Event-ID`, rate-limited `rate_limit_sse_connect`).
- `GET /health`, `GET /health/live`, `GET /health/ready`, `GET /health/infrastructure`, `GET /metrics`.

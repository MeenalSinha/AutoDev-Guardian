"""
Transactional Outbox publisher and reconciler (Phase 4, Task 4.4).

Guarantees:
- Job creation persists GenerationJob + 18 PipelineStage rows + JobOutbox in one DB commit.
- Publishing verifies live Redis/broker reachability before marking an outbox row published.
- Broker/Redis unavailability fails cleanly without falsely marking a job dispatched.
- Publication uses idempotent `task_id=outbox.idempotency_key` so reconciliation never
  produces duplicate broker messages.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from celery import Celery
from sqlalchemy.orm import Session

from core.config import Settings, get_settings
from core.models import JobOutbox
from core.redaction import redact_string
from core.repositories import JobLogRepository, JobRepository, OutboxRepository
from worker.celery_app import build_celery_app, celery_app as default_celery_app, check_redis_health

logger = logging.getLogger(__name__)


class OutboxDispatchError(RuntimeError):
    """Raised when Redis/Celery broker cannot accept an outbox task publication."""


def publish_outbox_entry(
    db: Session,
    outbox_id: str,
    *,
    settings: Optional[Settings] = None,
    celery_app_instance: Optional[Celery] = None,
) -> JobOutbox:
    """
    Publish a pending outbox row to Celery/Redis cleanly.

    Never fabricates a published status if Redis is unreachable or rejects send_task.
    """
    cfg = settings or get_settings()
    app_ref = celery_app_instance or (
        build_celery_app(cfg) if settings is not None else default_celery_app
    )

    row = db.get(JobOutbox, outbox_id)
    if row is None:
        raise LookupError(f"JobOutbox '{outbox_id}' not found.")
    if row.status == "published":
        return row

    # Pre-verify Redis availability cleanly so unreachable broker fails fast instead
    # of silently hanging on Celery retry backoff.
    health = check_redis_health(cfg)
    if not health.get("ok"):
        err = f"Redis broker unavailable ({health.get('error', 'unreachable')})"
        OutboxRepository.record_failure(
            db,
            row.id,
            error=err,
            max_attempts=cfg.outbox_max_publish_attempts,
        )
        JobLogRepository.append(
            db,
            job_id=row.job_id,
            level="ERROR",
            source="outbox",
            message=f"INFRASTRUCTURE_ERROR dispatching job: {err}",
            details_json={"outbox_id": str(row.id), "attempts": row.attempts},
        )
        db.commit()
        raise OutboxDispatchError(err)

    try:
        async_res = app_ref.send_task(
            row.task_name,
            kwargs=dict(row.payload_json or {}),
            queue=row.queue_name,
            task_id=row.idempotency_key,
            retry=False,
        )
    except Exception as exc:
        err = f"Celery broker dispatch error ({type(exc).__name__}): {redact_string(str(exc))}"
        OutboxRepository.record_failure(
            db,
            row.id,
            error=err,
            max_attempts=cfg.outbox_max_publish_attempts,
        )
        JobLogRepository.append(
            db,
            job_id=row.job_id,
            level="ERROR",
            source="outbox",
            message=err,
            details_json={"outbox_id": str(row.id), "attempts": row.attempts},
        )
        db.commit()
        raise OutboxDispatchError(err) from exc

    task_id = str(getattr(async_res, "id", row.idempotency_key) or row.idempotency_key)
    updated = OutboxRepository.mark_published(db, row.id, celery_task_id=task_id)
    job = JobRepository.get(db, row.job_id)
    if job is not None:
        job.celery_task_id = task_id
    JobLogRepository.append(
        db,
        job_id=row.job_id,
        level="INFO",
        source="outbox",
        message="Job dispatched to Celery worker queue.",
        details_json={"task_id": task_id, "queue": row.queue_name},
    )
    db.flush()
    assert updated is not None
    return updated


def reconcile_pending_outbox(
    db: Session,
    *,
    settings: Optional[Settings] = None,
    celery_app_instance: Optional[Celery] = None,
    limit: int = 25,
) -> dict[str, Any]:
    """Claim due pending outbox entries concurrency-safely and publish them."""
    cfg = settings or get_settings()
    due_rows = OutboxRepository.claim_due_pending(db, limit=limit, claim_lease_sec=60)
    due_ids = [str(row.id) for row in due_rows]
    db.commit()

    published = 0
    failed = 0
    errors: list[str] = []
    for outbox_id in due_ids:
        try:
            publish_outbox_entry(
                db,
                outbox_id,
                settings=cfg,
                celery_app_instance=celery_app_instance,
            )
            db.commit()
            published += 1
        except Exception as exc:
            failed += 1
            errors.append(redact_string(str(exc)))
    return {
        "checked": len(due_ids),
        "published": published,
        "failed": failed,
        "errors": errors,
    }

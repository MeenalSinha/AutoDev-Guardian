"""
Worker startup & periodic stale-execution recovery (Phase 4, Task 4.8).

Safely recovers GenerationJobs left in `running` after worker crashes/restarts:
- Concurrency-safe across simultaneous workers via row-level `FOR UPDATE`.
- Preserves already-completed stages and artifacts.
- Converts crashed `running` stages to `failed` with `INTERRUPTED` classification.
- Respects durable PostgreSQL `cancel_requested` even if Redis restarted.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from celery import Celery
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.config import Settings, get_settings
from core.models import GenerationJob, PipelineStage
from core.redaction import redact_string
from core.repositories import (
    JobLogRepository,
    JobRepository,
    OutboxRepository,
)
from worker.cancellation import is_job_cancelled
from worker.outbox import publish_outbox_entry

logger = logging.getLogger(__name__)


def recover_stale_jobs(
    db: Session,
    *,
    settings: Optional[Settings] = None,
    celery_app_instance: Optional[Celery] = None,
    enqueue_recovery: bool = True,
) -> dict[str, Any]:
    """
    Detect expired `running` job leases and safely recover or cancel them.

    Never discards completed stages. Safe when invoked simultaneously by
    multiple workers at startup.
    """
    cfg = settings or get_settings()
    stale_candidates = JobRepository.list_stale_running_jobs(db)
    recovered_ids: list[str] = []
    cancelled_ids: list[str] = []
    outbox_ids_to_publish: list[str] = []

    for candidate in stale_candidates:
        job = db.scalar(
            select(GenerationJob)
            .where(GenerationJob.id == candidate.id)
            .with_for_update()
        )
        if job is None or job.status != "running":
            continue
        if is_job_cancelled(db, job.id, settings=cfg):
            JobRepository.mark_job_cancelled(
                db,
                job.id,
                reason=job.cancel_reason or "Cancelled before worker recovery",
            )
            JobLogRepository.append(
                db,
                job_id=job.id,
                level="WARNING",
                source="recovery",
                message="Stale running job marked cancelled per durable cancellation request.",
            )
            cancelled_ids.append(str(job.id))
            continue

        stages = db.scalars(
            select(PipelineStage)
            .where(PipelineStage.job_id == job.id)
            .with_for_update()
        ).all()
        interrupted_stages: list[str] = []
        for stage in stages:
            if stage.status == "running":
                stage.status = "failed"
                stage.failure_classification = "INTERRUPTED"
                stage.error_message = "Worker lease expired before stage completion"
                stage.lease_expires_at = None
                stage.metrics_json = {**(stage.metrics_json or {}), "retryable": True}
                interrupted_stages.append(stage.stage_name)

        job.status = "interrupted"
        job.recovery_count += 1
        job.lease_token = None
        job.lease_expires_at = None
        job.worker_id = None
        JobLogRepository.append(
            db,
            job_id=job.id,
            level="WARNING",
            source="recovery",
            message="Recovered stale running job; preserving completed stages.",
            details_json={
                "recovery_count": job.recovery_count,
                "interrupted_stages": interrupted_stages,
            },
        )
        recovered_ids.append(str(job.id))

        if enqueue_recovery:
            outbox = OutboxRepository.enqueue_message(
                db,
                job_id=job.id,
                task_name="worker.run_generation_job",
                queue_name=cfg.celery_default_queue,
                idempotency_key=f"job:{job.id}:recover:{job.recovery_count}",
                payload_json={"job_id": str(job.id), "project_id": str(job.project_id)},
            )
            outbox_ids_to_publish.append(str(outbox.id))

    db.commit()

    published_recoveries = 0
    publish_errors: list[str] = []
    if enqueue_recovery and outbox_ids_to_publish:
        for ob_id in outbox_ids_to_publish:
            try:
                publish_outbox_entry(
                    db,
                    ob_id,
                    settings=cfg,
                    celery_app_instance=celery_app_instance,
                )
                db.commit()
                published_recoveries += 1
            except Exception as exc:
                publish_errors.append(redact_string(str(exc)))

    return {
        "stale_checked": len(stale_candidates),
        "recovered_jobs": recovered_ids,
        "cancelled_jobs": cancelled_ids,
        "published_recoveries": published_recoveries,
        "publish_errors": publish_errors,
    }

"""
Celery task definitions and worker lifecycle signals (Phase 4).

Tasks carry ONLY serializable identifiers (`job_id`, `stage_name`) — never ORM
sessions, arbitrary Python objects, or application secrets.
"""
from __future__ import annotations

import logging
import socket
from typing import Any, Optional

from celery.signals import worker_ready

from core.config import get_settings
from core.database import configure_database, get_db
from core.logging_config import setup_logging
from core.redaction import redact_string
from worker.celery_app import celery_app
from worker.coordinator import execute_generation_job
from worker.outbox import reconcile_pending_outbox
from worker.recovery import recover_stale_jobs

logger = logging.getLogger(__name__)


@worker_ready.connect
def on_worker_ready(**_kwargs: Any) -> None:
    """Reconcile pending outbox messages and stale job leases on worker boot."""
    cfg = get_settings()
    setup_logging(cfg)
    configure_database(cfg)
    try:
        with get_db() as db:
            rec = recover_stale_jobs(db, settings=cfg, celery_app_instance=celery_app)
            ob = reconcile_pending_outbox(db, settings=cfg, celery_app_instance=celery_app)
        logger.info("Worker boot reconciliation complete: recovery=%s outbox=%s", rec, ob)
    except Exception as exc:
        logger.warning(
            "Worker boot reconciliation skipped/failed (%s): %s",
            type(exc).__name__,
            redact_string(str(exc)),
        )


@celery_app.task(
    name="worker.run_generation_job",
    bind=True,
    acks_late=True,
    reject_on_worker_lost=True,
)
def run_generation_job(self, *, job_id: str, project_id: Optional[str] = None) -> dict[str, Any]:
    """Execute a durable 18-stage RepoTask Forge GenerationJob."""
    cfg = get_settings()
    worker_id = f"{socket.gethostname()}:{self.request.id or 'task'}"
    return execute_generation_job(
        job_id,
        worker_id=worker_id,
        settings=cfg,
    )


@celery_app.task(
    name="worker.reconcile_outbox_and_recovery",
    acks_late=True,
)
def reconcile_outbox_and_recovery() -> dict[str, Any]:
    """Periodic maintenance task reconciling stale leases and due outbox rows."""
    cfg = get_settings()
    with get_db() as db:
        rec = recover_stale_jobs(db, settings=cfg, celery_app_instance=celery_app)
        ob = reconcile_pending_outbox(db, settings=cfg, celery_app_instance=celery_app)
    return {"recovery": rec, "outbox": ob}


@celery_app.task(
    name="worker.reconcile_orphan_containers",
    acks_late=True,
)
def reconcile_orphan_containers() -> dict[str, Any]:
    """Periodic maintenance task removing strictly proven-orphaned runner containers."""
    from services.execution_runner import ExecutionRunner

    cfg = get_settings()
    runner = ExecutionRunner(settings=cfg)
    with get_db() as db:
        removed = runner.reconcile_orphan_containers(db=db)
    return {"orphans_removed": removed}


@celery_app.task(
    name="worker.reconcile_harbor_orphan_containers",
    acks_late=True,
)
def reconcile_harbor_orphan_containers() -> dict[str, Any]:
    """Periodic maintenance task on the Harbor validation queue removing orphaned Harbor trial containers."""
    from services.harbor_container_cleanup import HarborContainerCleanup

    cfg = get_settings()
    cleanup = HarborContainerCleanup(settings=cfg)
    with get_db() as db:
        reports = cleanup.reconcile_orphaned_containers(db)
        db.commit()
    return {"reconciled": len(reports), "reports": reports}


@celery_app.task(
    name="worker.run_legacy_pipeline",
    acks_late=True,
)
def run_legacy_pipeline(
    *,
    pipeline_id: str,
    feature_request: str,
    requirements_txt: Optional[str] = None,
) -> dict[str, Any]:
    """Execute legacy 7-stage AutoDev-Guardian snippet flow inside Celery worker."""
    from core.orchestrator import execute_legacy_pipeline_sync

    execute_legacy_pipeline_sync(pipeline_id, feature_request, requirements_txt)
    return {"pipeline_id": pipeline_id, "legacy_completed": True}

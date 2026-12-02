"""
Checkpointed 18-stage DAG coordinator (Phase 4, Tasks 4.5, 4.6, 4.7).

Properties:
- Enforces DAG dependencies strictly using `worker/dag.py`.
- Uses PostgreSQL leases + fencing tokens (`lease_token`) so stale workers
  cannot overwrite newer attempts.
- Idempotent on task redelivery: completed stages are never re-executed.
- Supports cooperative cancellation via Redis + durable PostgreSQL intent.
- Distinguishes explicit outcomes: SUCCESS, FAILED, CANCELLED, INTERRUPTED,
  TIMED_OUT, RETRYING, BLOCKED, INFRASTRUCTURE_ERROR.
"""
from __future__ import annotations

import logging
import socket
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Generator, Optional

from sqlalchemy.orm import Session

from core.artifacts import ArtifactStore
from core.config import Settings, get_settings
from core.database import DatabaseManager, get_db
from core.models import PipelineStage
from core.redaction import redact_string
from core.repositories import (
    DependencyNotSatisfiedError,
    InvalidStateTransitionError,
    JobLogRepository,
    JobRepository,
    StageAlreadyClaimedError,
    StaleExecutionLeaseError,
)
from services.event_bus import JobEventBus
from services.metrics import METRICS
from worker.cancellation import is_job_cancelled
from worker.dag import STAGE_BY_ID, STAGE_DEFINITIONS, StageDefinition, get_ready_stages

logger = logging.getLogger(__name__)


@dataclass
class StageExecutionOutcome:
    """Structured result returned by any stage handler."""

    classification: str = "SUCCESS"
    retryable: bool = False
    error_message: Optional[str] = None
    output_artifact_id: Optional[str] = None
    output_bytes: Optional[bytes] = None
    output_logical_name: Optional[str] = None
    output_media_type: str = "application/json; charset=utf-8"
    metrics: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.classification == "SUCCESS"


@dataclass
class StageExecutionContext:
    """Execution context passed into each registered stage handler."""

    job_id: str
    project_id: str
    owner_id: str
    stage_def: StageDefinition
    attempt_number: int
    lease_token: str
    worker_id: str
    settings: Settings
    config_snapshot: dict[str, Any]
    session_factory: Callable[[], Any]
    cancel_checker: Callable[[], bool]
    job_lease_token: str = ""

    def is_cancelled(self) -> bool:
        return self.cancel_checker()

    def heartbeat(self) -> None:
        """Renew both job and running stage leases; raises StaleExecutionLeaseError if preempted."""
        if not self.job_lease_token:
            return
        with self.session_factory() as db:
            JobRepository.renew_stage_and_job_lease(
                db,
                self.job_id,
                self.stage_def.stage_id,
                job_lease_token=self.job_lease_token,
                stage_lease_token=self.lease_token,
                lease_duration_sec=self.settings.job_lease_duration_sec,
            )

    def log(self, message: str, *, level: str = "INFO", details: Optional[dict[str, Any]] = None) -> None:
        with self.session_factory() as db:
            JobLogRepository.append(
                db,
                job_id=self.job_id,
                stage_name=self.stage_def.stage_id,
                level=level,
                source=f"stage.{self.stage_def.stage_id}",
                message=message,
                details_json=details or {},
            )


StageHandler = Callable[[StageExecutionContext], StageExecutionOutcome]


class StageHandlerRegistry:
    """Thread-safe registry mapping stage_id -> StageHandler callable."""

    def __init__(self) -> None:
        self._handlers: dict[str, StageHandler] = {}

    def register(self, stage_id: str, handler: StageHandler) -> None:
        if stage_id not in STAGE_BY_ID:
            raise ValueError(f"Unknown stage_id '{stage_id}'.")
        self._handlers[stage_id] = handler

    def get(self, stage_id: str) -> Optional[StageHandler]:
        return self._handlers.get(stage_id)

    def copy(self) -> "StageHandlerRegistry":
        clone = StageHandlerRegistry()
        clone._handlers = dict(self._handlers)
        return clone


DEFAULT_STAGE_REGISTRY = StageHandlerRegistry()


def _unimplemented_stage_handler(ctx: StageExecutionContext) -> StageExecutionOutcome:
    return StageExecutionOutcome(
        classification="BLOCKED",
        retryable=False,
        error_message=(
            f"Stage '{ctx.stage_def.stage_id}' ({ctx.stage_def.display_name}) "
            "is scheduled for Phases 7-18 and has no active implementation yet."
        ),
    )


def _session_provider(
    db_manager: Optional[DatabaseManager] = None,
) -> Callable[[], Any]:
    if db_manager is not None:
        return db_manager.session

    @contextmanager
    def _default_session() -> Generator[Session, None, None]:
        with get_db() as db:
            yield db

    return _default_session


def _next_claimable_stage(
    stages: list[PipelineStage],
) -> tuple[Optional[StageDefinition], bool, Optional[str]]:
    """
    Determine the next executable stage respecting DAG dependencies and retries.

    Returns (stage_def_to_run, all_done, terminal_failure_reason).
    """
    by_name = {s.stage_name: s for s in stages}
    if all(by_name.get(sd.stage_id) and by_name[sd.stage_id].status in ("completed", "skipped") for sd in STAGE_DEFINITIONS):
        return None, True, None

    # Check if any failed stage exhausted retries or was marked non-retryable
    for sd in STAGE_DEFINITIONS:
        st = by_name.get(sd.stage_id)
        if st is None:
            continue
        if st.status == "failed":
            retryable = bool((st.metrics_json or {}).get("retryable", False))
            if st.failure_classification == "CANCELLED":
                return None, False, st.error_message or f"Stage '{sd.stage_id}' cancelled"
            if not retryable or st.attempt_count > st.max_retries:
                return (
                    None,
                    False,
                    st.error_message
                    or f"Stage '{sd.stage_id}' failed ({st.failure_classification or 'FAILED'})",
                )
            deps_ok = all(
                by_name.get(dep) and by_name[dep].status in ("completed", "skipped")
                for dep in sd.dependencies
            )
            if deps_ok:
                return sd, False, None

    status_map = {s.stage_name: s.status for s in stages}
    ready = get_ready_stages(status_map)
    if ready:
        return ready[0], False, None

    # Any stage currently running without an expired lease
    running = [s for s in stages if s.status == "running"]
    if running:
        return None, False, None

    return None, False, "No runnable stages remain in DAG"


def execute_generation_job(
    job_id: str,
    *,
    worker_id: Optional[str] = None,
    settings: Optional[Settings] = None,
    registry: Optional[StageHandlerRegistry] = None,
    db_manager: Optional[DatabaseManager] = None,
) -> dict[str, Any]:
    """
    Execute ready stages of a GenerationJob up to completion, failure, or cancellation.
    """
    cfg = settings or get_settings()
    active_registry = registry or DEFAULT_STAGE_REGISTRY
    session_factory = _session_provider(db_manager)
    effective_worker = worker_id or f"{socket.gethostname()}:{uuid.uuid4().hex[:8]}"
    job_lease_token = uuid.uuid4().hex

    # 1. Claim parent job lease
    with session_factory() as db:
        if is_job_cancelled(db, job_id, settings=cfg):
            JobRepository.mark_job_cancelled(db, job_id, reason="Cancelled before execution")
            return {"job_id": job_id, "status": "cancelled", "classification": "CANCELLED"}
        try:
            job = JobRepository.claim_job_execution(
                db,
                job_id,
                worker_id=effective_worker,
                lease_token=job_lease_token,
                lease_duration_sec=cfg.job_lease_duration_sec,
            )
        except InvalidStateTransitionError as exc:
            existing = JobRepository.get(db, job_id)
            if existing and existing.cancel_requested and existing.status != "cancelled":
                JobRepository.mark_job_cancelled(db, job_id, reason=existing.cancel_reason)
                return {"job_id": job_id, "status": "cancelled", "classification": "CANCELLED"}
            return {
                "job_id": job_id,
                "status": existing.status if existing else "unknown",
                "classification": "SKIPPED",
                "detail": str(exc),
            }
        except StageAlreadyClaimedError as exc:
            return {
                "job_id": job_id,
                "status": "running",
                "classification": "ALREADY_CLAIMED",
                "detail": str(exc),
            }

        project_id = str(job.project_id)
        owner_id = str(job.owner_id)
        config_snapshot = dict(job.config_snapshot_json or {})
        JobLogRepository.append(
            db,
            job_id=job_id,
            level="INFO",
            source="coordinator",
            message=f"Worker '{effective_worker}' claimed GenerationJob.",
            details_json={"lease_token": job_lease_token[:8]},
        )

    def _check_cancelled() -> bool:
        with session_factory() as cdb:
            return is_job_cancelled(cdb, job_id, settings=cfg)

    completed_this_run: list[str] = []

    while True:
        with session_factory() as db:
            if is_job_cancelled(db, job_id, settings=cfg):
                JobRepository.mark_job_cancelled(db, job_id, reason="Cooperative cancellation requested")
                JobLogRepository.append(
                    db,
                    job_id=job_id,
                    level="WARNING",
                    source="coordinator",
                    message="Job stopped at checkpoint due to cancellation request.",
                )
                return {
                    "job_id": job_id,
                    "status": "cancelled",
                    "classification": "CANCELLED",
                    "completed_stages": completed_this_run,
                }

            try:
                JobRepository.renew_job_lease(
                    db,
                    job_id,
                    lease_token=job_lease_token,
                    lease_duration_sec=cfg.job_lease_duration_sec,
                )
            except StaleExecutionLeaseError:
                return {
                    "job_id": job_id,
                    "status": "interrupted",
                    "classification": "STALE_LEASE",
                    "completed_stages": completed_this_run,
                }

            stages = JobRepository.list_stages(db, job_id)
            next_stage_def, all_done, terminal_error = _next_claimable_stage(stages)

            if all_done:
                JobRepository.transition_status(db, job_id, "completed")
                JobLogRepository.append(
                    db,
                    job_id=job_id,
                    level="INFO",
                    source="coordinator",
                    message="All 18 pipeline stages completed.",
                )
                JobEventBus.emit(
                    db,
                    job_id=job_id,
                    event_type="job_completed",
                    payload={"status": "completed", "completed_stages": completed_this_run},
                    settings=cfg,
                )
                METRICS.record_job_status("completed")
                METRICS.record_sse_event("job_completed")
                return {
                    "job_id": job_id,
                    "status": "completed",
                    "classification": "SUCCESS",
                    "completed_stages": completed_this_run,
                }

            if terminal_error is not None or next_stage_def is None:
                err_text = terminal_error or "Pipeline halted"
                JobRepository.transition_status(db, job_id, "failed", error_message=err_text)
                JobLogRepository.append(
                    db,
                    job_id=job_id,
                    level="ERROR",
                    source="coordinator",
                    message=f"Job failed: {err_text}",
                )
                JobEventBus.emit(
                    db,
                    job_id=job_id,
                    event_type="job_failed",
                    payload={"status": "failed", "error": err_text},
                    settings=cfg,
                )
                METRICS.record_job_status("failed")
                METRICS.record_sse_event("job_failed")
                return {
                    "job_id": job_id,
                    "status": "failed",
                    "classification": "FAILED",
                    "error": err_text,
                    "completed_stages": completed_this_run,
                }

            stage_lease = uuid.uuid4().hex
            try:
                claimed = JobRepository.claim_stage_execution(
                    db,
                    job_id,
                    next_stage_def.stage_id,
                    worker_id=effective_worker,
                    lease_token=stage_lease,
                    lease_duration_sec=next_stage_def.timeout_sec,
                    dependencies=next_stage_def.dependencies,
                )
            except (
                InvalidStateTransitionError,
                DependencyNotSatisfiedError,
                StageAlreadyClaimedError,
            ) as exc:
                return {
                    "job_id": job_id,
                    "status": "running",
                    "classification": "CONCURRENT_CLAIM",
                    "detail": str(exc),
                    "completed_stages": completed_this_run,
                }

            attempt_no = claimed.attempt_count
            JobLogRepository.append(
                db,
                job_id=job_id,
                stage_name=next_stage_def.stage_id,
                level="INFO",
                source="coordinator",
                message=f"Starting stage '{next_stage_def.display_name}' (attempt {attempt_no}).",
            )
            JobEventBus.emit(
                db,
                job_id=job_id,
                event_type="stage_started",
                stage_id=next_stage_def.stage_id,
                payload={"attempt": attempt_no, "display_name": next_stage_def.display_name},
                settings=cfg,
            )
            METRICS.record_sse_event("stage_started")

        # 2. Execute stage handler outside long DB locks
        handler = active_registry.get(next_stage_def.stage_id) or _unimplemented_stage_handler
        ctx = StageExecutionContext(
            job_id=job_id,
            project_id=project_id,
            owner_id=owner_id,
            stage_def=next_stage_def,
            attempt_number=attempt_no,
            lease_token=stage_lease,
            worker_id=effective_worker,
            settings=cfg,
            config_snapshot=config_snapshot,
            session_factory=session_factory,
            cancel_checker=_check_cancelled,
            job_lease_token=job_lease_token,
        )

        try:
            outcome = handler(ctx)
        except Exception as exc:
            logger.exception("Unhandled error in stage '%s': %s", next_stage_def.stage_id, exc)
            outcome = StageExecutionOutcome(
                classification="FAILED",
                retryable=True,
                error_message=f"{type(exc).__name__}: {redact_string(str(exc))}",
            )

        # 3. Persist outcome atomically with fencing check
        if outcome.classification == "CANCELLED" or _check_cancelled():
            with session_factory() as db:
                try:
                    JobRepository.fail_stage(
                        db,
                        job_id,
                        next_stage_def.stage_id,
                        lease_token=stage_lease,
                        error_message=outcome.error_message or "Stage cancelled cooperatively",
                        failure_classification="CANCELLED",
                        final_status="cancelled",
                    )
                except StaleExecutionLeaseError:
                    pass
                JobRepository.mark_job_cancelled(db, job_id, reason="Cancelled during stage execution")
            return {
                "job_id": job_id,
                "status": "cancelled",
                "classification": "CANCELLED",
                "completed_stages": completed_this_run,
            }

        if outcome.ok:
            with session_factory() as db:
                artifact_id = outcome.output_artifact_id
                if outcome.output_bytes is not None and artifact_id is None:
                    store = ArtifactStore.from_settings(cfg)
                    art = store.store_bytes(
                        db,
                        data=outcome.output_bytes,
                        logical_name=outcome.output_logical_name
                        or f"{next_stage_def.stage_id}_output.json",
                        artifact_type=next_stage_def.output_artifact_type,
                        owner_id=owner_id,
                        media_type=outcome.output_media_type,
                        project_id=project_id,
                        job_id=job_id,
                    )
                    store.verify_artifact(db, art.id, allow_system_access=True)
                    artifact_id = str(art.id)
                elif artifact_id is not None:
                    store = ArtifactStore.from_settings(cfg)
                    store.verify_artifact(db, artifact_id, allow_system_access=True)

                try:
                    JobRepository.complete_stage(
                        db,
                        job_id,
                        next_stage_def.stage_id,
                        lease_token=stage_lease,
                        metrics_json=outcome.metrics,
                        output_artifact_id=artifact_id,
                    )
                except StaleExecutionLeaseError:
                    return {
                        "job_id": job_id,
                        "status": "interrupted",
                        "classification": "STALE_LEASE",
                        "completed_stages": completed_this_run,
                    }

                JobLogRepository.append(
                    db,
                    job_id=job_id,
                    stage_name=next_stage_def.stage_id,
                    level="INFO",
                    source="coordinator",
                    message=f"Completed stage '{next_stage_def.display_name}'.",
                    details_json={"artifact_id": artifact_id, **outcome.metrics},
                )
                JobEventBus.emit(
                    db,
                    job_id=job_id,
                    event_type="stage_completed",
                    stage_id=next_stage_def.stage_id,
                    payload={"artifact_id": artifact_id, "metrics": outcome.metrics},
                    settings=cfg,
                )
                METRICS.record_stage(next_stage_def.stage_id, "completed")
                METRICS.record_sse_event("stage_completed")
                completed_this_run.append(next_stage_def.stage_id)
        else:
            will_retry = bool(
                outcome.retryable and attempt_no <= next_stage_def.max_retries
            )
            with session_factory() as db:
                try:
                    JobRepository.fail_stage(
                        db,
                        job_id,
                        next_stage_def.stage_id,
                        lease_token=stage_lease,
                        error_message=outcome.error_message or outcome.classification,
                        failure_classification=(
                            "RETRYING" if will_retry else outcome.classification
                        ),
                        metrics_json={
                            **outcome.metrics,
                            "retryable": outcome.retryable,
                        },
                        final_status="failed",
                    )
                except StaleExecutionLeaseError:
                    return {
                        "job_id": job_id,
                        "status": "interrupted",
                        "classification": "STALE_LEASE",
                        "completed_stages": completed_this_run,
                    }

                JobLogRepository.append(
                    db,
                    job_id=job_id,
                    stage_name=next_stage_def.stage_id,
                    level="WARNING" if will_retry else "ERROR",
                    source="coordinator",
                    message=(
                        f"Stage '{next_stage_def.display_name}' failed "
                        f"({outcome.classification}); "
                        + ("retrying." if will_retry else "halting job.")
                    ),
                    details_json={
                        "attempt": attempt_no,
                        "retryable": outcome.retryable,
                        "error": outcome.error_message,
                    },
                )

                if not will_retry:
                    JobRepository.transition_status(
                        db,
                        job_id,
                        "failed",
                        error_message=outcome.error_message or outcome.classification,
                    )
                    JobEventBus.emit(
                        db,
                        job_id=job_id,
                        event_type="stage_failed",
                        stage_id=next_stage_def.stage_id,
                        payload={
                            "classification": outcome.classification,
                            "error": outcome.error_message,
                        },
                        settings=cfg,
                    )
                    METRICS.record_stage(next_stage_def.stage_id, "failed")
                    METRICS.record_job_status("failed")
                    METRICS.record_sse_event("stage_failed")
                    return {
                        "job_id": job_id,
                        "status": "failed",
                        "classification": outcome.classification,
                        "error": outcome.error_message,
                        "completed_stages": completed_this_run,
                    }

            if will_retry:
                time.sleep(min(cfg.stage_retry_backoff_sec, 5.0))


from worker.stage_handlers import register_phase5_6_handlers  # noqa: E402
from worker.stage_handlers_phase7_10 import register_phase7_10_handlers  # noqa: E402
from worker.stage_handlers_phase11_13 import register_phase11_13_handlers  # noqa: E402
from worker.stage_handlers_phase14 import register_phase14_handlers  # noqa: E402
from worker.stage_handlers_phase15 import register_phase15_handlers  # noqa: E402
from worker.stage_handlers_phase16 import register_phase16_handlers  # noqa: E402

register_phase5_6_handlers(DEFAULT_STAGE_REGISTRY)
register_phase7_10_handlers(DEFAULT_STAGE_REGISTRY)
register_phase11_13_handlers(DEFAULT_STAGE_REGISTRY)
register_phase14_handlers(DEFAULT_STAGE_REGISTRY)
register_phase15_handlers(DEFAULT_STAGE_REGISTRY)
register_phase16_handlers(DEFAULT_STAGE_REGISTRY)

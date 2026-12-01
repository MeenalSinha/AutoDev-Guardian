"""
Cooperative cancellation coordination across API, Redis, workers, and containers.

PostgreSQL holds the canonical durable `cancel_requested` flag on GenerationJob.
Redis stores low-latency cancellation flags and active container registrations
so cancellation survives API/worker/Redis restarts cleanly.
"""
from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.config import Settings, get_settings
from core.models import GenerationJob
from core.repositories import JobRepository
from worker.celery_app import build_redis_client

logger = logging.getLogger(__name__)


def _cancel_key(job_id: str, settings: Settings) -> str:
    return f"{settings.redis_cancel_key_prefix}{job_id}"


def _container_set_key(job_id: str, settings: Settings) -> str:
    return f"{settings.redis_cancel_key_prefix}containers:{job_id}"


def signal_redis_cancellation(
    job_id: str,
    *,
    reason: str = "User requested cancellation",
    settings: Optional[Settings] = None,
) -> bool:
    """Publish cooperative cancellation signal to Redis with configured TTL."""
    cfg = settings or get_settings()
    client = None
    try:
        client = build_redis_client(cfg)
        client.set(
            _cancel_key(job_id, cfg),
            reason[:512],
            ex=cfg.redis_cancel_ttl_sec,
        )
        return True
    except Exception as exc:
        logger.warning(
            "Unable to write Redis cancellation signal for job %s (%s); DB state remains durable.",
            job_id,
            type(exc).__name__,
        )
        return False
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


def is_redis_cancelled(
    job_id: str,
    *,
    settings: Optional[Settings] = None,
) -> bool:
    """Fast check for job cancellation flag in Redis."""
    cfg = settings or get_settings()
    client = None
    try:
        client = build_redis_client(cfg)
        return bool(client.exists(_cancel_key(job_id, cfg)))
    except Exception:
        return False
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


def clear_redis_cancellation(
    job_id: str,
    *,
    settings: Optional[Settings] = None,
) -> None:
    cfg = settings or get_settings()
    client = None
    try:
        client = build_redis_client(cfg)
        client.delete(_cancel_key(job_id, cfg))
    except Exception:
        pass
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


def register_active_container(
    job_id: str,
    container_id: str,
    *,
    settings: Optional[Settings] = None,
) -> None:
    """Track running Docker container ID for a job in Redis so cancel can stop it."""
    if not job_id or not container_id:
        return
    cfg = settings or get_settings()
    client = None
    try:
        client = build_redis_client(cfg)
        key = _container_set_key(job_id, cfg)
        client.sadd(key, container_id)
        client.expire(key, cfg.redis_cancel_ttl_sec)
    except Exception as exc:
        logger.debug("Redis container register skipped (%s)", type(exc).__name__)
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


def unregister_active_container(
    job_id: str,
    container_id: str,
    *,
    settings: Optional[Settings] = None,
) -> None:
    if not job_id or not container_id:
        return
    cfg = settings or get_settings()
    client = None
    try:
        client = build_redis_client(cfg)
        client.srem(_container_set_key(job_id, cfg), container_id)
    except Exception:
        pass
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


def list_active_containers(
    job_id: str,
    *,
    settings: Optional[Settings] = None,
) -> list[str]:
    if not job_id:
        return []
    cfg = settings or get_settings()
    client = None
    try:
        client = build_redis_client(cfg)
        members = client.smembers(_container_set_key(job_id, cfg))
        return sorted(str(m) for m in members)
    except Exception:
        return []
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


def is_job_cancelled(
    db: Session,
    job_id: str,
    *,
    settings: Optional[Settings] = None,
) -> bool:
    """
    Check whether job cancellation has been requested across Redis or PostgreSQL.

    Queries DB columns directly (bypassing stale SQLAlchemy identity-map state)
    so cross-session cancellations are observed immediately even during long stages.
    """
    cfg = settings or get_settings()
    row = db.execute(
        select(GenerationJob.cancel_requested, GenerationJob.status).where(
            GenerationJob.id == job_id
        )
    ).first()
    if row is not None and (bool(row[0]) or row[1] == "cancelled"):
        return True
    if is_redis_cancelled(job_id, settings=cfg):
        job = JobRepository.get(db, job_id)
        if job is not None and not job.cancel_requested:
            job.cancel_requested = True
            db.flush()
        return True
    return False

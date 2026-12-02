"""
Celery application factory and Redis health/broker utilities (Phase 4).

Key reliability properties:
- Strictly JSON serialization (rejects pickle/unsafe serializers).
- At-least-once delivery semantics (`task_acks_late=True`, `task_reject_on_worker_lost=True`,
  `worker_prefetch_multiplier=1`).
- Broker URLs and timeouts resolved from centralized `Settings`.
- Explicit Redis health verification with redacted URL reporting.
"""
from __future__ import annotations

import logging
import threading
from typing import Any, Optional

import redis
from celery import Celery

from core.config import Settings, get_settings
from core.redaction import redact_string, redact_url_credentials

logger = logging.getLogger(__name__)

_POOL_LOCK = threading.Lock()
_REDIS_POOLS: dict[tuple[str, float, float], redis.ConnectionPool] = {}


def _get_redis_pool(redis_url: str, socket_timeout: float, connect_timeout: float) -> redis.ConnectionPool:
    key = (redis_url, float(socket_timeout), float(connect_timeout))
    with _POOL_LOCK:
        pool = _REDIS_POOLS.get(key)
        if pool is None:
            pool = redis.ConnectionPool.from_url(
                redis_url,
                socket_timeout=socket_timeout,
                socket_connect_timeout=connect_timeout,
                decode_responses=True,
                max_connections=32,
            )
            _REDIS_POOLS[key] = pool
        return pool


def build_redis_client(settings: Optional[Settings] = None) -> redis.Redis:
    """Create a configured pooled Redis client from centralized Settings."""
    cfg = settings or get_settings()
    redis_url = cfg.require_redis_url()
    pool = _get_redis_pool(
        redis_url,
        cfg.redis_socket_timeout_sec,
        cfg.redis_connect_timeout_sec,
    )
    return redis.Redis(connection_pool=pool)


def check_redis_health(settings: Optional[Settings] = None) -> dict[str, Any]:
    """Verify real Redis connectivity via PING without exposing credentials."""
    cfg = settings or get_settings()
    raw_url = cfg.get_redis_url()
    if not raw_url:
        return {"ok": False, "error": "REDIS_URL is not configured"}
    client: Optional[redis.Redis] = None
    try:
        client = build_redis_client(cfg)
        pong = client.ping()
        return {
            "ok": bool(pong),
            "url": redact_url_credentials(raw_url),
        }
    except Exception as exc:
        logger.warning(
            "Redis health check failed (%s): %s",
            type(exc).__name__,
            redact_string(str(exc)),
        )
        return {
            "ok": False,
            "error": type(exc).__name__,
        }
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


def build_celery_app(settings: Optional[Settings] = None) -> Celery:
    """Construct a validated Celery instance from centralized Settings."""
    cfg = settings or get_settings()
    if cfg.app_env == "production":
        broker_url = cfg.get_celery_broker_url()
    else:
        broker_url = (
            cfg.celery_broker_url.get_secret_value()
            if cfg.celery_broker_url is not None
            else (cfg.get_redis_url() or "redis://localhost:6379/0")
        )
    backend_url = (
        cfg.celery_result_backend.get_secret_value()
        if cfg.celery_result_backend is not None
        else broker_url
    )

    app = Celery("repotask_forge")
    app.conf.update(
        broker_url=broker_url,
        result_backend=backend_url,
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        event_serializer="json",
        enable_utc=True,
        timezone="UTC",
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=cfg.celery_worker_prefetch_multiplier,
        worker_concurrency=cfg.celery_worker_concurrency,
        task_soft_time_limit=cfg.celery_task_soft_time_limit_sec,
        task_time_limit=cfg.celery_task_time_limit_sec,
        task_default_queue=cfg.celery_default_queue,
        task_routes={
            "worker.run_generation_job": {"queue": cfg.celery_default_queue},
            "worker.run_pipeline_stage": {"queue": cfg.celery_stage_queue},
            "worker.reconcile_outbox_and_recovery": {"queue": cfg.celery_default_queue},
            "worker.reconcile_orphan_containers": {"queue": cfg.celery_default_queue},
            "worker.reconcile_harbor_orphan_containers": {"queue": cfg.celery_validation_queue},
            "worker.run_legacy_pipeline": {"queue": cfg.celery_default_queue},
        },
        beat_schedule={
            "reconcile-outbox-and-stale-jobs": {
                "task": "worker.reconcile_outbox_and_recovery",
                "schedule": float(cfg.recovery_reconcile_interval_sec),
                "options": {"queue": cfg.celery_default_queue},
            },
            "reconcile-orphan-containers": {
                "task": "worker.reconcile_orphan_containers",
                "schedule": float(cfg.runner_cleanup_interval_sec),
                "options": {"queue": cfg.celery_default_queue},
            },
            "reconcile-harbor-orphan-containers": {
                "task": "worker.reconcile_harbor_orphan_containers",
                "schedule": float(cfg.runner_cleanup_interval_sec),
                "options": {"queue": cfg.celery_validation_queue},
            },
        },
        broker_transport_options={
            "visibility_timeout": cfg.celery_visibility_timeout_sec,
            "socket_timeout": cfg.redis_socket_timeout_sec,
            "socket_connect_timeout": cfg.redis_connect_timeout_sec,
            "retry_on_timeout": True,
        },
        broker_connection_retry_on_startup=True,
        worker_send_task_events=True,
        task_send_sent_event=True,
        result_expires=3600,
        imports=("worker.pipeline_tasks",),
    )
    return app


celery_app = build_celery_app()


def get_worker_health(settings: Optional[Settings] = None) -> dict[str, Any]:
    """Return non-sensitive Redis broker and active worker status metadata."""
    cfg = settings or get_settings()
    redis_info = check_redis_health(cfg)
    active_workers: list[str] = []
    inspect_ok = False
    if redis_info["ok"]:
        try:
            app_ref = build_celery_app(cfg) if settings is not None else celery_app
            inspector = app_ref.control.inspect(timeout=min(2.0, cfg.redis_socket_timeout_sec))
            ping_res = inspector.ping() if inspector else None
            if isinstance(ping_res, dict):
                active_workers = sorted(ping_res.keys())
                inspect_ok = len(active_workers) > 0
        except Exception as exc:
            logger.debug("Celery inspect skipped/failed: %s", type(exc).__name__)
    return {
        "broker_ok": bool(redis_info["ok"]),
        "worker_reachable": inspect_ok,
        "active_worker_count": len(active_workers),
        "queues": [
            cfg.celery_default_queue,
            cfg.celery_stage_queue,
            cfg.celery_validation_queue,
        ],
    }

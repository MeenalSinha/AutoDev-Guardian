"""Durable SSE event bus backed by PostgreSQL/SQLite `job_events` and best-effort Redis Pub/Sub."""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

import redis
from sqlalchemy.orm import Session

from core.config import Settings, get_settings
from core.models import JobEvent
from core.redaction import redact_mapping, redact_string
from core.repositories import JobEventRepository

logger = logging.getLogger(__name__)


class SSECapacityExceededError(RuntimeError):
    """Raised when active concurrent SSE connections reach sse_max_concurrent_clients."""


class _SSEConnectionRegistry:
    """Process-local thread-safe active SSE client counter honoring sse_max_concurrent_clients."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active = 0

    @property
    def active_count(self) -> int:
        with self._lock:
            return self._active

    def acquire(self, max_clients: int) -> int:
        with self._lock:
            if self._active >= max_clients:
                raise SSECapacityExceededError(
                    f"Concurrent SSE client cap reached ({max_clients})."
                )
            self._active += 1
            return self._active

    def release(self) -> int:
        with self._lock:
            if self._active > 0:
                self._active -= 1
            return self._active

    def reset(self) -> None:
        with self._lock:
            self._active = 0


SSE_CONNECTION_REGISTRY = _SSEConnectionRegistry()


def redis_channel_for_job(job_id: str, settings: Optional[Settings] = None) -> str:
    cfg = settings or get_settings()
    return f"{cfg.sse_redis_channel_prefix}:{job_id}"


def format_sse_frame(
    *,
    event_id: Optional[str],
    event_type: str,
    data: dict[str, Any],
) -> str:
    lines: list[str] = []
    if event_id:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event_type}")
    safe_data = redact_mapping(data)
    lines.append(f"data: {json.dumps(safe_data, default=str)}")
    return "\n".join(lines) + "\n\n"


def format_event_row_as_sse(ev: JobEvent) -> str:
    envelope = {
        "event_id": ev.event_id,
        "job_id": str(ev.job_id),
        "event_type": ev.event_type,
        "stage_id": ev.stage_id,
        "payload": dict(ev.payload_json or {}),
        "created_at": ev.created_at.isoformat() if ev.created_at else datetime.now(timezone.utc).isoformat(),
    }
    return format_sse_frame(
        event_id=ev.event_id,
        event_type=ev.event_type,
        data=envelope,
    )


class JobEventBus:
    """Persists ordered JobEvent rows authoritatively and publishes best-effort to Redis Pub/Sub."""

    @staticmethod
    def _next_event_id() -> str:
        return f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:10]}"

    @classmethod
    def record(
        cls,
        db: Session,
        *,
        job_id: str,
        event_type: str,
        stage_id: Optional[str] = None,
        payload: Optional[dict[str, Any]] = None,
    ) -> JobEvent:
        """Persist a redacted JobEvent row inside the caller's DB transaction."""
        clean_payload = redact_mapping(dict(payload or {}))
        ev = JobEventRepository.append(
            db,
            event_id=cls._next_event_id(),
            job_id=job_id,
            event_type=event_type,
            stage_id=stage_id,
            payload_json=clean_payload,
        )
        return ev

    @staticmethod
    def publish_best_effort(
        ev: JobEvent,
        *,
        settings: Optional[Settings] = None,
    ) -> bool:
        """Best-effort publish to Redis Pub/Sub; failures never propagate to callers."""
        cfg = settings or get_settings()
        channel = redis_channel_for_job(str(ev.job_id), cfg)
        envelope = {
            "event_id": ev.event_id,
            "job_id": str(ev.job_id),
            "event_type": ev.event_type,
            "stage_id": ev.stage_id,
            "payload": redact_mapping(dict(ev.payload_json or {})),
            "created_at": ev.created_at.isoformat() if ev.created_at else datetime.now(timezone.utc).isoformat(),
        }
        client: Optional[redis.Redis] = None
        try:
            timeout = min(1.0, float(cfg.redis_socket_timeout_sec))
            client = redis.Redis.from_url(
                cfg.redis_url_value,
                socket_connect_timeout=timeout,
                socket_timeout=timeout,
                decode_responses=True,
            )
            client.publish(channel, json.dumps(envelope, default=str))
            return True
        except Exception as exc:
            logger.debug(
                "Best-effort Redis Pub/Sub publish skipped for job=%s (%s): %s",
                ev.job_id,
                type(exc).__name__,
                redact_string(str(exc)),
            )
            return False
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    @classmethod
    def emit(
        cls,
        db: Session,
        *,
        job_id: str,
        event_type: str,
        stage_id: Optional[str] = None,
        payload: Optional[dict[str, Any]] = None,
        settings: Optional[Settings] = None,
    ) -> JobEvent:
        """Persist JobEvent in DB, flush, and publish best-effort to Redis Pub/Sub."""
        ev = cls.record(
            db,
            job_id=job_id,
            event_type=event_type,
            stage_id=stage_id,
            payload=payload,
        )
        cls.publish_best_effort(ev, settings=settings)
        return ev

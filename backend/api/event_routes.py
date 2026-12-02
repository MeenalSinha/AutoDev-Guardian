"""Durable SSE streaming routes with Last-Event-ID replay & Redis Pub/Sub (Phase 17)."""
from __future__ import annotations

import json
import time
from typing import Iterator, Optional

import redis
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from api.dependencies import authorize_job, require_active_user
from core.auth import UserPublic
from core.config import Settings, get_settings
from core.database import get_db, get_db_session
from core.rate_limit import current_rate_limit_settings, limiter
from core.repositories import JobEventRepository, JobRepository
from services.event_bus import (
    SSE_CONNECTION_REGISTRY,
    SSECapacityExceededError,
    format_event_row_as_sse,
    format_sse_frame,
    redis_channel_for_job,
)
from services.metrics import METRICS

event_router = APIRouter(tags=["events"])

_TERMINAL_JOB_STATUSES = frozenset({"completed", "failed", "cancelled"})


def _cfg(request: Request) -> Settings:
    return getattr(request.app.state, "settings", None) or get_settings()


def _rate_sse() -> str:
    return current_rate_limit_settings().rate_limit_sse_connect


def _reject_query_token(request: Request) -> None:
    for param in ("token", "access_token", "jwt", "auth"):
        if param in request.query_params:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Query-string authentication tokens are forbidden; send Authorization Bearer header.",
                headers={"WWW-Authenticate": "Bearer"},
            )


@event_router.get("/jobs/{job_id}/events")
@limiter.limit(_rate_sse)
def stream_job_events(
    job_id: str,
    request: Request,
    replay_only: bool = Query(default=False),
    _: None = Depends(_reject_query_token),
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    cfg = _cfg(request)
    job = authorize_job(db, job_id=job_id, actor=current_user, request=request)
    initial_status = str(job.status)
    last_event_id = request.headers.get("last-event-id") or request.headers.get("Last-Event-ID")
    replay_rows = JobEventRepository.list_for_job(
        db,
        job_id,
        after_event_id=last_event_id,
        limit=int(cfg.sse_replay_window),
    )

    try:
        active = SSE_CONNECTION_REGISTRY.acquire(int(cfg.sse_max_concurrent_clients))
        METRICS.set_sse_active(active)
    except SSECapacityExceededError as exc:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)) from exc

    def _event_stream() -> Iterator[str]:
        cursor_id: Optional[str] = last_event_id
        seen_ids: set[str] = set()
        pubsub = None
        redis_client: Optional[redis.Redis] = None
        started_at = time.monotonic()
        last_heartbeat = started_at
        released = False

        try:
            for row in replay_rows:
                seen_ids.add(row.event_id)
                cursor_id = row.event_id
                yield format_event_row_as_sse(row)

            if replay_only or initial_status in _TERMINAL_JOB_STATUSES:
                yield format_sse_frame(
                    event_id=cursor_id,
                    event_type="job_snapshot",
                    data={"job_id": job_id, "status": initial_status, "terminal": initial_status in _TERMINAL_JOB_STATUSES},
                )
                return

            # Attempt best-effort Redis Pub/Sub subscription; fall back cleanly to DB polling if unavailable
            try:
                timeout = min(0.5, float(cfg.redis_socket_timeout_sec))
                redis_client = redis.Redis.from_url(
                    cfg.redis_url_value,
                    socket_connect_timeout=timeout,
                    socket_timeout=timeout,
                    decode_responses=True,
                )
                pubsub = redis_client.pubsub(ignore_subscribe_messages=True)
                pubsub.subscribe(redis_channel_for_job(job_id, cfg))
            except Exception:
                pubsub = None

            max_dur = float(cfg.sse_max_connection_duration_sec)
            hb_interval = float(cfg.sse_heartbeat_interval_sec)

            while (time.monotonic() - started_at) < max_dur:
                if pubsub is not None:
                    try:
                        msg = pubsub.get_message(timeout=0.4)
                        if msg and isinstance(msg.get("data"), str):
                            env = json.loads(msg["data"])
                            eid = str(env.get("event_id") or "")
                            if eid and eid not in seen_ids:
                                seen_ids.add(eid)
                                cursor_id = eid
                                yield format_sse_frame(
                                    event_id=eid,
                                    event_type=str(env.get("event_type") or "message"),
                                    data=env,
                                )
                    except Exception:
                        pubsub = None
                else:
                    time.sleep(0.4)

                with get_db() as poll_db:
                    new_rows = JobEventRepository.list_for_job(
                        poll_db,
                        job_id,
                        after_event_id=cursor_id,
                        limit=50,
                    )
                    for r in new_rows:
                        if r.event_id not in seen_ids:
                            seen_ids.add(r.event_id)
                            cursor_id = r.event_id
                            yield format_event_row_as_sse(r)
                    cur_job = JobRepository.get(poll_db, job_id)
                    cur_status = str(cur_job.status) if cur_job else "unknown"

                if cur_status in _TERMINAL_JOB_STATUSES:
                    yield format_sse_frame(
                        event_id=cursor_id,
                        event_type="job_snapshot",
                        data={"job_id": job_id, "status": cur_status, "terminal": True},
                    )
                    return

                now = time.monotonic()
                if (now - last_heartbeat) >= hb_interval:
                    last_heartbeat = now
                    yield ": heartbeat\n\n"
        finally:
            if pubsub is not None:
                try:
                    pubsub.close()
                except Exception:
                    pass
            if redis_client is not None:
                try:
                    redis_client.close()
                except Exception:
                    pass
            if not released:
                released = True
                rem = SSE_CONNECTION_REGISTRY.release()
                METRICS.set_sse_active(rem)

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )

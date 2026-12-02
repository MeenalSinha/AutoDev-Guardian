"""Prometheus /metrics scrape endpoint with configurable auth & enable toggle (Phase 17)."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from core.auth import UserPublic, get_current_user
from core.config import Settings, get_settings
from services.metrics import METRICS

metrics_router = APIRouter(tags=["observability"])


def _cfg(request: Request) -> Settings:
    return getattr(request.app.state, "settings", None) or get_settings()


@metrics_router.get("/metrics")
def scrape_metrics(
    request: Request,
    current_user: Optional[UserPublic] = Depends(get_current_user),
):
    cfg = _cfg(request)
    if not cfg.metrics_enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Metrics endpoint disabled.")
    if cfg.metrics_auth_required and (current_user is None or not current_user.is_active):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required for metrics scrape.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    payload, content_type = METRICS.render_prometheus_text()
    return Response(content=payload, media_type=content_type)

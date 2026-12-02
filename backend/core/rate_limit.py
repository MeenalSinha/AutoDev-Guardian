"""Shared SlowAPI Limiter & per-request Settings context across FastAPI app instances."""
from __future__ import annotations

from contextvars import ContextVar
from typing import Optional

from slowapi import Limiter
from slowapi.util import get_remote_address

from core.config import Settings, get_settings

limiter = Limiter(key_func=get_remote_address)
ACTIVE_RATE_LIMIT_SETTINGS: ContextVar[Optional[Settings]] = ContextVar(
    "ACTIVE_RATE_LIMIT_SETTINGS", default=None
)


def current_rate_limit_settings() -> Settings:
    """Return active request app Settings when running inside ASGI dispatch, else global Settings."""
    return ACTIVE_RATE_LIMIT_SETTINGS.get() or get_settings()

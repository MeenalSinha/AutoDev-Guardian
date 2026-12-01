"""
Structured logging configuration using structlog.

Provides:
- JSON log output in production (log_format="json")
- Human-readable colored output in development (log_format="console")
- Request ID injection for tracing across backend operations
- Centralized secret redaction across both structlog and stdlib logging
- Configurable stream output (`stdout` / `stderr`) without hardcoded log dirs
"""
from __future__ import annotations

import logging
import sys
from contextvars import ContextVar, Token
from typing import Any, Optional

import structlog

from core.config import Settings, get_settings
from core.redaction import (
    SecretRedactingFilter,
    redact_string,
    redact_structlog_event,
)

# Per-request trace ID stored in a context var
request_id_var: ContextVar[str] = ContextVar("request_id", default="")


def bind_request_id(request_id: str) -> Token[str]:
    """Bind a validated request correlation ID to contextvars."""
    structlog.contextvars.bind_contextvars(request_id=request_id)
    return request_id_var.set(request_id)


def reset_request_id(token: Token[str]) -> None:
    """Restore previous request_id contextvar state after request completion."""
    request_id_var.reset(token)
    structlog.contextvars.unbind_contextvars("request_id")


def _inject_request_id(
    _logger: Any, _method_name: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    rid = event_dict.get("request_id") or request_id_var.get("")
    if rid:
        event_dict["request_id"] = rid
    return event_dict


def _redact_exception_field(
    _logger: Any, _method_name: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    if "exception" in event_dict and isinstance(event_dict["exception"], str):
        event_dict["exception"] = redact_string(event_dict["exception"])
    return event_dict


def setup_logging(settings: Optional[Settings] = None) -> None:
    """Configure structlog and stdlib logging from centralized Settings."""
    cfg = settings or get_settings()
    log_level = cfg.log_level
    log_format = cfg.log_format or ("json" if cfg.app_env == "production" else "console")
    stream = sys.stderr if cfg.log_output == "stderr" else sys.stdout

    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        _inject_request_id,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]
    if cfg.redact_secrets:
        shared_processors.append(_redact_exception_field)
        shared_processors.append(redact_structlog_event)

    if log_format == "json":
        renderer: Any = structlog.processors.JSONRenderer()
    else:
        renderer = structlog.dev.ConsoleRenderer(
            colors=bool(getattr(stream, "isatty", lambda: False)())
        )

    structlog.configure(
        processors=shared_processors
        + [
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=False,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        processor=renderer,
        foreign_pre_chain=shared_processors,
    )

    handler = logging.StreamHandler(stream)
    handler.setFormatter(formatter)
    if cfg.redact_secrets:
        handler.addFilter(SecretRedactingFilter())

    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(getattr(logging, log_level, logging.INFO))

    for noisy in ("uvicorn.access", "sqlalchemy.engine"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str):
    return structlog.get_logger(name)

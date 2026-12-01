"""
Centralized secret redaction utilities for logs, exceptions, and diagnostics.

Ensures credentials, tokens, JWTs, API keys, cookies, Authorization headers,
and database passwords are never emitted in application logs, audit trails,
or configuration error messages.
"""
from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

REDACTED = "[REDACTED]"

_SENSITIVE_KEY_FRAGMENTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "set-cookie",
    "jwt",
    "private_key",
    "credential",
    "passphrase",
)

_PARTIAL_URL_KEYS = ("database_url", "db_url", "redis_url", "dsn")

# Inline secret patterns
_BEARER_RE = re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9\-._~+/=]{6,}")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{6,}\b")
_PREFIXED_KEY_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{12,}|hf_[A-Za-z0-9]{12,}|AIza[0-9A-Za-z_-]{20,}"
    r"|ghp_[A-Za-z0-9]{20,}|glpat-[A-Za-z0-9_-]{12,})\b"
)
_URL_CREDS_RE = re.compile(
    r"([a-zA-Z][a-zA-Z0-9+.-]*://[^:\s/@]+):([^@\s/]+)@"
)
_HEADER_SECRET_RE = re.compile(
    r"(?i)\b(Authorization|Proxy-Authorization|Cookie|Set-Cookie|X-API-Key|PRIVATE-TOKEN)"
    r"\s*[:=]\s*((?:Bearer|Basic|Token)\s+\S+|\S+)"
)
_KV_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|secret|jwt_secret_key|api_key|apikey|access_token|refresh_token|bootstrap_admin_password)"
    r"\s*([=:])\s*(['\"]?)([^\s'\",;}{]{1,})\3"
)


def is_sensitive_key(key: str) -> bool:
    """Return True if a mapping/field key represents a secret value."""
    normalized = key.lower().replace("-", "_")
    return any(frag in normalized for frag in _SENSITIVE_KEY_FRAGMENTS)


def redact_url_credentials(url: str) -> str:
    """Mask only the password inside a DSN/URL while keeping host/path diagnostics."""
    if not url or "://" not in url:
        return url
    try:
        parts = urlsplit(url)
        if parts.password is None:
            return url
        username = parts.username or ""
        hostname = parts.hostname or ""
        if ":" in hostname and not hostname.startswith("["):
            hostname = f"[{hostname}]"
        port = f":{parts.port}" if parts.port else ""
        netloc = f"{username}:***@{hostname}{port}" if username else f"***@{hostname}{port}"
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    except Exception:
        return _URL_CREDS_RE.sub(r"\1:***@", url)


def redact_string(text: str) -> str:
    """Scrub sensitive tokens, credentials, headers, and URLs from free text."""
    if not text:
        return text
    result = _BEARER_RE.sub(rf"\1 {REDACTED}", text)
    result = _JWT_RE.sub(REDACTED, result)
    result = _PREFIXED_KEY_RE.sub(REDACTED, result)
    result = _URL_CREDS_RE.sub(r"\1:***@", result)
    result = _HEADER_SECRET_RE.sub(rf"\1: {REDACTED}", result)
    result = _KV_SECRET_RE.sub(rf"\1\2{REDACTED}", result)
    return result


def redact_mapping(value: Any, *, _depth: int = 0) -> Any:
    """Recursively redact sensitive keys and string values in nested structures."""
    if _depth > 12:
        return "[TRUNCATED]"
    if isinstance(value, dict):
        sanitized: dict[Any, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            lower_k = key_str.lower().replace("-", "_")
            if any(p in lower_k for p in _PARTIAL_URL_KEYS) and isinstance(v, str):
                sanitized[k] = redact_url_credentials(v)
            elif is_sensitive_key(key_str):
                sanitized[k] = REDACTED if v not in (None, "") else v
            else:
                sanitized[k] = redact_mapping(v, _depth=_depth + 1)
        return sanitized
    if isinstance(value, list):
        return [redact_mapping(item, _depth=_depth + 1) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_mapping(item, _depth=_depth + 1) for item in value)
    if isinstance(value, str):
        return redact_string(value)
    return value


def redact_exception(exc: BaseException) -> str:
    """Return a safe exception summary with credentials scrubbed."""
    return f"{type(exc).__name__}: {redact_string(str(exc))}"


def redact_structlog_event(
    _logger: Any, _method_name: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    """Structlog processor that redacts sensitive fields and inline secrets."""
    return redact_mapping(event_dict)


class SecretRedactingFilter(logging.Filter):
    """Stdlib logging filter that scrubs secrets from log messages and args."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            redacted = redact_string(rendered)
            if redacted != rendered:
                record.msg = redacted
                record.args = ()
            elif isinstance(record.msg, str):
                record.msg = redact_string(record.msg)
        except Exception:
            # Never drop log emission or crash on formatting failure
            pass
        return True

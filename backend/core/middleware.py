"""
Pure-ASGI middlewares for Request-ID correlation and request body size limits.

Using pure-ASGI middlewares avoids Starlette `BaseHTTPMiddleware` request-body
buffering and task-group wrapping issues on streaming/chunked requests.
"""
from __future__ import annotations

import json
import re
import uuid
from typing import Awaitable, Callable

from core.logging_config import bind_request_id, reset_request_id

_VALID_REQUEST_ID_RE = re.compile(r"^[a-zA-Z0-9._-]{1,64}$")


class _PayloadTooLargeError(Exception):
    """Internal sentinel raised when streamed request bytes exceed limit."""


def resolve_request_id(raw_value: str | None) -> str:
    if raw_value:
        candidate = raw_value.strip()
        if _VALID_REQUEST_ID_RE.match(candidate):
            return candidate
    return uuid.uuid4().hex


class RequestCorrelationMiddleware:
    """Pure-ASGI middleware validating/generating X-Request-ID and binding context."""

    def __init__(self, app, *, header_name: str = "X-Request-ID") -> None:
        self.app = app
        self.header_name = header_name
        self._header_bytes = header_name.lower().encode("latin-1")

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming: str | None = None
        for k, v in scope.get("headers", []):
            if k.lower() == self._header_bytes:
                incoming = v.decode("latin-1", errors="ignore")
                break

        req_id = resolve_request_id(incoming)
        scope.setdefault("state", {})["request_id"] = req_id
        token = bind_request_id(req_id)

        async def send_with_request_id(message: dict) -> None:
            if message["type"] == "http.response.start":
                headers = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.lower() != self._header_bytes
                ]
                headers.append((self._header_bytes, req_id.encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            reset_request_id(token)


class RequestBodySizeLimitMiddleware:
    """ASGI middleware rejecting oversized Content-Length and chunked bodies with 413."""

    def __init__(self, app, *, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive: Callable[[], Awaitable[dict]], send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        cl_headers = [
            v for k, v in scope.get("headers", []) if k.lower() == b"content-length"
        ]
        if cl_headers:
            parsed_lengths: set[int] = set()
            for raw_cl in cl_headers:
                stripped = raw_cl.strip()
                if not re.fullmatch(rb"[0-9]+", stripped):
                    await self._send_json(send, 400, {"detail": "Invalid Content-Length header"})
                    return
                parsed_lengths.add(int(stripped.decode("ascii")))
            if len(parsed_lengths) > 1:
                await self._send_json(send, 400, {"detail": "Conflicting Content-Length headers"})
                return
            content_length = next(iter(parsed_lengths))
            if content_length > self.max_bytes:
                await self._send_json(send, 413, {"detail": "Request too large"})
                return

        received_bytes = 0
        response_started = False
        limit_exceeded = False
        sent_413 = False

        async def wrapped_send(message: dict) -> None:
            nonlocal response_started, sent_413
            if limit_exceeded:
                if not response_started and not sent_413:
                    sent_413 = True
                    response_started = True
                    await self._send_json(send, 413, {"detail": "Request too large"})
                return
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        async def limited_receive() -> dict:
            nonlocal received_bytes, limit_exceeded
            message = await receive()
            if message["type"] == "http.request":
                chunk = message.get("body", b"")
                received_bytes += len(chunk)
                if received_bytes > self.max_bytes:
                    limit_exceeded = True
                    raise _PayloadTooLargeError()
            return message

        try:
            await self.app(scope, limited_receive, wrapped_send)
        except _PayloadTooLargeError:
            if not response_started and not sent_413:
                sent_413 = True
                await self._send_json(send, 413, {"detail": "Request too large"})

    @staticmethod
    async def _send_json(send, status_code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": status_code,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body, "more_body": False})

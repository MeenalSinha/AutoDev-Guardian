"""Distributed-capable concurrency & RPM/TPM rate limiter (Redis with local fallback)."""
from __future__ import annotations

import threading
import time
from collections import deque
from contextlib import contextmanager
from typing import Iterator, Optional

from services.llm.errors import LLMRateLimitError


class DistributedRateLimiter:
    """
    Coordinates concurrent in-flight requests, RPM, and TPM limits across workers.

    Uses Redis when `redis_url` is configured and reachable; otherwise enforces
    thread-safe sliding windows within the local worker process.
    """

    def __init__(
        self,
        *,
        max_concurrent: int,
        rpm: int,
        tpm: int,
        redis_url: Optional[str] = None,
        key_prefix: str = "rtf:llm:rl",
    ) -> None:
        self.max_concurrent = max(1, int(max_concurrent))
        self.rpm = max(1, int(rpm))
        self.tpm = max(100, int(tpm))
        self.redis_url = redis_url
        self.key_prefix = key_prefix

        self._sem = threading.BoundedSemaphore(self.max_concurrent)
        self._lock = threading.Lock()
        self._req_timestamps: deque[float] = deque()
        self._tok_events: deque[tuple[float, int]] = deque()
        self._redis_client = None
        self._redis_checked = False

    def _get_redis(self):
        if self._redis_checked:
            return self._redis_client
        self._redis_checked = True
        if not self.redis_url:
            return None
        try:
            import redis

            client = redis.Redis.from_url(
                self.redis_url,
                socket_connect_timeout=0.5,
                socket_timeout=0.5,
                decode_responses=True,
            )
            client.ping()
            self._redis_client = client
        except Exception:
            self._redis_client = None
        return self._redis_client

    def acquire_quota(self, *, provider: str, estimated_tokens: int) -> None:
        client = self._get_redis()
        if client is not None:
            try:
                bucket = int(time.time() // 60)
                rpm_key = f"{self.key_prefix}:{provider}:rpm:{bucket}"
                tpm_key = f"{self.key_prefix}:{provider}:tpm:{bucket}"
                pipe = client.pipeline()
                pipe.incr(rpm_key, 1)
                pipe.expire(rpm_key, 120)
                pipe.incrby(tpm_key, max(1, int(estimated_tokens)))
                pipe.expire(tpm_key, 120)
                req_cnt, _, tok_cnt, _ = pipe.execute()
                if int(req_cnt) > self.rpm:
                    raise LLMRateLimitError(
                        f"Distributed RPM limit exceeded for '{provider}' ({req_cnt}/{self.rpm}).",
                        retry_after_sec=1.0,
                    )
                if int(tok_cnt) > self.tpm:
                    raise LLMRateLimitError(
                        f"Distributed TPM limit exceeded for '{provider}' ({tok_cnt}/{self.tpm}).",
                        retry_after_sec=1.0,
                    )
                return
            except LLMRateLimitError:
                raise
            except Exception:
                pass  # Fallback cleanly to local process limiter if Redis errors mid-call

        now = time.monotonic()
        cutoff = now - 60.0
        with self._lock:
            while self._req_timestamps and self._req_timestamps[0] < cutoff:
                self._req_timestamps.popleft()
            while self._tok_events and self._tok_events[0][0] < cutoff:
                self._tok_events.popleft()

            if len(self._req_timestamps) >= self.rpm:
                wait = max(0.05, 60.0 - (now - self._req_timestamps[0]))
                raise LLMRateLimitError(
                    f"Local RPM limit exceeded for '{provider}' ({len(self._req_timestamps)}/{self.rpm}).",
                    retry_after_sec=round(wait, 2),
                )
            tok_sum = sum(t for _, t in self._tok_events)
            if tok_sum + estimated_tokens > self.tpm:
                wait = max(0.05, 60.0 - (now - self._tok_events[0][0])) if self._tok_events else 1.0
                raise LLMRateLimitError(
                    f"Local TPM limit exceeded for '{provider}' ({tok_sum}/{self.tpm}).",
                    retry_after_sec=round(wait, 2),
                )
            self._req_timestamps.append(now)
            self._tok_events.append((now, max(1, int(estimated_tokens))))

    @contextmanager
    def concurrency_slot(self, *, acquire_timeout_sec: float = 10.0) -> Iterator[None]:
        acquired = self._sem.acquire(timeout=acquire_timeout_sec)
        if not acquired:
            raise LLMRateLimitError(
                f"LLM max concurrency limit reached ({self.max_concurrent} active calls).",
                retry_after_sec=0.5,
            )
        try:
            yield
        finally:
            self._sem.release()

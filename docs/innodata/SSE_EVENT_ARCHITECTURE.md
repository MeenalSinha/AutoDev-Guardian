# SSE Event Streaming Architecture (Phase 17)

Implemented in [event_bus.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/services/event_bus.py) and [event_routes.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/api/event_routes.py).

## Dual-Layer Durability

1. **Authoritative Persistence:** `JobEventBus.emit(...)` persists every stage/job transition into `job_events` (`JobEventRepository.append`) with monotonic `event_id` and `redact_mapping`-scrubbed payloads inside the stage coordinator transaction (`stage_started`, `stage_completed`, `stage_failed`, `job_completed`, `job_failed`).
2. **Best-Effort Pub/Sub Fan-Out:** Publishes JSON envelopes to `{sse_redis_channel_prefix}:{job_id}` with bounded timeouts. Redis outages never cause stage failures.
3. **Replay & Tail Recovery:** `GET /api/jobs/{job_id}/events` honors `Last-Event-ID` bounded by `settings.sse_replay_window` and seamlessly tails via Redis Pub/Sub with DB polling fallback, `: heartbeat` keepalives (`sse_heartbeat_interval_sec`), and auto-termination at terminal job status or `sse_max_connection_duration_sec`.
4. **Connection Safety:** Rejects query-string tokens (`?token=`, `?jwt=`, etc.) with `401 Unauthorized` and enforces `settings.sse_max_concurrent_clients` via thread-safe `SSE_CONNECTION_REGISTRY` (`429 Too Many Requests`).

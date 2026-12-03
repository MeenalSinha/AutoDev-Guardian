# Frontend API Integration

- **Transport (`frontend/src/services/apiClient.js`):** Centralized `getApiBase()`, `AbortController` timeouts (`25000ms`), idempotent `GET`-only transient retry (`502`/`503`/`504`), `401` session clearing via `unauthorizedHandler`, and authorized binary downloads (`downloadAuthorizedBlob`).
- **Service Bindings (`frontend/src/services/forgeApi.js`):** Maps 1:1 to Phase 17 & core backend endpoints (`/auth/*`, `/repositories*`, `/projects*`, `/jobs*`, `/jobs/{id}/harbor-tasks*`, `/jobs/{id}/quality-reports`, `/jobs/{id}/diversity-report`, `/jobs/{id}/evidence*`, `/health/ready`, `/health/infrastructure`).
- **SSE (`frontend/src/hooks/usePipelineEvents.js`):** Uses authenticated `fetch()` streaming with `Authorization: Bearer` header and `Last-Event-ID` reconnect cursor (no JWTs in query parameters), `parseSseChunk` frame/heartbeat parser, `event_id` deduplication, and bounded fallback refresh when disconnected.

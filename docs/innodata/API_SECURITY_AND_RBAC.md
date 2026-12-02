# API Security & RBAC Matrix (Phase 17)

- **Authentication:** HS256 JWT Bearer (`Authorization: Bearer <token>`). Query-string JWTs on SSE routes (`?token=`, `?jwt=`, `?access_token=`, `?auth=`) are explicitly rejected with `401 Unauthorized`.
- **RBAC:**
  - Mutating routes (`repo acquire`, `evidence export`, `harbor validate`, `/health/infrastructure`) require `operator` or `admin` (`403` for `viewer`).
  - Owner-scoped reads & downloads return `404` for cross-user IDOR attempts (plus persistent `AuditLog`), while `admin` access is audited.
- **Rate Limiting:** Shared SlowAPI limiter reads per-app configuration safely via `current_rate_limit_settings()` (`rate_limit_repo_acquire`, `rate_limit_evidence_export`, `rate_limit_harbor_validate`, `rate_limit_sse_connect`, `rate_limit_job_create`).
- **Docker Isolation:** API modules do not import `docker` (`test_phase17_health.py` AST check).

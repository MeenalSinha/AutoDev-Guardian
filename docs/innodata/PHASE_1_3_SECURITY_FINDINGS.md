# Security Audit Findings — Phases 1–3 Stabilization

**Date:** `2026-12-01`  
**Static Analysis:** `python -m bandit -r api core -ll` -> **0 High / 0 Medium issues** across `6,335` lines scanned (`0` `#nosec` suppressions).

---

## Security Findings Register

| ID | Severity | Component | Finding & Exploit Scenario | Remediation & Status |
|---|---|---|---|---|
| **SEC-AUD-01** | **HIGH** | `backend/core/artifacts.py` (`_authorize_access`) | Calling `retrieve_bytes`, `verify_artifact`, or `delete_artifact` with the default `actor_user_id=None` silently bypassed ownership verification (fail-open anti-IDOR risk for internal callers omitting actor ID). | **FIXED:** `_authorize_access` now rejects missing/empty `actor_user_id` (even when `is_admin=True`) with `ArtifactAccessDeniedError` unless an explicit `allow_system_access=True` flag is passed by trusted internal callers. |
| **SEC-AUD-02** | **HIGH** | `backend/core/legacy_migration.py` | Unknown legacy accounts without a `role` column were promoted to `"admin"` when `username == "admin"` and `"operator"` otherwise, causing silent privilege escalation on migration. | **FIXED:** All legacy users default to least-privilege `"viewer"` unless explicit `role_overrides` are supplied by an operator. Added email deduplication check. |
| **SEC-AUD-03** | **HIGH** | `backend/main.py`, `backend/api/auth_routes.py`, `backend/api/routes.py` | Three disjoint `slowapi.Limiter` instances meant route `@limiter.limit` decorators did not synchronize with `app.state.limiter`, failing to enforce `429` brute-force protection on `/api/auth/token` and `/api/auth/register`. | **FIXED:** Centralized shared `limiter` in `backend/core/rate_limit.py`; verified `6th` `/api/auth/register` request returns HTTP `429`. |
| **SEC-AUD-04** | **MEDIUM** | `backend/core/config.py` (`load_settings`) | Cleared and restored global `os.environ` around `Settings()`, exposing multi-threaded requests to transient empty/cross-tenant environment state and potential secret leakage between threads. | **FIXED:** Replaced global `os.environ` mutation with a thread-safe `ContextVar` + custom Pydantic `_InMemoryEnvSettingsSource`. |
| **SEC-AUD-05** | **MEDIUM** | `backend/core/middleware.py` (`RequestBodySizeLimitMiddleware`) | Overwrote duplicate `Content-Length` headers via `dict()` comprehension instead of rejecting conflicting/malformed (`+4`, `1_0`) lengths (HTTP request smuggling / ambiguous framing surface), and lacked a guard if a streamed response had already started before body overflow. | **FIXED:** Inspects all `content-length` header entries, validates ASCII digits (`[0-9]+`), returns `400` on invalid or conflicting values, enforces `413` on streamed overflow without emitting duplicate `http.response.start`. |
| **SEC-AUD-06** | **MEDIUM** | `backend/core/auth.py` (`decode_token`) | `jwt.decode` did not require `"exp"` presence if omitted from crafted tokens or validate `payload["type"] == "access"`, risking non-expiring or cross-purpose token acceptance. | **FIXED:** Enforces `options={"require_exp": True}` and `payload.get("type") == "access"`, alongside live DB `is_active` and `role` verification on the single request session. |
| **SEC-AUD-07** | **MEDIUM** | `backend/core/bootstrap.py`, `backend/api/auth_routes.py` | Concurrent initial admin bootstrap could race on `count_admins() == 0`; concurrent `/api/auth/register` could hit raw DB `IntegrityError` (`500`). | **FIXED:** Added process `threading.Lock` + PostgreSQL `pg_advisory_xact_lock` in `bootstrap_admin_user()`, and `IntegrityError` -> `409` handling in `/api/auth/register`. |
| **SEC-AUD-08** | **MEDIUM** | `backend/core/path_manager.py` (`_validate_relative_segment`) | Windows reserved device names (`CON`, `NUL`, `PRN`, `AUX`, `COM1..9`, `LPT1..9`) were checked in `validate_filename()` but bypassed inside relative path segments (`subdir/nul.txt`). | **FIXED:** Enforces reserved OS device name rejection on every segment in `_validate_relative_segment()`. |
| **SEC-AUD-09** | **LOW** | `backend/api/forge_routes.py` (`upload_project_artifact`) | Allowed associating an artifact uploaded to `project A` with `job_id` from `project B` (same owner) and formatted unexpected exceptions directly into `400` detail messages. | **FIXED:** Enforces `str(job.project_id) == str(project.id)` (`422`) and sanitizes storage error responses (`500` on `ArtifactError` without DB detail exposure). |

---

## Route Inventory & Auth Verification

Automated inspection across every `APIRoute` registered on `create_app(...)` verified in `test_phase1_3_audit.py::test_route_inventory_rejects_anonymous_access_everywhere` that **100% of non-public operational routes reject unauthenticated requests with HTTP `401`**, leaving only `/health`, `/health/ready`, `/api/auth/token`, `/api/auth/register` (policy-gated), and non-production `/api/docs`/`/api/redoc`/`/openapi.json` unauthenticated.

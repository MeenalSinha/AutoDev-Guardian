# Phases 1–3 Debugging & Integration Audit — RepoTask Forge

**Audit Date:** `2026-12-01`  
**Audit Branch:** `repotask-forge-phase-1-3-audit` (branched from `repotask-forge-phases-1-3` at commit `a7a6328`; `main` preserved at `17c989e`)  
**Benchmark Repository Verification:** `pallets/click` tag `8.5.1`, commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1` (unmodified)  
**Overall Audit Verdict:** **PASS WITH ENVIRONMENTAL CONSTRAINTS** (All deterministic bugs, security gaps, schema drift, and documentation/CI drift identified in Phases 1–3 were fixed and verified; live PostgreSQL 16 + Alembic `check` passed; remaining limitations are external sandbox network/ACL restrictions cleanly isolated.)

---

## 1. Initial Baseline Discrepancies & Diagnostic Scope

Although Phases 1–3 completion reports showed nominal test passes (`test_phase1_foundation.py` `14/14`, `test_phase2_persistence.py` `7/8` with PG skipped, `test_phase3_security.py` `6/6`, `test_offline.py` `30/30`, `test_api.py` `60/61`), deep source code inspection and adversarial edge-case auditing uncovered critical defects hidden behind single-threaded / SQLite-only runs:

1. **Global Environment Mutation (`backend/core/config.py`):** `load_settings()` cleared and restored process-wide `os.environ` inside a `try/finally` block, creating race conditions under concurrent threads or isolated multi-instance configuration loading.
2. **Global Settings & DB Leakage Across App Instances (`backend/main.py`, `backend/core/database.py`, `backend/core/auth.py`, `backend/api/`):** Handlers called global `get_settings()` and opened duplicate global sessions even when `create_app(custom_settings)` configured an isolated app instance.
3. **Fail-Open Artifact Authorization (`backend/core/artifacts.py`):** `ArtifactStore._authorize_access` allowed access whenever `actor_user_id is None`, and `retrieve_bytes`, `verify_artifact`, and `delete_artifact` defaulted `actor_user_id=None`.
4. **Orphan Artifact Blobs & Delete Race (`backend/core/artifacts.py`):** If `ArtifactRepository.create()` raised a database error after `_atomic_write_blob()`, the newly written content-addressed file remained orphaned on disk (compounded when rollback state prevented reading `db` on the failed session). Also, `delete_artifact()` unlinked blobs outside `_lock_for_digest(digest)`.
5. **Privilege Escalation & Non-Idempotent Log Import (`backend/core/legacy_migration.py`):** Legacy migration inferred `role="admin"` solely from `username=="admin"` and `"operator"` for all other users, skipped email collision filtering, and duplicated `pipeline_logs` rows on repeated invocations.
6. **Alembic vs. ORM Schema Drift on PostgreSQL (`backend/alembic/versions/0001_initial_repotask_schema.py`):** Running `alembic check` against live PostgreSQL 16 revealed 3 redundant explicit `UniqueConstraint` constraints (`uq_users_username`, `uq_users_email`, `uq_repositories_slug`) alongside unique indexes (`ix_*`) that differed from SQLAlchemy ORM metadata.
7. **Broken SlowAPI Rate Limiting (`backend/main.py`, `backend/api/auth_routes.py`, `backend/api/routes.py`):** Three separate `Limiter` objects meant decorated routes never matched `app.state.limiter`, silently disabling HTTP `429` enforcement.
8. **Concurrent Bootstrap Race & Registration Collision (`backend/core/bootstrap.py`, `backend/api/auth_routes.py`):** `bootstrap_admin_user()` lacked locking (`threading.Lock` + PostgreSQL `pg_advisory_xact_lock`), and `/api/auth/register` lacked `IntegrityError` handling for simultaneous duplicate signups.
9. **PathManager Segment Validation Gap (`backend/core/path_manager.py`):** `_validate_relative_segment()` did not enforce Windows reserved device names (`CON`, `NUL`, `COM1..9`, `LPT1..9`) inside subpaths (`resolve_within`).
10. **Middleware Header Smuggling & Stream Response Edge Cases (`backend/core/middleware.py`):** `RequestBodySizeLimitMiddleware` overwrote duplicate `Content-Length` headers via dict comprehension instead of rejecting conflicting values (`400`), and could attempt a second `http.response.start` if a response had already started.
11. **Documentation, CI & Frontend Test Drift (`README.md`, `.github/workflows/ci.yml`, `frontend/`, `docs/innodata/*.md`):** Obsolete AutoDev-Guardian docs claimed `54 tests` / `AdminPass123!` / silent fallback; `.github/workflows/ci.yml` tested only offline SQLite without PostgreSQL, Phases 1–3 tests, or SAST; `frontend` `"test"` was a stubbed `exit 0`; and 9 docs in `docs/innodata/` contained machine-local `file:///C:/Users/...` links.

---

## 2. Phase-by-Phase Verification Summary

| Phase | Subsystem Audited | Root Causes Fixed | Verification Evidence |
|---|---|---|---|
| **Phase 1** | Config, Dotenv, Redaction, Allowlist, PathManager, Logging | Thread-safe `_InMemoryEnvSettingsSource`, per-app `Settings` injection, `_validate_relative_segment` reserved device checks | `test_phase1_foundation.py` (`14/14`), `test_phase1_3_audit.py` concurrent & security edge tests |
| **Phase 2** | Engine/Session, 16+3 Models, Alembic, `PipelineState`, `ArtifactStore`, Migration | `DatabaseManager`, fail-closed `ArtifactStore` auth, compensating orphan-blob cleanup, digest lock on delete, least-privilege & idempotent `legacy_migration.py`, 0-drift Alembic schema | `test_phase2_persistence.py` (`8/8` incl. live PG16), `alembic check` (`No new upgrade operations detected`), `test_phase1_3_audit.py` |
| **Phase 3** | JWT, Argon2id, Registration, Rate Limiting, RBAC, IDOR, Bootstrap, Audit, Body Limit | Shared `core/rate_limit.py`, `require_exp: True` & `type=="access"` JWT checks, single-session `get_current_user`, `409` on concurrent `IntegrityError`, `pg_advisory_xact_lock` bootstrap, hardened `RequestBodySizeLimitMiddleware`, route inventory check | `test_phase3_security.py` (`6/6`), `test_phase1_3_audit.py` (incl. live PG16 concurrent bootstrap & restart lifecycle) |
| **Repo & UI** | `README.md`, `.github/workflows/ci.yml`, `frontend`, `docs/innodata` | Updated `README.md` & `.github/workflows/ci.yml`, Vitest v2 + `@testing-library/react` unit tests (`6/6`), relative doc links (`0` `file:///` links remaining), Bandit SAST (`0` Med/High) | `frontend`: `6/6` Vitest tests, Vite build `639` modules; Bandit (`6,335` LOC, `0` Med/High); JSON validation |

---

## 3. External Environment & Sandbox Classifications

| Item | Classification | Observation |
|---|---|---|
| `test_api.py::test_real_pypi_fetch` | **External Network Sandbox Restriction** | Blocked inside agent sandbox (no outbound internet to `pypi.org`). Deselected in offline sandbox run (`60 passed, 1 deselected`). |
| Docker Desktop / PostgreSQL `16-alpine` & Vitest `EPERM` on `..\Downloads\package.json` | **Sandbox ACL Boundary** | Named pipe `\\.\pipe\docker_engine`, `localhost:55432`, and parent directory stat (`Downloads\package.json` during Vitest's `isPackageExists` walk) require running outside the sandbox (`BypassSandbox: true`). Outside the sandbox ACL, `alembic check`, PostgreSQL integration tests (`2/2`), and `npm test` (`6/6`) all exit `0`. |
| `harbor==0.25.0` CLI / Phase 4+ Pipeline Execution | **Out of Scope / Future Phases** | Per audit boundary, Phase 4+ pipeline generation was not started; Harbor compatibility remains verified as documented in [`HARBOR_025_COMPATIBILITY.md`](./HARBOR_025_COMPATIBILITY.md). |

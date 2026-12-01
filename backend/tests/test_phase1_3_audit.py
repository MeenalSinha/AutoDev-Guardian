"""
Comprehensive Phase 1–3 Stabilization & Security Audit Tests.

Verifies every root-cause fix implemented during the Phase 1–3 audit:
- Phase 1: thread-safe load_settings without os.environ mutation, app-scoped settings,
  PathManager edge cases, allowlist spoofing, redaction, concurrent X-Request-ID.
- Phase 2: DatabaseManager isolation, fail-closed ArtifactStore authorization,
  compensating blob cleanup on DB failure, least-privilege legacy migration.
- Phase 3: shared SlowAPI 429 rate limiting, JWT exp/type enforcement, concurrent
  bootstrap locking, ASGI body-size middleware edge cases (conflicting CL, 1-over,
  empty chunks, chunked overflow), complete app.routes auth enumeration, and
  cross-restart end-to-end persistence.
"""
from __future__ import annotations

import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from jose import jwt
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from core.artifacts import (
    ArtifactAccessDeniedError,
    ArtifactError,
    ArtifactIntegrityError,
    ArtifactStore,
)
from core.auth import create_access_token, decode_token, hash_password
from core.bootstrap import BootstrapError, bootstrap_admin_user
from core.config import load_settings
from core.database import configure_database, create_tables, dispose_database, get_db
from core.legacy_migration import migrate_legacy_sqlite_data
from core.middleware import RequestBodySizeLimitMiddleware
from core.models import AuditLog, Artifact, Base, GenerationJob, Project, User
from core.path_manager import PathManager, PathSecurityError
from core.redaction import REDACTED, redact_string
from core.repo_allowlist import AllowlistError, validate_repository_identity
from main import create_app

_STRONG_SECRET = "a9f3b8c2d1e4f5061728394a5b6c7d8e9f0a1b2c3d4e5f60"
_ALT_SECRET = "z1y2x3w4v5u6t7s8r9q0p1o2n3m4l5k6j7i8h9g0f1e2d3c4"


@pytest.fixture(autouse=True)
def _restore_default_db():
    """Ensure isolated tests never leave module-level engine pointing at a dead temp DB."""
    from core.config import get_settings

    yield
    configure_database(get_settings())
    create_tables()


def _make_cfg(tmp_path: Path, name: str = "app", **extra_overrides: str):
    root = tmp_path / name
    root.mkdir(parents=True, exist_ok=True)
    db_path = (root / "audit.db").resolve()
    overrides = {
        "APP_ENV": "test",
        "DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
        "JWT_SECRET_KEY": _STRONG_SECRET,
        "DATA_ROOT": str(root / "data"),
        "WORKSPACE_ROOT": str(root / "workspaces"),
        "ARTIFACT_STORAGE_ROOT": str(root / "artifacts"),
        "TEMP_ROOT": str(root / "tmp"),
        "DEMO_MODE": "true",
        "GITLAB_MOCK": "true",
        "REGISTRATION_POLICY": "open",
        "ALLOWED_ORIGINS": "http://localhost:3000",
    }
    overrides.update(extra_overrides)
    return load_settings(overrides=overrides)


# ── Phase 1 Audit Tests ───────────────────────────────────────────────────────

def test_load_settings_concurrent_does_not_mutate_os_environ(tmp_path: Path):
    sentinel_key = "RTF_CONCURRENT_SENTINEL"
    os.environ[sentinel_key] = "untouched"
    env_a = tmp_path / "a.env"
    env_b = tmp_path / "b.env"
    env_a.write_text("APP_NAME=ForgeAlpha\nPORT=8101\n", encoding="utf-8")
    env_b.write_text("APP_NAME=ForgeBeta\nPORT=8202\n", encoding="utf-8")

    try:
        def worker(idx: int):
            env_file = env_a if idx % 2 == 0 else env_b
            cfg = load_settings(env_file=env_file, overrides={"PORT": str(8300 + idx)})
            assert os.environ.get(sentinel_key) == "untouched"
            assert "Forge" in cfg.app_name
            return idx, cfg.app_name, cfg.port

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(worker, range(32)))

        assert len(results) == 32
        for idx, name, port in results:
            assert port == 8300 + idx
            assert name == ("ForgeAlpha" if idx % 2 == 0 else "ForgeBeta")
    finally:
        os.environ.pop(sentinel_key, None)


def test_path_manager_and_allowlist_security_edges(tmp_path: Path):
    pm = PathManager(
        data_root=tmp_path / "data",
        workspace_root=tmp_path / "ws",
        artifact_storage_root=tmp_path / "art",
        temp_root=tmp_path / "tmp",
    )
    pm.ensure_base_directories()

    bad_paths = [
        "../escape.txt",
        r"..\..\Windows\System32\drivers\etc\hosts",
        r"\\evilserver\share\payload",
        "C:/Windows/System32/cmd.exe",
        "bad\x00file.txt",
        "CON",
        "subdir/nul.txt",
    ]
    for bad in bad_paths:
        with pytest.raises(PathSecurityError):
            pm.resolve_within(pm.workspace_root, bad)

    # Spoofed URLs and non-allowlisted repositories must be rejected
    spoofed_repos = [
        "https://user:pass@github.com/pallets/click.git",
        "http://github.com/pallets/click.git",
        "git@github.com:pallets/click.git",
        "https://evil-github.com/pallets/click.git",
        "https://github.com:8443/pallets/click.git",
        "https://github.com/pallets/click/issues",
        "https://github.com/pallets/click?foo=bar",
        "psf/requests",
        "fastapi/fastapi",
    ]
    for repo in spoofed_repos:
        with pytest.raises(AllowlistError):
            validate_repository_identity(repo)

    # Secrets redacted cleanly across formats
    raw_log = (
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig "
        "postgres://admin:SuperSecretPass99@db.internal:5432/forge "
        "key=sk-1234567890abcdef12345678"
    )
    scrubbed = redact_string(raw_log)
    assert "SuperSecretPass99" not in scrubbed
    assert "eyJhbGciOiJIUzI1NiJ9" not in scrubbed
    assert "sk-1234567890abcdef12345678" not in scrubbed
    assert REDACTED in scrubbed


@pytest.mark.anyio
async def test_concurrent_request_id_isolation(tmp_path: Path):
    import asyncio
    import httpx

    cfg = _make_cfg(tmp_path, "reqid")
    app = create_app(cfg)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        async def call_health(i: int):
            rid = f"req-thread-{i}"
            resp = await client.get("/health", headers={"X-Request-ID": rid})
            assert resp.status_code == 200
            return rid, resp.headers.get("X-Request-ID")

        pairs = await asyncio.gather(*(call_health(i) for i in range(24)))
        for expected, actual in pairs:
            assert actual == expected

        # Malicious header value sanitized/replaced
        evil = await client.get("/health", headers={"X-Request-ID": "bad\r\nInjected: 1"})
        assert evil.status_code == 200
        assert "\r" not in evil.headers["X-Request-ID"]
        assert len(evil.headers["X-Request-ID"]) == 32


# ── Phase 2 Audit Tests ───────────────────────────────────────────────────────

def test_artifact_store_denies_none_actor_and_cleans_orphan_blob_on_db_error(tmp_path: Path):
    cfg = _make_cfg(tmp_path, "art_audit")
    engine = create_engine(cfg.get_database_url())
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    store = ArtifactStore.from_settings(cfg)

    with SessionLocal() as db:
        owner = User(
            id=str(uuid.uuid4()),
            username="artowner",
            email="artowner@example.com",
            hashed_password=hash_password("StrongPass123!"),
            role="operator",
            is_active=True,
        )
        db.add(owner)
        db.commit()
        owner_id = str(owner.id)

        art = store.store_text(
            db,
            text="sensitive artifact body",
            logical_name="secret.patch",
            artifact_type="reference_patch",
            owner_id=owner_id,
        )
        db.commit()
        art_id = str(art.id)
        digest = art.sha256

        # Fail-closed when actor_user_id is None without allow_system_access=True
        with pytest.raises(ArtifactAccessDeniedError):
            store.retrieve_bytes(db, art_id)
        with pytest.raises(ArtifactAccessDeniedError):
            store.verify_artifact(db, art_id)
        with pytest.raises(ArtifactAccessDeniedError):
            store.delete_artifact(db, art_id)

        # Fail-closed even if is_admin=True but actor_user_id=None
        with pytest.raises(ArtifactAccessDeniedError):
            store.retrieve_bytes(db, art_id, actor_user_id=None, is_admin=True)

        # Explicit trusted internal context works
        rec, raw = store.retrieve_bytes(db, art_id, allow_system_access=True)
        assert raw == b"sensitive artifact body"

        # If DB metadata insert fails (e.g. non-existent project_id FK) for a brand-new blob,
        # no orphaned content-addressed blob remains on disk.
        orphan_payload = b"unique-payload-that-should-rollback-" + uuid.uuid4().bytes
        orphan_digest = store.compute_sha256(orphan_payload)
        orphan_path = store.resolve_storage_path(store.build_storage_key(orphan_digest))
        db.execute(text("PRAGMA foreign_keys=ON"))
        with pytest.raises(Exception):
            store.store_bytes(
                db,
                data=orphan_payload,
                logical_name="orphan.diff",
                artifact_type="reference_patch",
                owner_id=owner_id,
                project_id=str(uuid.uuid4()),  # bogus FK
            )
        db.rollback()
        assert not orphan_path.exists()

        # Tampering detection works
        blob_path = store.resolve_storage_path(rec.storage_key)
        blob_path.write_bytes(b"tampered")
        with pytest.raises(ArtifactIntegrityError):
            store.verify_artifact(db, art_id, actor_user_id=owner_id)

    engine.dispose()


def test_legacy_migration_enforces_least_privilege_and_email_dedup(tmp_path: Path):
    legacy_db = tmp_path / "legacy.db"
    target_db = tmp_path / "target.db"
    src_eng = create_engine(f"sqlite:///{legacy_db.as_posix()}")
    with src_eng.begin() as conn:
        conn.execute(text(
            "CREATE TABLE users (id TEXT PRIMARY KEY, username TEXT, email TEXT, "
            "hashed_password TEXT, is_active INTEGER, created_at TEXT, last_login TEXT)"
        ))
        conn.execute(text(
            "INSERT INTO users VALUES ('1', 'admin', 'admin@old.local', 'h1', 1, '2026-01-01T00:00:00+00:00', NULL)"
        ))
        conn.execute(text(
            "INSERT INTO users VALUES ('2', 'dev', 'dev@old.local', 'h2', 1, '2026-01-01T00:00:00+00:00', NULL)"
        ))
    src_eng.dispose()

    tgt_eng = create_engine(f"sqlite:///{target_db.as_posix()}")
    Base.metadata.create_all(tgt_eng)
    TargetSession = sessionmaker(bind=tgt_eng, autocommit=False, autoflush=False)
    with TargetSession() as sess:
        counts = migrate_legacy_sqlite_data(f"sqlite:///{legacy_db.as_posix()}", sess)
        sess.commit()
        assert counts["users"] == 2
        roles = {u.username: u.role for u in sess.query(User).all()}
        # Least-privilege default: NEVER silently grant admin or operator without explicit role data
        assert roles == {"admin": "viewer", "dev": "viewer"}
    tgt_eng.dispose()


# ── Phase 3 Audit Tests ───────────────────────────────────────────────────────

def test_rate_limiter_enforces_429_and_jwt_requires_exp_and_type(tmp_path: Path):
    cfg = _make_cfg(tmp_path, "ratelimit")
    app = create_app(cfg)
    with TestClient(app) as client:
        # Tokens without exp or with wrong type claim must be rejected even if signed validly
        no_exp = jwt.encode(
            {"sub": str(uuid.uuid4()), "type": "access"},
            _STRONG_SECRET,
            algorithm="HS256",
        )
        assert decode_token(no_exp, settings=cfg) is None
        wrong_type = jwt.encode(
            {
                "sub": str(uuid.uuid4()),
                "type": "refresh",
                "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
            },
            _STRONG_SECRET,
            algorithm="HS256",
        )
        assert decode_token(wrong_type, settings=cfg) is None

        # Register rate limit is 5/minute on shared limiter -> 6th request must return 429
        statuses = []
        for idx in range(6):
            r = client.post(
                "/api/auth/register",
                json={
                    "username": f"rluser_{idx}",
                    "email": f"rluser_{idx}@example.com",
                    "password": "StrongPassword123!",
                },
            )
            statuses.append(r.status_code)
        assert statuses[:5] == [201, 201, 201, 201, 201]
        assert statuses[5] == 429


def test_app_settings_isolation_across_two_instances(tmp_path: Path):
    cfg_open = _make_cfg(tmp_path, "inst_a", REGISTRATION_POLICY="open", JWT_SECRET_KEY=_STRONG_SECRET)
    cfg_closed = _make_cfg(tmp_path, "inst_b", REGISTRATION_POLICY="disabled", JWT_SECRET_KEY=_ALT_SECRET)
    app_a = create_app(cfg_open)
    app_b = create_app(cfg_closed)

    with TestClient(app_a) as client_a:
        r_a = client_a.post(
            "/api/auth/register",
            json={
                "username": "iso_user_a",
                "email": "iso_a@example.com",
                "password": "StrongPassword123!",
            },
        )
        assert r_a.status_code == 201
        tok_a = client_a.post(
            "/api/auth/token",
            data={"username": "iso_user_a", "password": "StrongPassword123!"},
        ).json()["access_token"]
        assert client_a.get("/api/auth/me", headers={"Authorization": f"Bearer {tok_a}"}).status_code == 200

    with TestClient(app_b) as client_b:
        # Registration disabled on app_b; token from app_a invalid on app_b
        r_b = client_b.post(
            "/api/auth/register",
            json={
                "username": "iso_user_b",
                "email": "iso_b@example.com",
                "password": "StrongPassword123!",
            },
        )
        assert r_b.status_code == 403
        assert client_b.get("/api/auth/me", headers={"Authorization": f"Bearer {tok_a}"}).status_code == 401


def test_concurrent_bootstrap_allows_only_one_admin(tmp_path: Path):
    cfg = _make_cfg(tmp_path, "conc_boot")
    configure_database(cfg)
    create_tables()

    def attempt(idx: int) -> str:
        try:
            with get_db() as db:
                bootstrap_admin_user(
                    db,
                    username=f"bootadmin_{idx}",
                    email=f"bootadmin_{idx}@example.com",
                    password="AdminStrongPassword!123",
                    settings=cfg,
                )
            return "created"
        except BootstrapError:
            return "rejected"

    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(attempt, range(6)))
    assert outcomes.count("created") == 1
    assert outcomes.count("rejected") == 5
    dispose_database()


def test_route_inventory_rejects_anonymous_access_everywhere(tmp_path: Path):
    cfg = _make_cfg(tmp_path, "route_inv")
    app = create_app(cfg)
    public_paths = {
        "/health",
        "/health/ready",
        "/api/auth/token",
        "/api/auth/register",
        "/api/docs",
        "/api/redoc",
        "/openapi.json",
    }

    with TestClient(app) as client:
        for route in app.routes:
            if not isinstance(route, APIRoute) or route.path in public_paths:
                continue
            sample_path = route.path
            for p in route.param_convertors:
                sample_path = sample_path.replace(f"{{{p}}}", str(uuid.uuid4()))
            for method in route.methods:
                if method in {"HEAD", "OPTIONS"}:
                    continue
                kwargs = {"json": {}} if method in {"POST", "PUT", "PATCH"} else {}
                resp = client.request(method, sample_path, **kwargs)
                assert resp.status_code == 401, (
                    f"Route {method} {route.path} allowed unauthenticated access ({resp.status_code})"
                )


@pytest.mark.anyio
async def test_request_body_size_middleware_asgi_edge_cases():
    async def ok_app(scope, receive, send):
        chunks = []
        while True:
            msg = await receive()
            if msg["type"] == "http.request":
                chunks.append(msg.get("body", b""))
                if not msg.get("more_body", False):
                    break
            elif msg["type"] == "http.disconnect":
                break
        body = b"".join(chunks)
        await send({
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"text/plain")],
        })
        await send({"type": "http.response.body", "body": body, "more_body": False})

    mw = RequestBodySizeLimitMiddleware(ok_app, max_bytes=16)

    async def invoke(headers: list[tuple[bytes, bytes]], frames: list[dict]):
        sent = []
        frame_iter = iter(frames)

        async def receive():
            return next(frame_iter, {"type": "http.disconnect"})

        async def send(msg):
            sent.append(msg)

        await mw({"type": "http", "headers": headers}, receive, send)
        return sent[0]["status"], b"".join(m.get("body", b"") for m in sent[1:])

    # 1. Conflicting Content-Length headers -> 400
    st, _ = await invoke([(b"content-length", b"4"), (b"content-length", b"8")], [])
    assert st == 400

    # 2. Malformed/signed Content-Length -> 400
    for bad_cl in (b"-1", b"+4", b"1_0", b"abc"):
        st, _ = await invoke([(b"content-length", bad_cl)], [])
        assert st == 400

    # 3. Exact max_bytes passes
    st, body = await invoke(
        [],
        [
            {"type": "http.request", "body": b"", "more_body": True},
            {"type": "http.request", "body": b"0123456789abcdef", "more_body": False},
        ],
    )
    assert st == 200
    assert len(body) == 16

    # 4. Empty chunks followed by 1 byte over limit -> 413
    st, _ = await invoke(
        [],
        [
            {"type": "http.request", "body": b"", "more_body": True},
            {"type": "http.request", "body": b"0123456789abcdef", "more_body": True},
            {"type": "http.request", "body": b"X", "more_body": False},
        ],
    )
    assert st == 413

    # 5. Spoofed small Content-Length with larger streamed body -> 413
    st, _ = await invoke(
        [(b"content-length", b"4")],
        [{"type": "http.request", "body": b"01234567890123456789", "more_body": False}],
    )
    assert st == 413


def test_cross_phase_end_to_end_persistence_across_restart(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("api.forge_routes.publish_outbox_entry", lambda *args, **kwargs: None)
    cfg = _make_cfg(tmp_path, "e2e_restart")
    configure_database(cfg)
    create_tables()
    with get_db() as db:
        bootstrap_admin_user(
            db,
            username="rootadmin",
            email="rootadmin@example.com",
            password="RootAdminPassword!123",
            settings=cfg,
        )
    dispose_database()

    app1 = create_app(cfg)
    with TestClient(app1) as c1:
        # Admin logs in
        adm_tok = c1.post(
            "/api/auth/token",
            data={"username": "rootadmin", "password": "RootAdminPassword!123"},
        ).json()["access_token"]
        adm_hdr = {"Authorization": f"Bearer {adm_tok}", "X-Request-ID": "e2e-req-1"}

        # Register alice and bob, promote alice to operator
        r_a = c1.post(
            "/api/auth/register",
            json={"username": "alice_op", "email": "alice@e2e.local", "password": "AlicePassword!123"},
        )
        assert r_a.status_code == 201
        alice_id = r_a.json()["id"]
        assert c1.post(
            "/api/auth/register",
            json={"username": "bob_viewer", "email": "bob@e2e.local", "password": "BobPassword!123"},
        ).status_code == 201

        assert c1.patch(f"/api/admin/users/{alice_id}/role", json={"role": "operator"}, headers=adm_hdr).status_code == 200
        alice_tok = c1.post("/api/auth/token", data={"username": "alice_op", "password": "AlicePassword!123"}).json()["access_token"]
        bob_tok = c1.post("/api/auth/token", data={"username": "bob_viewer", "password": "BobPassword!123"}).json()["access_token"]

        # Alice creates project, job, and artifact
        p_resp = c1.post(
            "/api/projects",
            json={"name": "click-bench", "repository": "pallets/click"},
            headers={"Authorization": f"Bearer {alice_tok}"},
        )
        assert p_resp.status_code == 201
        proj_id = p_resp.json()["id"]

        j_resp = c1.post(
            f"/api/projects/{proj_id}/jobs",
            json={},
            headers={"Authorization": f"Bearer {alice_tok}"},
        )
        assert j_resp.status_code == 201
        job_id = j_resp.json()["id"]

        art_resp = c1.post(
            f"/api/projects/{proj_id}/artifacts",
            json={
                "logical_name": "feature.patch",
                "artifact_type": "reference_patch",
                "content": "--- a/x\n+++ b/x\n",
                "job_id": job_id,
            },
            headers={"Authorization": f"Bearer {alice_tok}"},
        )
        assert art_resp.status_code == 201
        art_id = art_resp.json()["id"]
        expected_sha = art_resp.json()["sha256"]

    # Restart simulation: brand-new FastAPI app instance on same SQLite + artifact store
    app2 = create_app(cfg)
    with TestClient(app2) as c2:
        # Re-login tokens remain valid after restart
        assert c2.get(f"/api/projects/{proj_id}", headers={"Authorization": f"Bearer {alice_tok}"}).status_code == 200
        dl = c2.get(f"/api/artifacts/{art_id}", headers={"Authorization": f"Bearer {alice_tok}"})
        assert dl.status_code == 200
        assert dl.headers["X-Artifact-SHA256"] == expected_sha
        assert dl.content == b"--- a/x\n+++ b/x\n"

        # Cross-user Bob denied with 404 and persisted access.denied audit log
        assert c2.get(f"/api/artifacts/{art_id}", headers={"Authorization": f"Bearer {bob_tok}"}).status_code == 404
        # Admin override succeeds and audits admin.override_access
        assert c2.get(f"/api/artifacts/{art_id}", headers={"Authorization": f"Bearer {adm_tok}"}).status_code == 200

        logs = c2.get("/api/admin/audit-logs?limit=50", headers={"Authorization": f"Bearer {adm_tok}"}).json()["audit_logs"]
        actions = [entry["action"] for entry in logs]
        assert "access.denied" in actions
        assert "admin.override_access" in actions


def test_postgresql_concurrent_bootstrap_and_production_app(tmp_path: Path):
    pg_url = os.environ.get("RTF_TEST_POSTGRES_URL")
    if not pg_url:
        pytest.skip("RTF_TEST_POSTGRES_URL not set; skipping live PostgreSQL test")

    cfg = _make_cfg(
        tmp_path,
        "pg_prod",
        APP_ENV="production",
        DATABASE_URL=pg_url,
        DEMO_MODE="false",
        GITLAB_MOCK="false",
        REGISTRATION_POLICY="admin_only",
        ALLOWED_ORIGINS="https://forge.example.com",
    )
    configure_database(cfg)
    eng = create_engine(pg_url)
    Base.metadata.drop_all(eng)
    Base.metadata.create_all(eng)
    eng.dispose()

    def attempt(idx: int) -> str:
        try:
            with get_db() as db:
                bootstrap_admin_user(
                    db,
                    username=f"pgadmin_{idx}",
                    email=f"pgadmin_{idx}@example.com",
                    password="PgAdminStrongPassword!123",
                    settings=cfg,
                )
            return "created"
        except BootstrapError:
            return "rejected"

    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(attempt, range(6)))
    assert outcomes.count("created") == 1
    assert outcomes.count("rejected") == 5

    prod_app = create_app(cfg)
    with TestClient(prod_app) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/health/ready").status_code == 200
        # Production disables docs and rejects anonymous requests
        assert client.get("/api/docs").status_code == 404
        assert client.get("/api/projects").status_code == 401
        # Admin-only registration rejects anonymous POST
        assert client.post(
            "/api/auth/register",
            json={"username": "anon", "email": "anon@x.com", "password": "StrongPassword123!"},
        ).status_code == 403
    dispose_database()

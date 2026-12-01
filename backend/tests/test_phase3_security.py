"""
Phase 3 Security, Authentication, RBAC, Ownership/IDOR, Audit Logging,
and Request Body Size Limit Verification Suite.
"""
from __future__ import annotations

import logging
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from jose import jwt

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from core.auth import create_access_token, create_user, hash_password
from core.bootstrap import BootstrapError, bootstrap_admin_user
from core.config import get_settings, load_settings
from core.database import configure_database, create_tables, get_db
from core.logging_config import setup_logging
from core.models import AuditLog, User
from core.repositories import TaskRepository
from main import create_app


@pytest.fixture()
def sec_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolated app + DB environment for Phase 3 security tests."""
    db_path = tmp_path / "phase3_sec.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    secret = "phase3-test-jwt-secret-key-at-least-32-chars!"
    cfg = load_settings(
        overrides={
            "APP_ENV": "test",
            "DEMO_MODE": "true",
            "GITLAB_MOCK": "true",
            "JWT_SECRET_KEY": secret,
            "JWT_EXPIRE_MINUTES": "60",
            "MAX_REQUEST_SIZE_BYTES": "2048",
            "DATABASE_URL": db_url,
            "DATA_ROOT": str(tmp_path / "data"),
            "LOG_LEVEL": "INFO",
            "LOG_FORMAT": "json",
        }
    )
    import core.auth as auth_mod
    import api.auth_routes as auth_routes_mod
    import core.bootstrap as boot_mod
    import core.artifacts as art_mod
    import core.repo_allowlist as allow_mod

    monkeypatch.setattr(auth_mod, "get_settings", lambda: cfg)
    monkeypatch.setattr(auth_routes_mod, "get_settings", lambda: cfg)
    monkeypatch.setattr(boot_mod, "get_settings", lambda: cfg)
    monkeypatch.setattr(art_mod, "get_settings", lambda: cfg)
    monkeypatch.setattr(allow_mod, "get_settings", lambda: cfg)

    setup_logging(cfg)
    eng = configure_database(cfg)
    create_tables()
    app = create_app(cfg)
    try:
        with TestClient(app) as client:
            yield cfg, client, tmp_path
    finally:
        eng.dispose()
        base_cfg = get_settings()
        configure_database(base_cfg)
        setup_logging(base_cfg)


def _login_headers(client: TestClient, username: str, password: str) -> dict[str, str]:
    resp = client.post(
        "/api/auth/token",
        data={"username": username, "password": password},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


# ── 1. Authentication & Anonymous Rejection ───────────────────────────────────

def test_anonymous_access_rejected_across_operational_endpoints(sec_env):
    _cfg, client, _tmp = sec_env

    # Public endpoints stay minimal and safe
    h = client.get("/health")
    assert h.status_code == 200
    assert set(h.json().keys()) == {"status", "service", "version"}

    ready = client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready", "database": "ok"}

    protected_gets = [
        "/api/auth/me",
        "/api/pipelines",
        "/api/pipeline/does-not-exist",
        "/api/research/sessions",
        "/api/gitlab/mrs",
        "/api/gitlab/pipelines",
        "/api/agents/status",
        "/api/rag/stats",
        "/api/rag/search?query=test",
        "/api/metrics",
        "/api/stats",
        "/api/repositories",
        "/api/projects",
        "/api/admin/users",
        "/api/admin/audit-logs",
    ]
    for path in protected_gets:
        assert client.get(path).status_code == 401, f"Expected 401 on GET {path}"

    protected_posts = [
        ("/api/pipeline/start", {"feature_request": "Add feature endpoint for click"}),
        ("/api/projects", {"name": "p1", "repository": "pallets/click"}),
        ("/api/gitlab/issue", {"title": "t", "description": "d"}),
        ("/api/research/trigger", {"pipeline_id": "abc", "num_iterations": 1}),
    ]
    for path, body in protected_posts:
        assert client.post(path, json=body).status_code == 401, f"Expected 401 on POST {path}"


def test_invalid_expired_and_inactive_user_tokens_rejected(sec_env):
    cfg, client, _tmp = sec_env

    with get_db() as db:
        u = create_user(
            db, "alice_auth", "alice_auth@example.com", "StrongPass123!", role="operator"
        )
        uid = u["id"]

    # Valid login works
    hdrs = _login_headers(client, "alice_auth", "StrongPass123!")
    assert client.get("/api/auth/me", headers=hdrs).status_code == 200

    # Invalid password fails uniformly
    bad_pw = client.post(
        "/api/auth/token",
        data={"username": "alice_auth", "password": "WrongPassword999"},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert bad_pw.status_code == 401
    assert bad_pw.json()["detail"] == "Incorrect username or password"

    # Invalid signature JWT rejected
    bad_jwt = jwt.encode(
        {"sub": uid, "username": "alice_auth", "exp": datetime.now(timezone.utc) + timedelta(minutes=10)},
        "wrong-signing-key-not-the-real-secret-key!",
        algorithm="HS256",
    )
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {bad_jwt}"}).status_code == 401

    # Expired JWT rejected
    expired_jwt = jwt.encode(
        {"sub": uid, "username": "alice_auth", "exp": datetime.now(timezone.utc) - timedelta(minutes=5)},
        cfg.get_jwt_secret(),
        algorithm="HS256",
    )
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {expired_jwt}"}).status_code == 401

    # Deactivated user immediately loses access even with previously valid token
    with get_db() as db:
        user_row = db.get(User, uid)
        assert user_row is not None
        user_row.is_active = False
    assert client.get("/api/auth/me", headers=hdrs).status_code == 401


# ── 2. RBAC & Cross-User Ownership / IDOR Enforcement ─────────────────────────

def test_rbac_roles_and_cross_user_ownership_enforcement(sec_env, monkeypatch):
    _cfg, client, _tmp = sec_env
    monkeypatch.setattr("api.routes.start_pipeline_async", lambda *args, **kwargs: None)
    monkeypatch.setattr("api.forge_routes.publish_outbox_entry", lambda *args, **kwargs: None)

    with get_db() as db:
        admin = bootstrap_admin_user(
            db, username="rootadmin", email="root@example.com", password="AdminStrongPassword123!"
        )
        admin_id = admin.id
        op_a = create_user(db, "op_a", "opa@example.com", "OpAStrong123!", role="operator")
        op_b = create_user(db, "op_b", "opb@example.com", "OpBStrong123!", role="operator")
        viewer = create_user(db, "viewer_u", "viewer@example.com", "ViewerStrong123!", role="viewer")

    admin_hdrs = _login_headers(client, "rootadmin", "AdminStrongPassword123!")
    op_a_hdrs = _login_headers(client, "op_a", "OpAStrong123!")
    op_b_hdrs = _login_headers(client, "op_b", "OpBStrong123!")
    viewer_hdrs = _login_headers(client, "viewer_u", "ViewerStrong123!")

    # Viewer can read allowed metadata, cannot mutate or access admin endpoints
    assert client.get("/api/repositories", headers=viewer_hdrs).status_code == 200
    assert client.get("/api/projects", headers=viewer_hdrs).status_code == 200
    assert client.post(
        "/api/projects",
        json={"name": "viewer-proj", "repository": "pallets/click"},
        headers=viewer_hdrs,
    ).status_code == 403
    assert client.post(
        "/api/pipeline/start",
        json={"feature_request": "Viewer should not start pipelines"},
        headers=viewer_hdrs,
    ).status_code == 403
    assert client.get("/api/admin/users", headers=viewer_hdrs).status_code == 403

    # Operator cannot access admin routes
    assert client.get("/api/admin/users", headers=op_a_hdrs).status_code == 403
    assert client.get("/api/admin/audit-logs", headers=op_a_hdrs).status_code == 403

    # Operator A creates Project, Job, HarborTask, and Artifact
    p_resp = client.post(
        "/api/projects",
        json={"name": "alice-click", "repository": "pallets/click", "description": "Private"},
        headers=op_a_hdrs,
    )
    assert p_resp.status_code == 201
    proj_id = p_resp.json()["id"]

    j_resp = client.post(f"/api/projects/{proj_id}/jobs", json={}, headers=op_a_hdrs)
    assert j_resp.status_code == 201
    job_id = j_resp.json()["id"]

    with get_db() as db:
        task = TaskRepository.create_harbor_task(
            db,
            job_id=job_id,
            task_slug="click-help-json",
            base_commit="cf19179e8e2fd54c601378cec9e0d21bb12b6fb1",
        )
        task_id = task.id

    a_resp = client.post(
        f"/api/projects/{proj_id}/artifacts",
        json={
            "logical_name": "spec.md",
            "artifact_type": "feature_spec",
            "content": "# Secret Spec",
            "job_id": job_id,
        },
        headers=op_a_hdrs,
    )
    assert a_resp.status_code == 201
    art_id = a_resp.json()["id"]

    # Operator A owns these resources and can access them
    assert client.get(f"/api/projects/{proj_id}", headers=op_a_hdrs).status_code == 200
    assert client.get(f"/api/jobs/{job_id}", headers=op_a_hdrs).status_code == 200
    assert client.get(f"/api/jobs/{job_id}/tasks/{task_id}", headers=op_a_hdrs).status_code == 200
    assert client.get(f"/api/artifacts/{art_id}", headers=op_a_hdrs).status_code == 200

    # Operator B CANNOT read/modify/delete Operator A's resources (consistent 404 anti-IDOR)
    assert client.get(f"/api/projects/{proj_id}", headers=op_b_hdrs).status_code == 404
    assert client.patch(
        f"/api/projects/{proj_id}", json={"description": "hijacked"}, headers=op_b_hdrs
    ).status_code == 404
    assert client.delete(f"/api/projects/{proj_id}", headers=op_b_hdrs).status_code == 404
    assert client.post(f"/api/projects/{proj_id}/jobs", json={}, headers=op_b_hdrs).status_code == 404
    assert client.get(f"/api/jobs/{job_id}", headers=op_b_hdrs).status_code == 404
    assert client.get(f"/api/jobs/{job_id}/tasks/{task_id}", headers=op_b_hdrs).status_code == 404
    assert client.get(f"/api/artifacts/{art_id}", headers=op_b_hdrs).status_code == 404
    assert client.delete(f"/api/artifacts/{art_id}", headers=op_b_hdrs).status_code == 404

    # Operator B cannot see Operator A's project in list
    b_list = client.get("/api/projects", headers=op_b_hdrs).json()["projects"]
    assert all(p["id"] != proj_id for p in b_list)

    # Legacy pipeline ownership check too
    pipe_resp = client.post(
        "/api/pipeline/start",
        json={"feature_request": "Operator A private pipeline request"},
        headers=op_a_hdrs,
    )
    assert pipe_resp.status_code == 200
    pid = pipe_resp.json()["pipeline_id"]
    assert client.get(f"/api/pipeline/{pid}", headers=op_b_hdrs).status_code == 404
    assert client.post(f"/api/pipeline/{pid}/cancel", headers=op_b_hdrs).status_code == 404
    assert client.get(f"/api/pipeline/{pid}/export", headers=op_b_hdrs).status_code == 404

    # Admin override works AND creates an audit entry
    assert client.get(f"/api/projects/{proj_id}", headers=admin_hdrs).status_code == 200
    assert client.get(f"/api/artifacts/{art_id}", headers=admin_hdrs).status_code == 200

    # Admin can promote viewer to operator and inspect audit logs
    role_resp = client.patch(
        f"/api/admin/users/{viewer['id']}/role",
        json={"role": "operator"},
        headers=admin_hdrs,
    )
    assert role_resp.status_code == 200
    assert role_resp.json()["role"] == "operator"

    audit_resp = client.get("/api/admin/audit-logs?limit=100", headers=admin_hdrs)
    assert audit_resp.status_code == 200
    actions = {entry["action"] for entry in audit_resp.json()["audit_logs"]}
    assert "admin.bootstrap" in actions
    assert "auth.login.success" in actions
    assert "project.created" in actions
    assert "job.created" in actions
    assert "artifact.created" in actions
    assert "artifact.accessed" in actions
    assert "access.denied" in actions
    assert "rbac.denied" in actions
    assert "admin.override_access" in actions
    assert "admin.role_changed" in actions


# ── 3. Registration Policy & Admin Bootstrap Security ─────────────────────────

def test_registration_policy_and_bootstrap_security(sec_env, capsys):
    cfg, client, _tmp = sec_env

    # Cannot self-assign role on registration
    r_priv = client.post(
        "/api/auth/register",
        json={
            "username": "attacker1",
            "email": "att@example.com",
            "password": "ValidPassword123!",
            "role": "admin",
        },
    )
    assert r_priv.status_code == 422

    # Valid open registration creates viewer only
    r_ok = client.post(
        "/api/auth/register",
        json={
            "username": "publicuser1",
            "email": "pub1@example.com",
            "password": "ValidPassword123!",
        },
    )
    assert r_ok.status_code == 201
    assert r_ok.json()["role"] == "viewer"
    assert "hashed_password" not in r_ok.json()

    # Disabled registration policy rejects public signup
    cfg.registration_policy = "disabled"
    r_disabled = client.post(
        "/api/auth/register",
        json={
            "username": "publicuser2",
            "email": "pub2@example.com",
            "password": "ValidPassword123!",
        },
    )
    assert r_disabled.status_code == 403
    cfg.registration_policy = "open"

    # Bootstrap admin works once and rejects duplicate admin bootstrap; password never logged
    secret_pw = "UniqueBootstrapSecret987!"
    with get_db() as db:
        admin = bootstrap_admin_user(
            db, username="bootadmin", email="boot@example.com", password=secret_pw, settings=cfg
        )
        assert admin.role == "admin"

    with pytest.raises(BootstrapError, match="already exists"):
        with get_db() as db:
            bootstrap_admin_user(
                db, username="bootadmin2", email="boot2@example.com", password="AnotherSecret987!", settings=cfg
            )

    captured = capsys.readouterr()
    assert secret_pw not in captured.out
    assert secret_pw not in captured.err


# ── 4. Request Body Size Limit (Content-Length & Chunked Bodies) ──────────────

def test_request_body_size_limits_content_length_and_chunked(sec_env):
    _cfg, client, _tmp = sec_env

    with get_db() as db:
        create_user(db, "size_op", "size@example.com", "SizeOpPass123!", role="operator")
    hdrs = _login_headers(client, "size_op", "SizeOpPass123!")

    # Configured limit in sec_env is 2048 bytes
    oversized_payload = {"feature_request": "A" * 4096}
    r_cl = client.post("/api/pipeline/start", json=oversized_payload, headers=hdrs)
    assert r_cl.status_code == 413

    # Malformed Content-Length rejected
    r_bad_cl = client.post(
        "/api/pipeline/start",
        content=b"{}",
        headers={**hdrs, "Content-Length": "not-an-int", "Content-Type": "application/json"},
    )
    assert r_bad_cl.status_code == 400

    # Chunked streaming request WITHOUT Content-Length exceeding 2048 bytes -> 413
    def _chunk_stream():
        yield b'{"feature_request": "'
        for _ in range(10):
            yield b"X" * 300
        yield b'"}'

    r_chunked = client.post(
        "/api/pipeline/start",
        content=_chunk_stream(),
        headers={**hdrs, "Content-Type": "application/json"},
    )
    assert r_chunked.status_code == 413


# ── 5. Audit Log Secret Redaction & Restart Persistence Flow ──────────────────

def test_audit_secret_redaction_and_restart_persistence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "restart_flow.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    secret = "restart-flow-jwt-secret-key-at-least-32-chars!"
    cfg = load_settings(
        overrides={
            "APP_ENV": "test",
            "DEMO_MODE": "true",
            "GITLAB_MOCK": "true",
            "JWT_SECRET_KEY": secret,
            "DATABASE_URL": db_url,
            "DATA_ROOT": str(tmp_path / "data"),
            "LOG_LEVEL": "INFO",
            "LOG_FORMAT": "json",
        }
    )
    import core.auth as auth_mod
    import api.auth_routes as auth_routes_mod
    import core.bootstrap as boot_mod
    import core.artifacts as art_mod
    import core.repo_allowlist as allow_mod

    monkeypatch.setattr(auth_mod, "get_settings", lambda: cfg)
    monkeypatch.setattr(auth_routes_mod, "get_settings", lambda: cfg)
    monkeypatch.setattr(boot_mod, "get_settings", lambda: cfg)
    monkeypatch.setattr(art_mod, "get_settings", lambda: cfg)
    monkeypatch.setattr(allow_mod, "get_settings", lambda: cfg)

    setup_logging(cfg)
    eng = configure_database(cfg)
    create_tables()

    try:
        app1 = create_app(cfg)
        with TestClient(app1) as c1:
            with get_db() as db:
                bootstrap_admin_user(
                    db, username="persist_admin", email="pa@example.com", password="PersistAdmin123!", settings=cfg
                )
                create_user(db, "persist_op", "po@example.com", "PersistOp123!", role="operator")

            op_hdrs = _login_headers(c1, "persist_op", "PersistOp123!")
            proj_id = c1.post(
                "/api/projects",
                json={"name": "persist-proj", "repository": "pallets/click"},
                headers=op_hdrs,
            ).json()["id"]
            art = c1.post(
                f"/api/projects/{proj_id}/artifacts",
                json={
                    "logical_name": "patch.diff",
                    "artifact_type": "reference_patch",
                    "content": "diff --git a/x.py b/x.py\n+return 1\n",
                },
                headers=op_hdrs,
            ).json()
            art_id = art["id"]
            art_sha = art["sha256"]

            # Audit log never leaks secrets passed into details
            with get_db() as db:
                from core.audit import AuditService

                AuditService.record(
                    db,
                    action="config.checked",
                    resource_type="system",
                    details={"api_key": "sk-super-secret-value-123456", "token": "Bearer abcdef123456"},
                )

        # Simulate full application restart (new engine + new FastAPI app)
        configure_database(cfg)
        app2 = create_app(cfg)
        with TestClient(app2) as c2:
            op_hdrs2 = _login_headers(c2, "persist_op", "PersistOp123!")
            dl = c2.get(f"/api/artifacts/{art_id}", headers=op_hdrs2)
            assert dl.status_code == 200
            assert dl.headers["X-Artifact-SHA256"] == art_sha
            assert b"+return 1" in dl.content

            admin_hdrs2 = _login_headers(c2, "persist_admin", "PersistAdmin123!")
            logs = c2.get("/api/admin/audit-logs", headers=admin_hdrs2).json()["audit_logs"]
            serialized = str(logs)
            assert "sk-super-secret-value-123456" not in serialized
            assert "abcdef123456" not in serialized
            assert "PersistAdmin123!" not in serialized
    finally:
        configure_database(get_settings())
        setup_logging(get_settings())

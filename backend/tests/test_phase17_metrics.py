"""Tests for Phase 17 Prometheus /metrics scrape, auth gating & low-cardinality labels."""
from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.auth import create_access_token, create_user
from core.config import load_settings, reset_settings_cache
from core.database import configure_database, create_tables, dispose_database, get_db
from main import create_app


def test_metrics_prometheus_scrape_cardinality_and_auth(tmp_path: Path) -> None:
    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{(tmp_path / 'p17_met.db').as_posix()}",
            "data_root": (tmp_path / "data").as_posix(),
            "jwt_secret_key": "p17-met-jwt-secret-key-at-least-32chars!",
            "metrics_enabled": True,
            "metrics_auth_required": False,
        }
    )
    configure_database(cfg)
    create_tables()
    app = create_app(cfg)
    try:
        sample_uuid = "11111111-2222-3333-4444-555555555555"
        with TestClient(app) as client:
            client.get("/health/live")
            client.get(f"/api/jobs/{sample_uuid}")  # unauth 401 on UUID path -> normalized!
            r = client.get("/metrics")
            assert r.status_code == 200
            body = r.text
            assert "repotask_http_requests_total" in body
            assert "repotask_http_request_duration_seconds" in body
            # Low-cardinality guarantee: raw UUIDs MUST NOT appear in Prometheus label values
            assert sample_uuid not in body
    finally:
        dispose_database()
        reset_settings_cache()

    # Auth enforcement when metrics_auth_required=True
    cfg_auth = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{(tmp_path / 'p17_met2.db').as_posix()}",
            "data_root": (tmp_path / "data2").as_posix(),
            "jwt_secret_key": "p17-met2-jwt-secret-key-at-least-32chars",
            "metrics_enabled": True,
            "metrics_auth_required": True,
        }
    )
    configure_database(cfg_auth)
    create_tables()
    app2 = create_app(cfg_auth)
    try:
        with get_db() as db:
            u = create_user(db, "met_u", "metu@example.com", "Str0ngPassw0rd!2026", role="viewer", settings=cfg_auth)
            tok = create_access_token(u["id"], u["username"], u["role"], settings=cfg_auth)
        with TestClient(app2) as client2:
            assert client2.get("/metrics").status_code == 401
            assert client2.get("/metrics", headers={"Authorization": f"Bearer {tok}"}).status_code == 200
    finally:
        dispose_database()
        reset_settings_cache()

    # Disabled toggle -> 404
    cfg_off = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{(tmp_path / 'p17_met3.db').as_posix()}",
            "data_root": (tmp_path / "data3").as_posix(),
            "jwt_secret_key": "p17-met3-jwt-secret-key-at-least-32chars",
            "metrics_enabled": False,
        }
    )
    configure_database(cfg_off)
    create_tables()
    app3 = create_app(cfg_off)
    try:
        with TestClient(app3) as client3:
            assert client3.get("/metrics").status_code == 404
    finally:
        dispose_database()
        reset_settings_cache()

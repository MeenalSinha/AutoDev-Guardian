"""Tests for Phase 17 liveness, readiness, infrastructure health & Docker-socket isolation."""
from __future__ import annotations

import ast
import sys
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.auth import create_access_token, create_user
from core.config import load_settings, reset_settings_cache
from core.database import configure_database, create_tables, dispose_database, get_db
from main import create_app


def test_health_endpoints_classifications_and_no_docker_import_in_api(tmp_path: Path) -> None:
    # FastAPI API modules MUST never import docker SDK or touch Docker socket directly
    api_dir = BACKEND_ROOT / "api"
    for py_file in api_dir.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name != "docker", f"{py_file} illegally imports docker"
            elif isinstance(node, ast.ImportFrom):
                assert node.module != "docker", f"{py_file} illegally imports docker"

    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{(tmp_path / 'p17_health.db').as_posix()}",
            "data_root": (tmp_path / "data").as_posix(),
            "jwt_secret_key": "p17-hlth-jwt-secret-key-at-least-32chars!",
            "redis_url": "redis://127.0.0.1:63997/0",
        }
    )
    configure_database(cfg)
    create_tables()
    app = create_app(cfg)
    try:
        with get_db() as db:
            op = create_user(db, "hlth_op", "hop@example.com", "Str0ngPassw0rd!2026", role="operator", settings=cfg)
            vw = create_user(db, "hlth_vw", "hvw@example.com", "Str0ngPassw0rd!2026", role="viewer", settings=cfg)
            op_tok = create_access_token(op["id"], op["username"], op["role"], settings=cfg)
            vw_tok = create_access_token(vw["id"], vw["username"], vw["role"], settings=cfg)

        with TestClient(app) as client:
            assert client.get("/health").status_code == 200
            assert client.get("/health/live").json()["status"] == "ok"
            assert client.get("/health/ready").json()["status"] == "ready"

            # Anonymous & viewer rejected on /health/infrastructure
            assert client.get("/health/infrastructure").status_code == 401
            assert (
                client.get(
                    "/health/infrastructure", headers={"Authorization": f"Bearer {vw_tok}"}
                ).status_code
                == 403
            )

            # Redis down -> UNHEALTHY without crashing FastAPI
            r_unhealthy = client.get(
                "/health/infrastructure", headers={"Authorization": f"Bearer {op_tok}"}
            )
            assert r_unhealthy.status_code == 200
            data_bad = r_unhealthy.json()
            assert data_bad["status"] == "UNHEALTHY"
            assert data_bad["components"]["database"]["status"] == "HEALTHY"
            assert data_bad["components"]["redis"]["status"] == "UNHEALTHY"
            assert data_bad["components"]["harbor_runner_telemetry"]["status"] == "UNKNOWN"

            # Broker up + 1 worker responding -> DEGRADED/HEALTHY
            with patch(
                "api.health_routes.get_worker_health",
                return_value={"broker_ok": True, "worker_reachable": True, "active_worker_count": 1},
            ):
                r_ok = client.get(
                    "/health/infrastructure", headers={"Authorization": f"Bearer {op_tok}"}
                )
            assert r_ok.status_code == 200
            data_ok = r_ok.json()
            assert data_ok["status"] == "HEALTHY"
            assert data_ok["components"]["celery_worker"]["status"] == "HEALTHY"
    finally:
        dispose_database()
        reset_settings_cache()

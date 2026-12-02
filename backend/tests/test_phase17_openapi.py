"""OpenAPI 3.x contract and route-uniqueness verification tests (Phase 17)."""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.config import load_settings, reset_settings_cache
from main import create_app


def test_openapi_schema_valid_unique_operation_ids_and_all_phase17_routes(tmp_path: Path) -> None:
    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{(tmp_path / 'p17_oa.db').as_posix()}",
            "data_root": (tmp_path / "data").as_posix(),
            "jwt_secret_key": "p17-oa-jwt-secret-key-at-least-32chars!",
        }
    )
    try:
        app = create_app(cfg)
        schema = app.openapi()
        assert schema["openapi"].startswith("3.")
        paths = schema["paths"]

        expected_paths = (
            "/health/live",
            "/health/ready",
            "/health/infrastructure",
            "/metrics",
            "/api/repositories/{owner}/{repo}/acquire",
            "/api/repositories/{owner}/{repo}/snapshots",
            "/api/jobs",
            "/api/jobs/{job_id}/quality-reports",
            "/api/jobs/{job_id}/diversity-report",
            "/api/jobs/{job_id}/evidence/export",
            "/api/jobs/{job_id}/evidence",
            "/api/jobs/{job_id}/evidence/{bundle_id}/download",
            "/api/jobs/{job_id}/harbor-tasks/{task_id}/validate",
            "/api/jobs/{job_id}/harbor-tasks/{task_id}/mutation-report",
            "/api/jobs/{job_id}/harbor-tasks/{task_id}/package/download",
            "/api/jobs/{job_id}/events",
        )
        for p in expected_paths:
            assert p in paths, f"Missing expected Phase 17 route in OpenAPI: {p}"

        # Assert zero duplicate operationIds across all routes & methods
        op_ids: list[str] = []
        for path_item in paths.values():
            for method, meta in path_item.items():
                if isinstance(meta, dict) and "operationId" in meta:
                    op_ids.append(meta["operationId"])
        assert len(op_ids) == len(set(op_ids)), "Duplicate FastAPI OpenAPI operationIds detected!"
    finally:
        reset_settings_cache()

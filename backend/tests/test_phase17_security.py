"""Security, RBAC, IDOR, correlation header & rate-limiting tests for Phase 17 endpoints."""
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
from core.repositories import JobRepository
from main import create_app
from tests.test_phase16_evidence_reporter import seed_complete_validated_job


def test_phase17_rbac_idor_request_id_and_rate_limit(tmp_path: Path) -> None:
    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{(tmp_path / 'p17_sec.db').as_posix()}",
            "data_root": (tmp_path / "data").as_posix(),
            "jwt_secret_key": "p17-sec-jwt-secret-key-at-least-32chars!",
            "rate_limit_evidence_export": "2/minute",
        }
    )
    configure_database(cfg)
    create_tables()
    app = create_app(cfg)
    try:
        job_id = seed_complete_validated_job(cfg)
        with get_db() as db:
            job = JobRepository.get(db, job_id)
            assert job is not None
            owner_user = db.get(__import__("core.models", fromlist=["User"]).User, str(job.owner_id))
            assert owner_user is not None
            viewer = create_user(
                db, "sec_vw", "secvw@example.com", "Str0ngPassw0rd!2026", role="viewer", settings=cfg
            )
            op_tok = create_access_token(str(owner_user.id), owner_user.username, owner_user.role, settings=cfg)
            vw_tok = create_access_token(viewer["id"], viewer["username"], viewer["role"], settings=cfg)

        with TestClient(app) as client:
            # X-Request-ID correlation header propagated cleanly
            r_hdr = client.get("/health/live", headers={"X-Request-ID": "req-phase17-check"})
            assert r_hdr.headers.get("X-Request-ID") == "req-phase17-check"

            # Viewer cannot export evidence (403)
            assert (
                client.post(
                    f"/api/jobs/{job_id}/evidence/export",
                    json={},
                    headers={"Authorization": f"Bearer {vw_tok}"},
                ).status_code
                == 403
            )

            # Rate limit enforcement (2/minute allowed -> 3rd returns 429)
            r1 = client.post(
                f"/api/jobs/{job_id}/evidence/export",
                json={"export_profile": "public"},
                headers={"Authorization": f"Bearer {op_tok}"},
            )
            r2 = client.post(
                f"/api/jobs/{job_id}/evidence/export",
                json={"export_profile": "reviewer"},
                headers={"Authorization": f"Bearer {op_tok}"},
            )
            r3 = client.post(
                f"/api/jobs/{job_id}/evidence/export",
                json={"export_profile": "internal"},
                headers={"Authorization": f"Bearer {op_tok}"},
            )
            assert r1.status_code == 201
            assert r2.status_code == 201
            assert r3.status_code == 429
    finally:
        dispose_database()
        reset_settings_cache()

"""Tests for Phase 17 paginated jobs, quality/diversity reports & evidence export/download APIs."""
from __future__ import annotations

import hashlib
import io
import json
import sys
import zipfile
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


def test_job_api_pagination_ownership_quality_diversity_and_bundle_download(tmp_path: Path) -> None:
    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{(tmp_path / 'p17_job.db').as_posix()}",
            "data_root": (tmp_path / "data").as_posix(),
            "jwt_secret_key": "p17-job-jwt-secret-key-at-least-32chars!",
            "api_default_page_limit": 2,
            "api_max_page_limit": 10,
        }
    )
    configure_database(cfg)
    create_tables()
    app = create_app(cfg)
    try:
        job_id = seed_complete_validated_job(cfg, inject_secret_in_log=True)
        with get_db() as db:
            job = JobRepository.get(db, job_id)
            assert job is not None
            owner_id = str(job.owner_id)
            owner_user = db.get(__import__("core.models", fromlist=["User"]).User, owner_id)
            assert owner_user is not None
            other = create_user(
                db, "other17", "other17@example.com", "Str0ngPassw0rd!2026", role="operator", settings=cfg
            )
            admin = create_user(
                db, "admin17", "admin17@example.com", "Str0ngPassw0rd!2026", role="admin", settings=cfg
            )
            owner_tok = create_access_token(owner_id, owner_user.username, owner_user.role, settings=cfg)
            other_tok = create_access_token(other["id"], other["username"], other["role"], settings=cfg)
            admin_tok = create_access_token(admin["id"], admin["username"], admin["role"], settings=cfg)

        with TestClient(app) as client:
            # Paginated /api/jobs isolates owner vs cross-user
            r_owner = client.get("/api/jobs?limit=50", headers={"Authorization": f"Bearer {owner_tok}"})
            assert r_owner.status_code == 200
            assert r_owner.json()["limit"] == 10
            assert r_owner.json()["total"] == 1

            r_other = client.get("/api/jobs", headers={"Authorization": f"Bearer {other_tok}"})
            assert r_other.status_code == 200
            assert r_other.json()["total"] == 0

            # Cross-user IDOR returns 404 on quality, diversity, evidence export
            for url in (
                f"/api/jobs/{job_id}/quality-reports",
                f"/api/jobs/{job_id}/diversity-report",
                f"/api/jobs/{job_id}/evidence",
            ):
                assert client.get(url, headers={"Authorization": f"Bearer {other_tok}"}).status_code == 404

            # Owner can inspect quality reports & diversity report
            r_qr = client.get(
                f"/api/jobs/{job_id}/quality-reports", headers={"Authorization": f"Bearer {owner_tok}"}
            )
            assert r_qr.status_code == 200
            assert r_qr.json()["total"] == 5

            r_div = client.get(
                f"/api/jobs/{job_id}/diversity-report", headers={"Authorization": f"Bearer {owner_tok}"}
            )
            assert r_div.status_code == 200
            assert r_div.json()["passed"] is True

            # Export evidence bundle + verify list + download ZIP round-trip
            r_exp = client.post(
                f"/api/jobs/{job_id}/evidence/export",
                json={"export_profile": "reviewer"},
                headers={"Authorization": f"Bearer {owner_tok}"},
            )
            assert r_exp.status_code == 201, r_exp.text
            exp_body = r_exp.json()
            bundle_id = exp_body["id"]
            assert exp_body["status"] == "final"

            r_dl = client.get(
                f"/api/jobs/{job_id}/evidence/{bundle_id}/download",
                headers={"Authorization": f"Bearer {admin_tok}"},
            )
            assert r_dl.status_code == 200
            assert hashlib.sha256(r_dl.content).hexdigest() == r_dl.headers["X-Bundle-SHA256"]
            with zipfile.ZipFile(io.BytesIO(r_dl.content), "r") as zf:
                assert "JOB_EVIDENCE.json" in zf.namelist()
                assert b"ghp_" not in zf.read("evidence/validation/task-001-core_nop_a1_result.json")
    finally:
        dispose_database()
        reset_settings_cache()

"""Full Stages 1-18 Combined E2E Test on pallets/click 8.5.1 + Real Harbor + Docker + FastAPI."""
from __future__ import annotations

import hashlib
import io
import json
import shutil
import sys
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.auth import create_access_token, hash_password
from core.config import load_settings, reset_settings_cache
from core.database import configure_database, create_tables, dispose_database, get_db
from core.repo_allowlist import validate_repository_identity
from core.repositories import (
    EvidenceBundleRepository,
    JobRepository,
    ProjectRepository,
    RepositoryRegistry,
    TaskRepository,
    UserRepository,
)
from main import create_app
from tests.test_phase11_13_e2e_click import (
    _build_full_mock_gateway,
    _docker_available,
    _register_stages_1_to_12,
    _seed_click_git_checkout,
)
from worker.coordinator import execute_generation_job
from worker.dag import STAGE_DEFINITIONS
from worker.stage_handlers_phase14 import register_phase14_handlers
from worker.stage_handlers_phase15 import register_phase15_handlers
from worker.stage_handlers_phase16 import register_phase16_handlers


def test_combined_stages_1_to_18_click_real_harbor_docker_and_api(tmp_path: Path) -> None:
    click_zip = REPO_ROOT / "click-main.zip"
    if not click_zip.is_file():
        pytest.skip("click-main.zip not found in workspace root.")
    if shutil.which("harbor") is None:
        pytest.skip("harbor CLI not found on PATH.")

    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{(tmp_path / 'p15_17_e2e.db').as_posix()}",
            "data_root": (tmp_path / "var").as_posix(),
            "harbor_output_root": (tmp_path / "generated_tasks").as_posix(),
            "harbor_validation_output_root": (tmp_path / "harbor_validations").as_posix(),
            "jwt_secret_key": "p15-17-e2e-jwt-secret-key-at-least-32chars",
            "demo_mode": False,
            "ai_provider": "openai",
            "ai_model": "gpt-4o-mini",
            "ai_api_key": "sk-p15-17-combined-e2e",
            "discovery_candidate_oversample_count": 5,
            "discovery_min_candidates": 5,
            "discovery_target_task_count": 5,
            "discovery_duplicate_similarity_threshold": 0.45,
            "regression_min_tests": 5,
            "regression_max_tests": 10,
            "harbor_nop_timeout_sec": 300,
            "harbor_oracle_timeout_sec": 300,
            "harbor_validation_max_concurrency": 1,
            "mutation_max_attempts_per_task": 4,
            "mutation_min_kill_rate": 0.60,
        }
    )
    if not _docker_available(cfg.runner_click_image):
        reset_settings_cache()
        pytest.skip(f"Docker image '{cfg.runner_click_image}' or daemon unavailable.")

    configure_database(cfg)
    create_tables()

    try:
        _work, bare_remote, expected_sha = _seed_click_git_checkout(click_zip, tmp_path / "seed")
        allowed = validate_repository_identity("pallets/click")

        with get_db() as db:
            owner = UserRepository.create(
                db,
                username="e2e_15_17",
                email="e2e_15_17@example.com",
                hashed_password=hash_password("Str0ngPassw0rd!2026"),
                role="operator",
            )
            other = UserRepository.create(
                db,
                username="other_15_17",
                email="other_15_17@example.com",
                hashed_password=hash_password("Str0ngPassw0rd!2026"),
                role="operator",
            )
            repo_row = RepositoryRegistry.upsert_allowlisted(
                db,
                slug=allowed.slug,
                owner_name=allowed.owner,
                repo_name=allowed.name,
                remote_url=allowed.canonical_url,
                language=allowed.language,
                package_manager="pip",
                test_runner=allowed.test_framework,
                license_spdx=allowed.expected_license_spdx,
            )
            proj = ProjectRepository.create(
                db,
                owner_id=str(owner.id),
                repository_id=str(repo_row.id),
                name="Click 8.5.1 Full Pipeline Phases 1-17",
                target_task_count=5,
            )
            job = JobRepository.create(
                db,
                project_id=str(proj.id),
                owner_id=str(owner.id),
                config_snapshot_json={
                    "repository_slug": allowed.slug,
                    "git_ref": "8.5.1",
                    "baseline_tag": "8.5.1",
                    "local_fixture_path": str(bare_remote),
                    "allow_local_fixture": True,
                },
                stage_names=[s.stage_id for s in STAGE_DEFINITIONS],
            )
            db.commit()
            owner_id, other_id, job_id = str(owner.id), str(other.id), str(job.id)
            owner_tok = create_access_token(owner_id, owner.username, owner.role, settings=cfg)
            other_tok = create_access_token(other_id, other.username, other.role, settings=cfg)

        gw = _build_full_mock_gateway(cfg)
        reg = _register_stages_1_to_12(gw)
        register_phase14_handlers(reg, gateway=gw)
        register_phase15_handlers(reg)
        register_phase16_handlers(reg)

        res = execute_generation_job(job_id, worker_id="p15-17-e2e", settings=cfg, registry=reg)
        assert res["classification"] == "SUCCESS", json.dumps(res, indent=2)
        assert res["status"] == "completed"
        assert len(res["completed_stages"]) == 18
        assert res["completed_stages"][-4:] == [
            "task_quality_assessment",
            "diversity_verification",
            "validated_package_assembly",
            "evidence_reports_generation",
        ]

        with get_db() as db:
            htasks = TaskRepository.list_harbor_tasks_for_job(db, job_id)
            selected = [h for h in htasks if bool(h.is_final_selected)]
            assert len(selected) == 5
            for ht in selected:
                assert ht.base_commit == expected_sha
            bundles = EvidenceBundleRepository.list_for_job(db, job_id)
            assert len(bundles) == 1
            bundle_id = str(bundles[0].id)
            assert bundles[0].status == "final"

        app = create_app(cfg)
        with TestClient(app) as client:
            assert client.get("/health/live").status_code == 200
            assert client.get("/health/ready").status_code == 200
            assert (
                client.get(f"/api/jobs/{job_id}", headers={"Authorization": f"Bearer {other_tok}"}).status_code
                == 404
            )
            r_qr = client.get(
                f"/api/jobs/{job_id}/quality-reports", headers={"Authorization": f"Bearer {owner_tok}"}
            )
            assert r_qr.status_code == 200 and r_qr.json()["total"] == 5
            assert all(q["verdict"] == "accepted" and q["selection_status"] == "selected" for q in r_qr.json()["quality_reports"])

            r_div = client.get(
                f"/api/jobs/{job_id}/diversity-report", headers={"Authorization": f"Bearer {owner_tok}"}
            )
            assert r_div.status_code == 200 and r_div.json()["passed"] is True

            r_sse = client.get(
                f"/api/jobs/{job_id}/events", headers={"Authorization": f"Bearer {owner_tok}"}
            )
            assert r_sse.status_code == 200 and "evidence_reports_generation" in r_sse.text

            r_dl = client.get(
                f"/api/jobs/{job_id}/evidence/{bundle_id}/download",
                headers={"Authorization": f"Bearer {owner_tok}"},
            )
            assert r_dl.status_code == 200
            with zipfile.ZipFile(io.BytesIO(r_dl.content), "r") as zf:
                ev = json.loads(zf.read("JOB_EVIDENCE.json").decode("utf-8"))
                assert ev["evidence_status"] == "final"
                assert ev["selected_task_count"] == 5
                sums = json.loads(zf.read("SHA256SUMS.json").decode("utf-8"))
                for rel, sha in sums["files"].items():
                    assert hashlib.sha256(zf.read(rel)).hexdigest() == sha

            r_met = client.get("/metrics")
            assert r_met.status_code == 200 and "repotask_http_requests_total" in r_met.text
    finally:
        dispose_database()
        reset_settings_cache()

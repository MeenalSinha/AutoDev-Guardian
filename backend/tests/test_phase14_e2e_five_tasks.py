"""End-to-End 5-Task Real Click 8.5.1 Phase 14 Validation Test (Stages 1-14 -> Stage 15 BLOCKED).

Executes 5 real Harbor 0.25.0 NOP trials + 5 real Harbor 0.25.0 ORACLE trials (10 total)
against genuine Docker containers built from packaged pallets/click 8.5.1 tasks.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import docker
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
    JobRepository,
    ProjectRepository,
    RepositoryRegistry,
    TaskRepository,
    UserRepository,
)
from main import create_app
from services.harbor_container_cleanup import (
    CLEANUP_ALREADY_REMOVED,
    CLEANUP_CLEANED,
    HarborContainerCleanup,
)
from tests.test_phase11_13_e2e_click import (
    _build_full_mock_gateway,
    _docker_available,
    _register_stages_1_to_12,
    _seed_click_git_checkout,
)
from worker.coordinator import execute_generation_job
from worker.dag import STAGE_DEFINITIONS
from worker.stage_handlers_phase14 import register_phase14_handlers


def test_e2e_five_click_tasks_stages_1_to_14_real_harbor(tmp_path: Path) -> None:
    click_zip = REPO_ROOT / "click-main.zip"
    if not click_zip.is_file():
        pytest.skip("click-main.zip not found in workspace root.")
    if shutil.which("harbor") is None:
        pytest.skip("harbor CLI not found on PATH.")

    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{(tmp_path / 'p14_five_e2e.db').as_posix()}",
            "data_root": (tmp_path / "var").as_posix(),
            "harbor_output_root": (tmp_path / "generated_tasks").as_posix(),
            "harbor_validation_output_root": (tmp_path / "harbor_validations").as_posix(),
            "jwt_secret_key": "p14-five-e2e-jwt-secret-key-at-least-32chars!",
            "demo_mode": False,
            "ai_provider": "openai",
            "ai_model": "gpt-4o-mini",
            "ai_api_key": "sk-p14-five-e2e",
            "discovery_candidate_oversample_count": 5,
            "discovery_min_candidates": 5,
            "discovery_target_task_count": 5,
            "discovery_duplicate_similarity_threshold": 0.45,
            "regression_min_tests": 5,
            "regression_max_tests": 10,
            "harbor_nop_timeout_sec": 300,
            "harbor_oracle_timeout_sec": 300,
            "harbor_validation_max_concurrency": 1,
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
                username="e2e_p14",
                email="e2e_p14@example.com",
                hashed_password=hash_password("Pass123456!"),
                role="operator",
            )
            other = UserRepository.create(
                db,
                username="other_p14",
                email="other_p14@example.com",
                hashed_password=hash_password("Pass123456!"),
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
                name="Click 8.5.1 Five-Task Real Harbor Validation",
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

        gw = _build_full_mock_gateway(cfg)
        reg = _register_stages_1_to_12(gw)
        register_phase14_handlers(reg, gateway=gw)

        res = execute_generation_job(job_id, worker_id="p14-five-e2e", settings=cfg, registry=reg)

        # Stages 1-14 complete; Stage 15 (task_quality_assessment) MUST stop as BLOCKED
        assert res["classification"] == "BLOCKED", json.dumps(res, indent=2)
        assert len(res["completed_stages"]) == 14
        assert res["completed_stages"][-2:] == ["nop_validation", "oracle_validation"]

        with get_db() as db:
            stages = {s.stage_name: s for s in JobRepository.list_stages(db, job_id)}
            assert stages["nop_validation"].status == "completed"
            assert stages["oracle_validation"].status == "completed"
            assert stages["task_quality_assessment"].status == "failed"
            assert stages["task_quality_assessment"].failure_classification == "BLOCKED"

            htasks = TaskRepository.list_harbor_tasks_for_job(db, job_id)
            assert len(htasks) >= 5
            latest_by_slug = {}
            for ht in htasks:
                latest_by_slug.setdefault(ht.task_slug, ht)
                assert ht.base_commit == expected_sha
            assert len(latest_by_slug) == 5

            runs = TaskRepository.list_validation_runs_for_job(db, job_id)
            nop_runs = [r for r in runs if r.mode == "nop"]
            oracle_runs = [r for r in runs if r.mode == "oracle"]
            assert len(nop_runs) >= 5
            assert len(oracle_runs) >= 5

            # Every latest packaged task must have passed NOP==0.0 and ORACLE==1.0 cleanly
            for slug, ht in latest_by_slug.items():
                truns = [r for r in runs if str(r.harbor_task_id) == str(ht.id)]
                nop = next(r for r in reversed(truns) if r.mode == "nop")
                oracle = next(r for r in reversed(truns) if r.mode == "oracle")
                assert nop.status == "passed" and nop.reward == 0.0 and nop.exception_type is None
                assert oracle.status == "passed" and oracle.reward == 1.0 and oracle.exception_type is None
                assert nop.cleanup_status in (CLEANUP_CLEANED, CLEANUP_ALREADY_REMOVED)
                assert oracle.cleanup_status in (CLEANUP_CLEANED, CLEANUP_ALREADY_REMOVED)
                assert nop.stdout_artifact_id and nop.stderr_artifact_id
                assert oracle.stdout_artifact_id and oracle.stderr_artifact_id
                assert nop.result_json_artifact_id and oracle.result_json_artifact_id
                assert nop.test_stdout_artifact_id and oracle.test_stdout_artifact_id

            # Verify zero leftover Docker containers for any of the 10+ trials
            dclient = docker.from_env()
            try:
                all_conts = dclient.containers.list(all=True)
                for r in runs:
                    trial_name = str((r.validation_metadata_json or {}).get("trial_name") or "").strip()
                    if not trial_name:
                        continue
                    prefixes = HarborContainerCleanup.expected_compose_projects_for_trial(trial_name)
                    for cont in all_conts:
                        proj_lbl = str((cont.labels or {}).get("com.docker.compose.project", "")).lower()
                        assert not any(proj_lbl.startswith(px) for px in prefixes), (
                            f"Orphan Harbor container left behind for trial '{trial_name}': {cont.id}"
                        )
            finally:
                dclient.close()

        # Verify Phase 14 API endpoints + cross-user 404 isolation
        app = create_app(cfg)
        with TestClient(app) as client:
            tok_ok = create_access_token(owner_id, username="e2e_p14", role="operator", settings=cfg)
            tok_other = create_access_token(other_id, username="other_p14", role="operator", settings=cfg)
            h_ok = {"Authorization": f"Bearer {tok_ok}"}
            h_other = {"Authorization": f"Bearer {tok_other}"}

            sum_resp = client.get(f"/api/jobs/{job_id}/validation-summary", headers=h_ok)
            assert sum_resp.status_code == 200
            summary = sum_resp.json()
            assert summary["latest_task_count"] == 5
            assert summary["nop_passed_count"] == 5
            assert summary["oracle_passed_count"] == 5
            assert summary["crashed_count"] == 0
            assert summary["cleanup_pending_or_failed_count"] == 0

            first_tid = summary["tasks"][0]["harbor_task_id"]
            list_resp = client.get(
                f"/api/jobs/{job_id}/harbor-tasks/{first_tid}/validations",
                headers=h_ok,
            )
            assert list_resp.status_code == 200
            vlist = list_resp.json()["validations"]
            assert len(vlist) >= 2

            detail_resp = client.get(
                f"/api/jobs/{job_id}/harbor-tasks/{first_tid}/validations/{vlist[0]['id']}",
                headers=h_ok,
            )
            assert detail_resp.status_code == 200
            assert "logs" in detail_resp.json()

            assert (
                client.get(f"/api/jobs/{job_id}/validation-summary", headers=h_other).status_code
                == 404
            )
            assert (
                client.get(
                    f"/api/jobs/{job_id}/harbor-tasks/{first_tid}/validations",
                    headers=h_other,
                ).status_code
                == 404
            )
    finally:
        dispose_database()
        reset_settings_cache()

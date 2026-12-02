"""Tests for Phase 14 ValidationRun persistence, Alembic 0005, artifact lineage & API routes."""
from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.artifacts import ArtifactStore
from core.auth import create_access_token, hash_password
from core.config import load_settings, reset_settings_cache
from core.database import configure_database, create_tables, dispose_database, get_db
from core.repositories import (
    JobRepository,
    ProjectRepository,
    RepositoryRegistry,
    TaskRepository,
    UserRepository,
)
from main import create_app


def _setup_app_and_db(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'p14_persist.db').as_posix()}")
    monkeypatch.setenv("ARTIFACT_STORAGE_ROOT", (tmp_path / "artifacts").as_posix())
    monkeypatch.setenv("DATA_ROOT", (tmp_path / "data").as_posix())
    monkeypatch.setenv("JWT_SECRET_KEY", "p14-jwt-secret-key-at-least-32-chars!!")
    reset_settings_cache()
    cfg = load_settings()
    configure_database(cfg)
    create_tables()
    return cfg, create_app()


def test_alembic_0005_upgrade_and_downgrade(tmp_path: Path, monkeypatch) -> None:
    db_url = f"sqlite:///{(tmp_path / 'alembic_0005.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    reset_settings_cache()
    alembic_cfg = AlembicConfig(str(BACKEND_ROOT / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)

    alembic_command.upgrade(alembic_cfg, "head")
    alembic_command.downgrade(alembic_cfg, "0004_phases_11_13_tasks")
    alembic_command.upgrade(alembic_cfg, "head")
    reset_settings_cache()


def test_validation_run_persistence_artifacts_and_cross_user_isolation(
    tmp_path: Path, monkeypatch
) -> None:
    cfg, app = _setup_app_and_db(tmp_path, monkeypatch)
    try:
        with get_db() as db:
            owner = UserRepository.create(
                db, email="owner14@example.com", username="owner14", hashed_password=hash_password("pw"), role="operator"
            )
            other = UserRepository.create(
                db, email="other14@example.com", username="other14", hashed_password=hash_password("pw"), role="operator"
            )
            repo = RepositoryRegistry.upsert_allowlisted(
                db,
                slug="pallets/click",
                owner_name="pallets",
                repo_name="click",
                remote_url="https://github.com/pallets/click.git",
                language="python",
                package_manager="pip",
                test_runner="pytest",
                license_spdx="BSD-3-Clause",
            )
            proj = ProjectRepository.create(
                db, owner_id=str(owner.id), repository_id=str(repo.id), name="click-p14"
            )
            job = JobRepository.create(db, project_id=str(proj.id), owner_id=str(owner.id))

            store = ArtifactStore.from_settings(cfg)
            tasks_meta = []
            for idx in range(5):
                ht = TaskRepository.create_harbor_task(
                    db,
                    job_id=str(job.id),
                    task_slug=f"click-task-{idx}",
                    base_commit="b" * 40,
                    status="packaged",
                    lint_passed=True,
                )
                for mode, reward, status_str, exc_type in [
                    ("nop", 0.0, "passed", None),
                    ("oracle", 1.0 if idx < 4 else None, "passed" if idx < 4 else "crashed", None if idx < 4 else "verifier_crash"),
                ]:
                    res_bytes = f'{{"mode":"{mode}","reward":{reward if reward is not None else "null"}}}'.encode("utf-8")
                    out_bytes = f"stdout for {ht.task_slug} {mode}".encode("utf-8")
                    err_bytes = f"stderr for {ht.task_slug} {mode}".encode("utf-8")
                    tstdout_bytes = f"test stdout for {ht.task_slug} {mode}".encode("utf-8")

                    res_art = store.store_bytes(
                        db, owner_id=str(owner.id), artifact_type="validation_log",
                        logical_name=f"{ht.task_slug}_{mode}_result.json", data=res_bytes,
                        project_id=str(proj.id), job_id=str(job.id),
                    )
                    out_art = store.store_bytes(
                        db, owner_id=str(owner.id), artifact_type="validation_log",
                        logical_name=f"{ht.task_slug}_{mode}_stdout.log", data=out_bytes,
                        project_id=str(proj.id), job_id=str(job.id),
                    )
                    err_art = store.store_bytes(
                        db, owner_id=str(owner.id), artifact_type="validation_log",
                        logical_name=f"{ht.task_slug}_{mode}_stderr.log", data=err_bytes,
                        project_id=str(proj.id), job_id=str(job.id),
                    )
                    tout_art = store.store_bytes(
                        db, owner_id=str(owner.id), artifact_type="validation_log",
                        logical_name=f"{ht.task_slug}_{mode}_test_stdout.txt", data=tstdout_bytes,
                        project_id=str(proj.id), job_id=str(job.id),
                    )
                    vrun = TaskRepository.record_validation_run(
                        db,
                        harbor_task_id=str(ht.id),
                        job_id=str(job.id),
                        mode=mode,
                        harbor_version="0.25.0",
                        harbor_run_id=f"run_{idx}_{mode}",
                        harbor_trial_id=f"trial_{idx}_{mode}",
                        cli_command=f"harbor run -p /tasks/{ht.task_slug} -a {mode} -k 1 --no-delete -y",
                        exit_code=0 if status_str == "passed" else 1,
                        status=status_str,
                        reward=reward,
                        exception_type=exc_type,
                        cleanup_status="CLEANED",
                        container_ids_json=[f"cont_{idx}_{mode}"],
                        duration_sec=2.5,
                        result_json_artifact_id=str(res_art.id),
                        stdout_artifact_id=str(out_art.id),
                        stderr_artifact_id=str(err_art.id),
                        test_stdout_artifact_id=str(tout_art.id),
                        validation_metadata_json={"repo_slug": "pallets/click"},
                    )
                    assert res_art.sha256 == hashlib.sha256(res_bytes).hexdigest()
                    if mode == "oracle":
                        oracle_id = str(vrun.id)
                tasks_meta.append((str(ht.id), oracle_id))

            job_id = str(job.id)
            owner_tok = create_access_token(
                user_id=str(owner.id), username=owner.username, role=owner.role, settings=cfg
            )
            other_tok = create_access_token(
                user_id=str(other.id), username=other.username, role=other.role, settings=cfg
            )
            db.commit()

        with get_db() as db:
            all_runs = TaskRepository.list_validation_runs_for_job(db, job_id)
            assert len(all_runs) == 10
            crashed = [r for r in all_runs if r.status == "crashed"]
            assert len(crashed) == 1
            assert crashed[0].reward is None

        client = TestClient(app)
        owner_hdr = {"Authorization": f"Bearer {owner_tok}"}
        other_hdr = {"Authorization": f"Bearer {other_tok}"}

        first_task_id, first_oracle_id = tasks_meta[0]

        r_list = client.get(
            f"/api/jobs/{job_id}/harbor-tasks/{first_task_id}/validations",
            headers=owner_hdr,
        )
        assert r_list.status_code == 200
        assert r_list.json()["total"] == 2

        r_detail = client.get(
            f"/api/jobs/{job_id}/harbor-tasks/{first_task_id}/validations/{first_oracle_id}",
            headers=owner_hdr,
        )
        assert r_detail.status_code == 200
        detail_json = r_detail.json()
        assert detail_json["reward"] == 1.0
        assert detail_json["cleanup_status"] == "CLEANED"
        assert "click-task-0 oracle" in detail_json["logs"]["cli_stdout"]["preview"]

        r_sum = client.get(f"/api/jobs/{job_id}/validation-summary", headers=owner_hdr)
        assert r_sum.status_code == 200
        sum_json = r_sum.json()
        assert sum_json["total_validation_runs"] == 10
        assert sum_json["nop_passed_count"] == 5
        assert sum_json["oracle_passed_count"] == 4
        assert sum_json["crashed_count"] == 1

        # Cross-user access strictly denied
        assert (
            client.get(
                f"/api/jobs/{job_id}/harbor-tasks/{first_task_id}/validations",
                headers=other_hdr,
            ).status_code
            in (403, 404)
        )
        assert (
            client.get(f"/api/jobs/{job_id}/validation-summary", headers=other_hdr).status_code
            in (403, 404)
        )
    finally:
        dispose_database()
        reset_settings_cache()


def test_stage_handlers_nop_then_oracle_flow_and_reconstruct(
    tmp_path: Path, monkeypatch
) -> None:
    """Fast deterministic test for Stage 13 -> Stage 14 handler wiring and NOP reconstruction."""
    from types import SimpleNamespace
    from core.repositories import SnapshotRepository
    from services.harbor_container_cleanup import CLEANUP_CLEANED, ContainerCleanupReport
    from services.harbor_validator import HarborEnvironmentInfo, HarborTaskValidationOutcome
    from worker.coordinator import StageExecutionContext
    from worker.dag import STAGE_BY_ID, STAGE_DEFINITIONS
    from worker.stage_handlers_phase14 import handle_nop_validation, handle_oracle_validation

    cfg, _app = _setup_app_and_db(tmp_path, monkeypatch)
    sha = "d" * 40
    try:
        with get_db() as db:
            owner = UserRepository.create(
                db, email="st14@example.com", username="st14", hashed_password=hash_password("pw"), role="operator"
            )
            repo = RepositoryRegistry.upsert_allowlisted(
                db, slug="pallets/click", owner_name="pallets", repo_name="click",
                remote_url="https://github.com/pallets/click.git", language="python",
                package_manager="pip", test_runner="pytest", license_spdx="BSD-3-Clause",
            )
            proj = ProjectRepository.create(
                db, owner_id=str(owner.id), repository_id=str(repo.id), name="st14-proj", target_task_count=1
            )
            snap = SnapshotRepository.create(
                db, repository_id=str(repo.id), git_ref="8.5.1", commit_sha=sha, is_clean=True
            )
            job = JobRepository.create(
                db, project_id=str(proj.id), owner_id=str(owner.id), snapshot_id=str(snap.id),
                stage_names=[s.stage_id for s in STAGE_DEFINITIONS],
            )
            for sname, m in (
                ("repo_acquisition", {"slug": "pallets/click", "local_path": str(tmp_path), "license_spdx": "BSD-3-Clause"}),
                ("stable_commit_selection", {"commit_sha": sha, "snapshot_id": str(snap.id)}),
                ("repository_intelligence", {"index_id": "idx-1"}),
            ):
                JobRepository.transition_stage(db, str(job.id), sname, "running")
                JobRepository.transition_stage(db, str(job.id), sname, "completed", metrics_json=m)

            ht = TaskRepository.create_harbor_task(
                db, job_id=str(job.id), task_slug="click-fast", base_commit=sha,
                status="packaged", lint_passed=True, manifest_json={"repository": "pallets/click"},
            )
            job_id, proj_id, owner_id, ht_id = str(job.id), str(proj.id), str(owner.id), str(ht.id)
            db.commit()

        class _StubCleanup:
            def reconcile_orphaned_containers(self, db, job_id=None):
                return []

        class _StubChecker:
            def check(self, require_docker=True):
                return HarborEnvironmentInfo(
                    dist_version="0.25.0", sdk_version="0.25.0",
                    cli_executable="harbor", cli_version="0.25.0",
                    docker_available=True, docker_version="29.5.3", compatible=True,
                )

        class _StubValidator:
            cleanup = _StubCleanup()
            version_checker = _StubChecker()

            def validate_task(self, *, db_session_factory, harbor_task, mode, **kw):
                reward = 0.0 if mode == "nop" else 1.0
                with db_session_factory() as db:
                    vrun = TaskRepository.record_validation_run(
                        db, harbor_task_id=str(harbor_task.id), job_id=job_id,
                        mode=mode, harbor_version="0.25.0", harbor_run_id=f"r_{mode}",
                        harbor_trial_id=f"tr_{mode}", cli_command="harbor run",
                        status="passed", reward=reward, cleanup_status=CLEANUP_CLEANED,
                    )
                    db.commit()
                    vid = str(vrun.id)
                return HarborTaskValidationOutcome(
                    harbor_task_id=str(harbor_task.id), task_slug=harbor_task.task_slug,
                    task_version=int(harbor_task.task_version), mode=mode,
                    status="passed", passed=True, reward=reward, exception_type=None,
                    failure_case=None, reason="ok", validation_run_id=vid,
                    harbor_run_id=f"r_{mode}", harbor_trial_id=f"tr_{mode}",
                    cleanup_report=ContainerCleanupReport(status=CLEANUP_CLEANED),
                    output_dir=tmp_path,
                )

        stub = _StubValidator()
        ctx13 = StageExecutionContext(
            job_id=job_id, project_id=proj_id, owner_id=owner_id,
            stage_def=STAGE_BY_ID["nop_validation"], attempt_number=1, lease_token="l13",
            worker_id="w1", settings=cfg, config_snapshot={}, session_factory=get_db,
            cancel_checker=lambda: False,
        )
        out13 = handle_nop_validation(ctx13, validator=stub)
        assert out13.classification == "SUCCESS"
        with get_db() as db:
            JobRepository.transition_stage(db, job_id, "nop_validation", "running")
            JobRepository.transition_stage(db, job_id, "nop_validation", "completed", metrics_json=out13.metrics)
            db.commit()

        ctx14 = StageExecutionContext(
            job_id=job_id, project_id=proj_id, owner_id=owner_id,
            stage_def=STAGE_BY_ID["oracle_validation"], attempt_number=1, lease_token="l14",
            worker_id="w1", settings=cfg, config_snapshot={}, session_factory=get_db,
            cancel_checker=lambda: False,
        )
        out14 = handle_oracle_validation(ctx14, validator=stub)
        assert out14.classification == "SUCCESS"
        assert out14.metrics["passed_count"] == 1
    finally:
        dispose_database()
        reset_settings_cache()


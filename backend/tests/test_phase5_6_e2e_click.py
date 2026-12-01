"""
End-to-End Integration Tests Combining Phases 4, 5, and 6:
- DAG Coordinator + PostgreSQL + ArtifactStore (Phase 4)
- Git Acquisition, Clean/Identity Verification, Stable Commit Selection (Phase 5)
- Isolated Non-Root Network-Disabled Docker Runner (Phase 6)
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import uuid

import docker
from docker.errors import DockerException
import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.artifacts import ArtifactStore
from core.auth import hash_password
from core.config import load_settings, reset_settings_cache
from core.database import configure_database, create_tables, get_db
from core.models import BaselineVerification, ExecutionRun, RepositorySnapshot
from core.repo_allowlist import validate_repository_identity
from core.repositories import (
    JobRepository,
    ProjectRepository,
    RepositoryRegistry,
    UserRepository,
)
from worker.coordinator import StageHandlerRegistry, execute_generation_job
from worker.dag import STAGE_DEFINITIONS, ordered_stage_ids
from worker.stage_handlers import register_phase5_6_handlers


def _docker_available(image_ref: str) -> bool:
    try:
        client = docker.from_env()
        client.ping()
        client.images.get(image_ref)
        client.close()
        return True
    except DockerException:
        return False


def _git(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _create_bare_click_fixture(base: Path) -> tuple[Path, str]:
    work = base / "seed_work"
    bare = base / "click_e2e.git"
    work.mkdir(parents=True)
    _git(["init", "-b", "main"], work)
    _git(["config", "user.email", "e2e@example.com"], work)
    _git(["config", "user.name", "E2E Fixture"], work)
    (work / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["flit_core>=3.2,<5"]\nbuild-backend = "flit_core.buildapi"\n\n'
        '[project]\nname = "click"\nversion = "8.5.1"\ndescription = "Fixture CLI toolkit"\n\n'
        '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
        encoding="utf-8",
    )
    (work / "LICENSE.txt").write_text(
        "Redistribution and use in source and binary forms, with or without modification.\n"
        "Neither the name of the copyright holder nor the names of its contributors.\n",
        encoding="utf-8",
    )
    (work / "src" / "click").mkdir(parents=True)
    (work / "src" / "click" / "__init__.py").write_text(
        '__version__ = "8.5.1"\ndef greet(name: str) -> str:\n    return f"Hello, {name}!"\n',
        encoding="utf-8",
    )
    (work / "tests").mkdir()
    (work / "tests" / "test_greet.py").write_text(
        "import click\n\n"
        "def test_greet():\n"
        '    assert click.greet("World") == "Hello, World!"\n\n'
        "def test_version():\n"
        '    assert click.__version__ == "8.5.1"\n',
        encoding="utf-8",
    )
    _git(["add", "."], work)
    _git(["commit", "-m", "Release 8.5.1 fixture"], work)
    _git(["tag", "-a", "8.5.1", "-m", "8.5.1"], work)
    sha = _git(["rev-parse", "refs/tags/8.5.1^{commit}"], work)
    _git(["clone", "--bare", str(work), str(bare)], base)
    return bare, sha


def test_stages_1_to_4_end_to_end_coordinator_with_docker_runner(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "p56_e2e.db"
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("JWT_SECRET_KEY", "e2e-jwt-secret-key-at-least-32-chars-long!!")
    monkeypatch.setenv("DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path / "data" / "workspaces"))
    monkeypatch.setenv("ARTIFACT_STORAGE_ROOT", str(tmp_path / "data" / "artifacts"))
    monkeypatch.setenv("TEMP_ROOT", str(tmp_path / "data" / "temp"))
    monkeypatch.setenv("REPO_STORAGE_ROOT", str(tmp_path / "data" / "repos"))
    reset_settings_cache()
    cfg = load_settings()

    if not _docker_available(cfg.runner_click_image):
        pytest.skip(f"Docker or image '{cfg.runner_click_image}' not available.")

    configure_database(cfg)
    create_tables()

    bare_repo, expected_sha = _create_bare_click_fixture(tmp_path)
    allowed_cfg = validate_repository_identity("pallets/click")

    with get_db() as db:
        user = UserRepository.create(
            db,
            username="e2euser",
            email="e2e@example.com",
            hashed_password=hash_password("StrongPass123!"),
            role="operator",
        )
        repo_row = RepositoryRegistry.upsert_allowlisted(
            db,
            slug=allowed_cfg.slug,
            owner_name=allowed_cfg.owner,
            repo_name=allowed_cfg.name,
            remote_url=allowed_cfg.canonical_url,
            language=allowed_cfg.language,
            package_manager="pip",
            test_runner=allowed_cfg.test_framework,
            license_spdx=allowed_cfg.expected_license_spdx,
        )
        project = ProjectRepository.create(
            db,
            owner_id=user.id,
            repository_id=repo_row.id,
            name="click-e2e-p56",
        )
        job, _outbox = JobRepository.create_with_outbox(
            db,
            project_id=project.id,
            owner_id=user.id,
            config_snapshot_json={
                "local_fixture_path": str(bare_repo),
                "allow_local_fixture": True,
            },
            stage_names=ordered_stage_ids(),
            stage_max_retries={s.stage_id: s.max_retries for s in STAGE_DEFINITIONS},
            task_name="worker.run_generation_job",
            queue_name=cfg.celery_default_queue,
        )
        job_id = job.id
        owner_id = user.id

    phase56_reg = StageHandlerRegistry()
    register_phase5_6_handlers(phase56_reg)
    res = execute_generation_job(
        job_id,
        worker_id="e2e-test-worker",
        settings=cfg,
        registry=phase56_reg,
    )

    # Stages 1-4 MUST complete cleanly; Stage 5 (Phase 7) stops honestly as BLOCKED
    assert res["completed_stages"] == [
        "repo_acquisition",
        "identity_verification",
        "stable_commit_selection",
        "baseline_test_verification",
    ], f"Unexpected outcome: {res}"
    assert res["classification"] == "BLOCKED"

    store = ArtifactStore.from_settings(cfg)
    with get_db() as db:
        stages = {s.stage_name: s for s in JobRepository.list_stages(db, job_id)}
        assert stages["repo_acquisition"].status == "completed"
        assert stages["identity_verification"].status == "completed"
        assert stages["stable_commit_selection"].status == "completed"
        assert stages["baseline_test_verification"].status == "completed"
        assert stages["repository_intelligence"].status == "failed"
        assert stages["repository_intelligence"].failure_classification == "BLOCKED"

        job_row = JobRepository.get(db, job_id)
        assert job_row.snapshot_id is not None
        snap = db.get(RepositorySnapshot, job_row.snapshot_id)
        assert snap.commit_sha == expected_sha
        assert snap.package_version == "8.5.1"

        s4_metrics = stages["baseline_test_verification"].metrics_json
        assert s4_metrics["passed"] == 2
        assert s4_metrics["failed"] == 0
        assert s4_metrics["execution_run_id"] is not None
        assert s4_metrics["nodeids_artifact_id"] is not None
        assert s4_metrics["report_artifact_id"] is not None

        bver = db.get(BaselineVerification, s4_metrics["baseline_verification_id"])
        assert bver.status == "passed"
        assert bver.passed == 2

        erun = db.get(ExecutionRun, s4_metrics["execution_run_id"])
        assert erun.status == "succeeded"
        assert erun.cleanup_status == "cleaned"

        _, nodeids_raw = store.retrieve_bytes(
            db, s4_metrics["nodeids_artifact_id"], actor_user_id=owner_id
        )
        nodeids_text = nodeids_raw.decode("utf-8")
        assert "tests/test_greet.py::test_greet" in nodeids_text
        assert "tests/test_greet.py::test_version" in nodeids_text
    reset_settings_cache()

"""Tests for Phase 11 PatchGenerator, Stage 9 handler, bounded repair, and API endpoints."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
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
    SnapshotRepository,
    TaskRepository,
    UserRepository,
)
from main import create_app
from services.execution_runner import ContainerExecutionResult
from services.llm import LLMGateway
from services.patch_generator import PatchGenerationError, PatchGenerator
from services.patch_verifier import PatchVerifier
from services.repo_intelligence.indexer import RepositoryIntelligenceService
from services.repo_intelligence.query import RepoIntelligenceQuery
from services.spec_linter import SpecLinter


def _git(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _seed_mini_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "mini_click_repo"
    (repo / "src" / "mini_click").mkdir(parents=True)
    (repo / "src" / "mini_click" / "__init__.py").write_text(
        '__version__ = "1.0.0"\n'
        "def echo(msg: str) -> str:\n"
        "    return msg\n",
        encoding="utf-8",
        newline="\n",
    )
    (repo / "tests").mkdir()
    (repo / "tests" / "test_echo.py").write_text(
        "from mini_click import echo\n\ndef test_echo():\n    assert echo('hi') == 'hi'\n",
        encoding="utf-8",
        newline="\n",
    )
    _git(["init"], repo)
    _git(["config", "user.email", "ci@example.com"], repo)
    _git(["config", "user.name", "CI"], repo)
    _git(["add", "."], repo)
    _git(["commit", "-m", "baseline"], repo)
    sha = _git(["rev-parse", "HEAD"], repo)
    return repo, sha


@pytest.fixture
def env_db(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'p11_gen.db'}")
    monkeypatch.setenv("AI_PROVIDER", "openai")
    monkeypatch.setenv("AI_MODEL", "gpt-4o-mini")
    monkeypatch.setenv("AI_API_KEY", "test-key-p11")
    monkeypatch.setenv("JWT_SECRET_KEY", "p11-test-jwt-secret-key-32-chars!!")
    reset_settings_cache()
    cfg = load_settings()
    configure_database(cfg)
    create_tables()
    yield cfg
    dispose_database()
    reset_settings_cache()


def _seed_locked_spec(db, cfg, repo_path: Path, commit_sha: str):
    user = UserRepository.create(
        db,
        username="p11user",
        hashed_password=hash_password("Pass123456!"),
        role="operator",
        email="p11@example.com",
    )
    repo_row = RepositoryRegistry.upsert_allowlisted(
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
    project = ProjectRepository.create(
        db,
        owner_id=str(user.id),
        repository_id=str(repo_row.id),
        name="P11 Project",
        target_task_count=1,
    )
    snap = SnapshotRepository.create(
        db,
        repository_id=str(repo_row.id),
        git_ref="main",
        commit_sha=commit_sha,
        is_clean=True,
    )
    job = JobRepository.create(
        db,
        project_id=str(project.id),
        owner_id=str(user.id),
        snapshot_id=str(snap.id),
    )
    cand = TaskRepository.create_candidate(
        db,
        job_id=str(job.id),
        snapshot_id=str(snap.id),
        title="Add json_echo formatter",
        target_subsystem="mini_click",
        task_type="feature",
        proposal_summary="Add json_echo(msg) returning JSON dict payload.",
        target_files_json=["src/mini_click/__init__.py"],
        novelty_status="verified_novel",
        rank_score=0.9,
    )
    instr_md = "# Add json_echo\n\nImplement `json_echo(msg: str) -> dict` returning `{\"message\": msg}`.\n"
    store = ArtifactStore.from_settings(cfg)
    art = store.store_bytes(
        db,
        owner_id=str(user.id),
        artifact_type="feature_spec",
        logical_name="instruction.md",
        data=instr_md.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        project_id=str(project.id),
        job_id=str(job.id),
    )
    spec = TaskRepository.create_specification(
        db,
        candidate_id=str(cand.id),
        version=1,
        instruction_md_artifact_id=str(art.id),
        leakage_check_passed=True,
        lint_status="passed",
        clarity_score=0.95,
        immutable_locked=True,
        content_sha256=hashlib.sha256(instr_md.encode("utf-8")).hexdigest(),
    )
    db.commit()
    return user, project, snap, job, cand, spec


def test_patch_generator_bounded_repair_preserves_failed_attempts_and_api_lists(tmp_path: Path, env_db):
    cfg = env_db
    repo_path, commit_sha = _seed_mini_repo(tmp_path)

    with get_db() as db:
        user, project, snap, job, cand, spec = _seed_locked_spec(db, cfg, repo_path, commit_sha)
        svc = RepositoryIntelligenceService(settings=cfg)
        intel = svc.build_snapshot_index(
            repo_path=repo_path,
            repo_slug="pallets/click",
            commit_sha=commit_sha,
            db=db,
            snapshot_id=str(snap.id),
            project_id=str(project.id),
            job_id=str(job.id),
            owner_id=str(user.id),
        )
        db.commit()
        user_id, proj_id, snap_id, job_id = str(user.id), str(project.id), str(snap.id), str(job.id)
        role = user.role

    calls = {"count": 0}
    bad_diff = (
        "diff --git a/tests/test_echo.py b/tests/test_echo.py\n"
        "--- a/tests/test_echo.py\n"
        "+++ b/tests/test_echo.py\n"
        "@@ -1 +1,2 @@\n+# invalid edit to tests\n"
    )
    good_diff = (
        "diff --git a/src/mini_click/__init__.py b/src/mini_click/__init__.py\n"
        "--- a/src/mini_click/__init__.py\n"
        "+++ b/src/mini_click/__init__.py\n"
        "@@ -1,3 +1,6 @@\n"
        " __version__ = \"1.0.0\"\n"
        " def echo(msg: str) -> str:\n"
        "     return msg\n"
        "+\n"
        "+def json_echo(msg: str) -> dict[str, str]:\n"
        "+    return {\"message\": msg}\n"
    )

    def _mock_transport(req: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            content = {
                "summary": "Add json_echo helper to mini_click package.",
                "target_files": ["src/mini_click/__init__.py"],
                "symbols_to_modify": [],
                "new_symbols": ["json_echo"],
                "step_by_step_changes": ["Define json_echo(msg: str) -> dict[str, str]."],
                "edge_cases": ["Empty string input"],
                "backward_compatibility_notes": ["No existing signature modified."],
            }
        elif calls["count"] == 2:
            content = {
                "unified_diff": bad_diff,
                "rationale": "First attempt mistakenly touches tests/",
                "modified_files": ["tests/test_echo.py"],
            }
        else:
            content = {
                "unified_diff": good_diff,
                "rationale": "Cleanly adds json_echo in src/mini_click/__init__.py",
                "modified_files": ["src/mini_click/__init__.py"],
            }
        return httpx.Response(
            200,
            json={
                "model": "gpt-4o-mini",
                "choices": [{"message": {"content": json.dumps(content)}}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 40},
            },
        )

    class _FakeRunner:
        def run_command(self, **kwargs):
            return (
                ContainerExecutionResult(
                    classification="SUCCESS",
                    exit_code=0,
                    stdout="",
                    stderr="",
                    duration_sec=0.1,
                    execution_run_id="exec-ok",
                ),
                {},
            )

    gateway = LLMGateway(settings=cfg, transport=httpx.MockTransport(_mock_transport))
    verifier = PatchVerifier(settings=cfg, execution_runner=_FakeRunner())
    generator = PatchGenerator(gateway=gateway, settings=cfg, verifier=verifier)

    with get_db() as db:
        snap_idx = RepositoryIntelligenceService(settings=cfg).load_cached_index(
            db=db, snapshot_id=snap_id, owner_id=user_id
        )
        assert snap_idx is not None
        repo_query = RepoIntelligenceQuery(snap_idx, settings=cfg)
        specs = TaskRepository.list_specifications_for_job(db, job_id)
        cands = TaskRepository.list_candidates_for_job(db, job_id)
        patch = generator.generate_for_specification(
            db=db,
            spec=specs[0],
            candidate=cands[0],
            repo_query=repo_query,
            repo_path=repo_path,
            repo_slug="pallets/click",
            snapshot_id=snap_id,
            base_commit=commit_sha,
            job_id=job_id,
            project_id=proj_id,
            owner_id=user_id,
            verify_in_docker=True,
        )
        db.commit()

        assert patch.verification_status == "passed"
        assert patch.repair_attempts == 1
        assert patch.git_apply_clean is True
        assert patch.sast_passed is True
        assert patch.plan_artifact_id is not None
        assert patch.solve_sh_artifact_id is not None
        assert len(patch.verification_report_json["attempt_history"]) == 1
        failed_art_id = patch.verification_report_json["attempt_history"][0]["failed_patch_artifact_id"]
        assert failed_art_id
        patch_id = str(patch.id)

    # Verify ownership-enforced API endpoints return patch & unified diff
    app = create_app(cfg)
    client = TestClient(app)
    token = create_access_token(user_id, username="p11user", role=role, settings=cfg)
    headers = {"Authorization": f"Bearer {token}"}

    resp_list = client.get(f"/api/jobs/{job_id}/patches", headers=headers)
    assert resp_list.status_code == 200
    assert resp_list.json()["total"] == 1
    assert resp_list.json()["patches"][0]["verification_status"] == "passed"

    resp_one = client.get(f"/api/jobs/{job_id}/patches/{patch_id}", headers=headers)
    assert resp_one.status_code == 200
    assert "def json_echo" in resp_one.json()["unified_diff"]


def test_patch_generator_exhausted_repairs_persists_failed_patch_and_raises(tmp_path: Path, env_db):
    cfg = env_db
    repo_path, commit_sha = _seed_mini_repo(tmp_path)

    with get_db() as db:
        user, project, snap, job, cand, spec = _seed_locked_spec(db, cfg, repo_path, commit_sha)
        svc = RepositoryIntelligenceService(settings=cfg)
        intel = svc.build_snapshot_index(
            repo_path=repo_path,
            repo_slug="pallets/click",
            commit_sha=commit_sha,
            db=db,
            snapshot_id=str(snap.id),
            project_id=str(project.id),
            job_id=str(job.id),
            owner_id=str(user.id),
        )
        db.commit()
        user_id, proj_id, snap_id, job_id = str(user.id), str(project.id), str(snap.id), str(job.id)

    def _always_bad(req: httpx.Request) -> httpx.Response:
        if "implementation_plan" in req.content.decode("utf-8", errors="ignore"):
            content: dict[str, Any] = {
                "summary": "Plan",
                "target_files": ["src/mini_click/__init__.py"],
                "step_by_step_changes": ["Modify init"],
            }
        else:
            content = {
                "unified_diff": "diff --git a/tests/test_echo.py b/tests/test_echo.py\n--- a/tests/test_echo.py\n+++ b/tests/test_echo.py\n@@ -1 +1 @@\n-a\n+b\n",
                "rationale": "Bad target path on purpose",
                "modified_files": ["tests/test_echo.py"],
            }
        return httpx.Response(
            200,
            json={
                "model": "gpt-4o-mini",
                "choices": [{"message": {"content": json.dumps(content)}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 20},
            },
        )

    # First call is implementation_plan (needs fields checked); differentiate by count
    call_idx = {"n": 0}

    def _bad_transport(req: httpx.Request) -> httpx.Response:
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            payload = {
                "summary": "Plan to implement json_echo neatly.",
                "target_files": ["src/mini_click/__init__.py"],
                "symbols_to_modify": [],
                "new_symbols": ["json_echo"],
                "step_by_step_changes": ["Add json_echo"],
            }
        else:
            payload = {
                "unified_diff": "diff --git a/tests/test_echo.py b/tests/test_echo.py\n--- a/tests/test_echo.py\n+++ b/tests/test_echo.py\n@@ -1 +1 @@\n-a\n+b\n",
                "rationale": "Always touches forbidden tests/",
                "modified_files": ["tests/test_echo.py"],
            }
        return httpx.Response(
            200,
            json={
                "model": "gpt-4o-mini",
                "choices": [{"message": {"content": json.dumps(payload)}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 20},
            },
        )

    gateway = LLMGateway(settings=cfg, transport=httpx.MockTransport(_bad_transport))
    generator = PatchGenerator(gateway=gateway, settings=cfg)

    with get_db() as db:
        snap_idx = RepositoryIntelligenceService(settings=cfg).load_cached_index(
            db=db, snapshot_id=snap_id, owner_id=user_id
        )
        assert snap_idx is not None
        repo_query = RepoIntelligenceQuery(snap_idx, settings=cfg)
        specs = TaskRepository.list_specifications_for_job(db, job_id)
        cands = TaskRepository.list_candidates_for_job(db, job_id)
        with pytest.raises(PatchGenerationError):
            generator.generate_for_specification(
                db=db,
                spec=specs[0],
                candidate=cands[0],
                repo_query=repo_query,
                repo_path=repo_path,
                repo_slug="pallets/click",
                snapshot_id=snap_id,
                base_commit=commit_sha,
                job_id=job_id,
                project_id=proj_id,
                owner_id=user_id,
                verify_in_docker=False,
            )

    with get_db() as db:
        patches = TaskRepository.list_patches_for_job(db, job_id)
        assert len(patches) == 1
        assert patches[0].verification_status == "failed"
        assert len(patches[0].verification_report_json["attempt_history"]) == cfg.patch_max_repair_attempts

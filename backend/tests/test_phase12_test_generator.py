"""Tests for Phase 12 Independent Feature TestGenerator, AST offline policy & bounded repair."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.artifacts import ArtifactStore
from core.auth import hash_password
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
from services.execution_runner import ContainerExecutionResult
from services.llm import LLMGateway
from services.repo_intelligence.indexer import RepositoryIntelligenceService
from services.repo_intelligence.query import RepoIntelligenceQuery
from services.test_generator import TestGenerationError, TestGenerator


def _git(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _seed_mini_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "mini_repo"
    (repo / "src" / "mini").mkdir(parents=True)
    (repo / "src" / "mini" / "__init__.py").write_text(
        "def echo(x: str) -> str:\n    return x\n",
        encoding="utf-8",
        newline="\n",
    )
    (repo / "tests").mkdir()
    (repo / "tests" / "test_echo.py").write_text(
        "from mini import echo\n\ndef test_echo():\n    assert echo('ok') == 'ok'\n",
        encoding="utf-8",
        newline="\n",
    )
    _git(["init"], repo)
    _git(["config", "user.email", "ci@example.com"], repo)
    _git(["config", "user.name", "CI"], repo)
    _git(["add", "."], repo)
    _git(["commit", "-m", "baseline"], repo)
    return repo, _git(["rev-parse", "HEAD"], repo)


@pytest.fixture
def env_db(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'p12_tgen.db'}")
    monkeypatch.setenv("AI_PROVIDER", "openai")
    monkeypatch.setenv("AI_MODEL", "gpt-4o-mini")
    monkeypatch.setenv("AI_API_KEY", "test-key-p12")
    reset_settings_cache()
    cfg = load_settings()
    configure_database(cfg)
    create_tables()
    yield cfg
    dispose_database()
    reset_settings_cache()


def _seed_patch(db, cfg, repo_path: Path, commit_sha: str):
    user = UserRepository.create(
        db,
        username="p12tgen",
        hashed_password=hash_password("Pass123456!"),
        role="operator",
        email="p12tgen@example.com",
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
        name="P12 Project",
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
        target_subsystem="mini",
        task_type="feature",
        proposal_summary="Add json_echo helper to mini.",
        acceptance_criteria_outline_json=[
            "Returns JSON dictionary payload",
            "Preserves whitespace input",
            "Raises TypeError on None",
        ],
        target_files_json=["src/mini/__init__.py"],
        novelty_status="verified_novel",
        rank_score=0.95,
    )
    instr_md = "# Feature: Add `json_echo`\n\nImplement `json_echo(x: str) -> dict` returning `{\"message\": x}`."
    store = ArtifactStore.from_settings(cfg)
    instr_art = store.store_bytes(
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
        instruction_md_artifact_id=str(instr_art.id),
        leakage_check_passed=True,
        lint_status="passed",
        clarity_score=0.92,
        immutable_locked=True,
        content_sha256=hashlib.sha256(instr_md.encode("utf-8")).hexdigest(),
    )
    secret_patch = (
        "diff --git a/src/mini/__init__.py b/src/mini/__init__.py\n"
        "--- a/src/mini/__init__.py\n"
        "+++ b/src/mini/__init__.py\n"
        "@@ -1,2 +1,5 @@\n"
        " def echo(x: str) -> str:\n"
        "     return x\n"
        "+# SECRET_PATCH_IMPLEMENTATION_MARKER_DO_NOT_LEAK\n"
        "+def json_echo(x: str) -> dict:\n"
        "+    return {\"message\": x}\n"
    )
    patch_art = store.store_bytes(
        db,
        owner_id=str(user.id),
        artifact_type="reference_patch",
        logical_name="reference.patch",
        data=secret_patch.encode("utf-8"),
        media_type="text/x-diff",
        project_id=str(project.id),
        job_id=str(job.id),
    )
    patch = TaskRepository.create_reference_patch(
        db,
        spec_id=str(spec.id),
        snapshot_id=str(snap.id),
        base_commit=commit_sha,
        patch_artifact_id=str(patch_art.id),
        patch_sha256=hashlib.sha256(secret_patch.encode("utf-8")).hexdigest(),
        files_changed_json=["src/mini/__init__.py"],
        lines_added=3,
        git_apply_clean=True,
        sast_passed=True,
        verification_status="passed",
    )
    db.commit()
    return user, project, snap, job, cand, spec, patch


def test_testgen_rejects_network_tautology_repairs_and_hides_patch_diff(tmp_path: Path, env_db):
    cfg = env_db
    repo_path, sha = _seed_mini_repo(tmp_path)

    with get_db() as db:
        user, project, snap, job, cand, spec, patch = _seed_patch(db, cfg, repo_path, sha)
        svc = RepositoryIntelligenceService(settings=cfg)
        svc.build_snapshot_index(
            repo_path=repo_path,
            repo_slug="pallets/click",
            commit_sha=sha,
            db=db,
            snapshot_id=str(snap.id),
            project_id=str(project.id),
            job_id=str(job.id),
            owner_id=str(user.id),
        )
        db.commit()
        user_id, proj_id, snap_id, job_id = str(user.id), str(project.id), str(snap.id), str(job.id)

    prompts_seen: list[str] = []
    call_idx = {"n": 0}

    bad_test_code = (
        "import requests\n\n"
        "def test_bad_one():\n"
        "    assert True\n\n"
        "def test_bad_two():\n"
        "    assert 1 == 1\n"
    )
    good_test_code = (
        "import pytest\n"
        "from mini import json_echo\n\n"
        "def test_json_echo_basic():\n"
        "    assert json_echo('hello') == {'message': 'hello'}\n\n"
        "def test_json_echo_whitespace():\n"
        "    assert json_echo('  ') == {'message': '  '}\n\n"
        "def test_json_echo_invalid_none():\n"
        "    with pytest.raises((TypeError, AttributeError)):\n"
        "        assert json_echo(None) is not None\n"
    )

    def _mock_transport(req: httpx.Request) -> httpx.Response:
        call_idx["n"] += 1
        prompts_seen.append(req.content.decode("utf-8", errors="replace"))
        if call_idx["n"] == 1:
            payload = {
                "test_file_name": "test_json_echo.py",
                "test_code": bad_test_code,
                "criteria_mapping": {"Returns JSON dictionary payload": ["test_bad_one"]},
                "rationale": "Attempt 1 violates offline + anti-tautology checks",
            }
        else:
            payload = {
                "test_file_name": "test_json_echo.py",
                "test_code": good_test_code,
                "criteria_mapping": {
                    "Returns JSON dictionary payload": ["test_json_echo_basic"],
                    "Preserves whitespace input": ["test_json_echo_whitespace"],
                    "Raises TypeError on None": ["test_json_echo_invalid_none"],
                },
                "rationale": "Deterministic spec-driven tests without patch knowledge",
            }
        return httpx.Response(
            200,
            json={
                "model": "gpt-4o-mini",
                "choices": [{"message": {"content": json.dumps(payload)}}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 50},
            },
        )

    class _FakeBaselineFailRunner:
        def run_command(self, **kwargs):
            copied = {
                ".rtf_f2p_baseline_collect.txt": (
                    b"tests/test_json_echo.py::test_json_echo_basic\n"
                    b"tests/test_json_echo.py::test_json_echo_whitespace\n"
                    b"tests/test_json_echo.py::test_json_echo_invalid_none\n"
                ),
                ".rtf_f2p_baseline_junit.xml": (
                    b'<testsuite name="pytest" tests="3" failures="3" errors="0" skipped="0" time="0.1">'
                    b'<testcase classname="t" name="a"><failure message="ImportError"/></testcase>'
                    b'<testcase classname="t" name="b"><failure message="ImportError"/></testcase>'
                    b'<testcase classname="t" name="c"><failure message="ImportError"/></testcase>'
                    b"</testsuite>"
                ),
            }
            return (
                ContainerExecutionResult(
                    classification="SUCCESS",
                    exit_code=0,
                    stdout="__RTF_PYTEST_RC__=1\n",
                    stderr="",
                    duration_sec=0.1,
                    execution_run_id="exec-base-f2p",
                ),
                copied,
            )

    gateway = LLMGateway(settings=cfg, transport=httpx.MockTransport(_mock_transport))
    gen = TestGenerator(gateway=gateway, settings=cfg, execution_runner=_FakeBaselineFailRunner())

    with get_db() as db:
        snap_idx = RepositoryIntelligenceService(settings=cfg).load_cached_index(
            db=db, snapshot_id=snap_id, owner_id=user_id
        )
        assert snap_idx is not None
        repo_query = RepoIntelligenceQuery(snap_idx, settings=cfg)
        specs = TaskRepository.list_specifications_for_job(db, job_id)
        cands = TaskRepository.list_candidates_for_job(db, job_id)
        patches = TaskRepository.list_patches_for_job(db, job_id)
        suite = gen.generate_for_patch(
            db=db,
            spec=specs[0],
            candidate=cands[0],
            patch=patches[0],
            repo_query=repo_query,
            repo_path=repo_path,
            repo_slug="pallets/click",
            snapshot_id=snap_id,
            base_commit=sha,
            job_id=job_id,
            project_id=proj_id,
            owner_id=user_id,
            verify_in_docker=True,
        )
        db.commit()

        assert suite.offline_policy_passed is True
        assert suite.fail_to_pass_json == [
            "tests/test_json_echo.py::test_json_echo_basic",
            "tests/test_json_echo.py::test_json_echo_whitespace",
            "tests/test_json_echo.py::test_json_echo_invalid_none",
        ]
        assert len(suite.selection_report_json["attempt_history"]) == 1
        assert "forbidden" in " ".join(suite.selection_report_json["attempt_history"][0]["errors"]).lower()
        # Critical independence verification: reference patch marker MUST NOT appear in LLM prompts!
        for raw_prompt in prompts_seen:
            assert "SECRET_PATCH_IMPLEMENTATION_MARKER_DO_NOT_LEAK" not in raw_prompt


def test_testgen_rejects_vacuously_passing_baseline_feature_tests(tmp_path: Path, env_db):
    cfg = env_db
    repo_path, sha = _seed_mini_repo(tmp_path)

    with get_db() as db:
        user, project, snap, job, cand, spec, patch = _seed_patch(db, cfg, repo_path, sha)
        svc = RepositoryIntelligenceService(settings=cfg)
        svc.build_snapshot_index(
            repo_path=repo_path,
            repo_slug="pallets/click",
            commit_sha=sha,
            db=db,
            snapshot_id=str(snap.id),
            project_id=str(project.id),
            job_id=str(job.id),
            owner_id=str(user.id),
        )
        db.commit()
        user_id, proj_id, snap_id, job_id = str(user.id), str(project.id), str(snap.id), str(job.id)

    test_code = (
        "from mini import echo\n\n"
        "def test_already_works_1():\n    assert echo('a') == 'a'\n\n"
        "def test_already_works_2():\n    assert echo('b') == 'b'\n\n"
        "def test_already_works_3():\n    assert echo('c') == 'c'\n"
    )

    def _mock_transport(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "test_file_name": "test_vacuous.py",
                                    "test_code": test_code,
                                    "criteria_mapping": {"Criterion": ["test_already_works_1"]},
                                    "rationale": "Tests existing behavior already on baseline",
                                }
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 20},
            },
        )

    class _BaselineAllPassRunner:
        def run_command(self, **kwargs):
            return (
                ContainerExecutionResult(
                    classification="SUCCESS",
                    exit_code=0,
                    stdout="__RTF_PYTEST_RC__=0\n",
                    stderr="",
                    duration_sec=0.1,
                    execution_run_id="exec-pass",
                ),
                {
                    ".rtf_f2p_baseline_collect.txt": (
                        b"tests/test_vacuous.py::test_already_works_1\n"
                        b"tests/test_vacuous.py::test_already_works_2\n"
                        b"tests/test_vacuous.py::test_already_works_3\n"
                    ),
                    ".rtf_f2p_baseline_junit.xml": (
                        b'<testsuite name="pytest" tests="3" failures="0" errors="0" skipped="0" time="0.1">'
                        b'<testcase classname="t" name="a"/><testcase classname="t" name="b"/><testcase classname="t" name="c"/>'
                        b"</testsuite>"
                    ),
                },
            )

    gateway = LLMGateway(settings=cfg, transport=httpx.MockTransport(_mock_transport))
    gen = TestGenerator(gateway=gateway, settings=cfg, execution_runner=_BaselineAllPassRunner())

    with get_db() as db:
        snap_idx = RepositoryIntelligenceService(settings=cfg).load_cached_index(
            db=db, snapshot_id=snap_id, owner_id=user_id
        )
        repo_query = RepoIntelligenceQuery(snap_idx, settings=cfg)
        specs = TaskRepository.list_specifications_for_job(db, job_id)
        cands = TaskRepository.list_candidates_for_job(db, job_id)
        patches = TaskRepository.list_patches_for_job(db, job_id)
        with pytest.raises(TestGenerationError, match="already passed completely on unpatched baseline"):
            gen.generate_for_patch(
                db=db,
                spec=specs[0],
                candidate=cands[0],
                patch=patches[0],
                repo_query=repo_query,
                repo_path=repo_path,
                repo_slug="pallets/click",
                snapshot_id=snap_id,
                base_commit=sha,
                job_id=job_id,
                project_id=proj_id,
                owner_id=user_id,
                verify_in_docker=True,
            )

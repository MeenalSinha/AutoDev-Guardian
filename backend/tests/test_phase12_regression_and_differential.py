"""Tests for Phase 12 RegressionSelector, Harbor `test.sh`, DifferentialValidator & API endpoints."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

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
    BaselineRepository,
    JobRepository,
    ProjectRepository,
    RepositoryRegistry,
    SnapshotRepository,
    TaskRepository,
    UserRepository,
)
from main import create_app
from services.differential_validator import (
    DifferentialValidationError,
    DifferentialValidator,
    render_harbor_test_sh,
    validate_harbor_test_sh,
)
from services.execution_runner import ContainerExecutionResult
from services.regression_selector import RegressionSelector
from services.repo_intelligence.indexer import RepositoryIntelligenceService
from services.repo_intelligence.query import RepoIntelligenceQuery


def _git(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _seed_sample_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "reg_repo"
    (repo / "src" / "mini").mkdir(parents=True)
    (repo / "src" / "mini" / "core.py").write_text(
        "def echo(val: str) -> str:\n    return val\n",
        encoding="utf-8",
        newline="\n",
    )
    (repo / "tests").mkdir()
    (repo / "tests" / "test_core.py").write_text(
        "from mini.core import echo\n"
        + "\n".join(f"def test_core_{i}():\n    assert echo('{i}') == '{i}'\n" for i in range(6)),
        encoding="utf-8",
        newline="\n",
    )
    (repo / "tests" / "test_other.py").write_text(
        "\n".join(f"def test_other_{i}():\n    assert {i} >= 0\n" for i in range(4)),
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
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'p12_diff.db'}")
    monkeypatch.setenv("JWT_SECRET_KEY", "p12-jwt-secret-key-at-least-32-chars!!")
    reset_settings_cache()
    cfg = load_settings()
    configure_database(cfg)
    create_tables()
    yield cfg
    dispose_database()
    reset_settings_cache()


def test_harbor_test_sh_rendering_and_validation():
    sh = render_harbor_test_sh(
        fail_to_pass=["tests/test_feat.py::test_a", "tests/test_feat.py::test_b"],
        pass_to_pass=["tests/test_core.py::test_core_0", "tests/test_core.py::test_core_1"],
        feature_test_files=["tests/test_feat.py"],
    )
    assert validate_harbor_test_sh(sh) == []
    assert "\r" not in sh
    assert "/tests/test_feat.py::test_a" in sh
    assert "tests/test_core.py::test_core_0" in sh
    assert "/logs/verifier/reward.txt" in sh
    assert "/logs/verifier/reward.json" in sh

    assert validate_harbor_test_sh(sh.replace("\n", "\r\n"))
    assert validate_harbor_test_sh(sh + "\npip install pytest\n")


def test_regression_selector_differential_validator_and_api(tmp_path: Path, env_db):
    cfg = env_db
    repo_path, sha = _seed_sample_repo(tmp_path)

    with get_db() as db:
        user = UserRepository.create(
            db,
            username="p12diff",
            hashed_password=hash_password("Pass123456!"),
            role="operator",
            email="p12diff@example.com",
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
            name="P12 Diff",
            target_task_count=1,
        )
        snap = SnapshotRepository.create(
            db,
            repository_id=str(repo_row.id),
            git_ref="main",
            commit_sha=sha,
            is_clean=True,
        )
        all_baseline_nodes = [f"tests/test_core.py::test_core_{i}" for i in range(6)] + [
            f"tests/test_other.py::test_other_{i}" for i in range(4)
        ]
        store = ArtifactStore.from_settings(cfg)
        nodes_art = store.store_bytes(
            db,
            owner_id=str(user.id),
            artifact_type="validation_log",
            logical_name="baseline_nodeids.json",
            data=json.dumps(all_baseline_nodes).encode("utf-8"),
            media_type="application/json",
            project_id=str(project.id),
        )
        BaselineRepository.record(
            db,
            snapshot_id=str(snap.id),
            status="passed",
            install_cmd="pip install -e .",
            test_cmd="pytest",
            total_collected=len(all_baseline_nodes),
            passed=len(all_baseline_nodes),
            nodeids_artifact_id=str(nodes_art.id),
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
            title="Add shout formatter",
            target_subsystem="mini.core",
            task_type="feature",
            proposal_summary="Add shout(val) -> str",
            target_files_json=["src/mini/core.py"],
            novelty_status="verified_novel",
            rank_score=0.9,
        )
        spec = TaskRepository.create_specification(
            db,
            candidate_id=str(cand.id),
            version=1,
            leakage_check_passed=True,
            lint_status="passed",
            immutable_locked=True,
            content_sha256="a" * 64,
        )
        diff_text = (
            "diff --git a/src/mini/core.py b/src/mini/core.py\n"
            "--- a/src/mini/core.py\n"
            "+++ b/src/mini/core.py\n"
            "@@ -1,2 +1,4 @@\n"
            " def echo(val: str) -> str:\n"
            "     return val\n"
            "+def shout(val: str) -> str:\n"
            "+    return val.upper()\n"
        )
        patch = TaskRepository.create_reference_patch(
            db,
            spec_id=str(spec.id),
            snapshot_id=str(snap.id),
            base_commit=sha,
            patch_sha256=hashlib.sha256(diff_text.encode("utf-8")).hexdigest(),
            files_changed_json=["src/mini/core.py"],
            lines_added=2,
            git_apply_clean=True,
            sast_passed=True,
            verification_status="passed",
        )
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
        snap_idx = svc.load_cached_index(db=db, snapshot_id=str(snap.id), owner_id=str(user.id))
        repo_query = RepoIntelligenceQuery(snap_idx, settings=cfg)

        selector = RegressionSelector(settings=cfg)
        reg = selector.select_for_patch(
            db=db,
            patch=patch,
            candidate=cand,
            repo_query=repo_query,
            snapshot_id=str(snap.id),
            owner_id=str(user.id),
        )
        assert len(reg.selected_nodeids) >= cfg.regression_min_tests
        assert all(n in all_baseline_nodes for n in reg.selected_nodeids)
        # Verify test_core.py prioritized ahead of test_other.py
        assert reg.selected_nodeids[0].startswith("tests/test_core.py::")

        # Exercise DifferentialValidator across valid NOP=0 / ORACLE=1 run
        class _DiffFakeRunner:
            def run_command(self, **kwargs):
                copy_names = kwargs.get("copy_out_relpaths") or []
                junit = copy_names[0]
                if junit == ".rtf_b_f2p.xml":
                    xml = b'<testsuite tests="2" failures="2" errors="0"><testcase name="a"><failure/></testcase><testcase name="b"><failure/></testcase></testsuite>'
                elif junit == ".rtf_b_p2p.xml":
                    xml = b'<testsuite tests="5" failures="0" errors="0"><testcase name="r1"/><testcase name="r2"/><testcase name="r3"/><testcase name="r4"/><testcase name="r5"/></testsuite>'
                elif junit == ".rtf_o_f2p.xml":
                    xml = b'<testsuite tests="2" failures="0" errors="0"><testcase name="a"/><testcase name="b"/></testsuite>'
                else:
                    xml = b'<testsuite tests="5" failures="0" errors="0"><testcase name="r1"/><testcase name="r2"/><testcase name="r3"/><testcase name="r4"/><testcase name="r5"/></testsuite>'
                return (
                    ContainerExecutionResult(
                        classification="SUCCESS",
                        exit_code=0,
                        stdout="",
                        stderr="",
                        duration_sec=0.1,
                        execution_run_id=f"exec-{junit}",
                    ),
                    {junit: xml},
                )

        diff_val = DifferentialValidator(settings=cfg, execution_runner=_DiffFakeRunner())
        val_res = diff_val.validate_differential(
            repo_path=repo_path,
            base_commit=sha,
            diff_text=diff_text,
            test_files={"tests/test_shout.py": "def test_a(): assert True\ndef test_b(): assert True\n"},
            fail_to_pass=["tests/test_shout.py::test_a", "tests/test_shout.py::test_b"],
            pass_to_pass=reg.selected_nodeids[:5],
            db=db,
            job_id=str(job.id),
            snapshot_id=str(snap.id),
            owner_id=str(user.id),
        )
        assert val_res.passed is True
        assert val_res.nop_reward == 0
        assert val_res.oracle_reward == 1

        # Reject when ORACLE fails
        class _BrokenOracleRunner:
            def run_command(self, **kwargs):
                junit = (kwargs.get("copy_out_relpaths") or [""])[0]
                fail_cnt = "2" if junit in {".rtf_b_f2p.xml", ".rtf_o_f2p.xml"} else "0"
                xml = f'<testsuite tests="2" failures="{fail_cnt}" errors="0"><testcase name="a"/><testcase name="b"/></testsuite>'.encode()
                return (
                    ContainerExecutionResult(
                        classification="SUCCESS", exit_code=0, stdout="", stderr="", duration_sec=0.1
                    ),
                    {junit: xml},
                )

        bad_res = DifferentialValidator(settings=cfg, execution_runner=_BrokenOracleRunner()).validate_differential(
            repo_path=repo_path,
            base_commit=sha,
            diff_text=diff_text,
            test_files={"tests/test_shout.py": "def test_a(): pass\n"},
            fail_to_pass=["tests/test_shout.py::test_a", "tests/test_shout.py::test_b"],
            pass_to_pass=reg.selected_nodeids[:5],
        )
        assert bad_res.passed is False
        assert bad_res.oracle_reward == 0

        # Persist TestSuite & check API endpoints
        test_sh_text = render_harbor_test_sh(
            fail_to_pass=["tests/test_shout.py::test_a"],
            pass_to_pass=reg.selected_nodeids[:5],
            feature_test_files=["tests/test_shout.py"],
        )
        bundle_art = store.store_bytes(
            db,
            owner_id=str(user.id),
            artifact_type="test_suite",
            logical_name="tests_bundle.json",
            data=json.dumps({"test_files": {"tests/test_shout.py": "def test_a(): pass\n"}}).encode("utf-8"),
            media_type="application/json",
            project_id=str(project.id),
            job_id=str(job.id),
        )
        sh_art = store.store_bytes(
            db,
            owner_id=str(user.id),
            artifact_type="verifier_script",
            logical_name="test.sh",
            data=test_sh_text.encode("utf-8"),
            media_type="text/x-shellscript",
            project_id=str(project.id),
            job_id=str(job.id),
        )
        suite = TaskRepository.create_test_suite(
            db,
            patch_id=str(patch.id),
            fail_to_pass_json=["tests/test_shout.py::test_a"],
            pass_to_pass_json=reg.selected_nodeids[:5],
            test_files_artifact_id=str(bundle_art.id),
            test_sh_artifact_id=str(sh_art.id),
            offline_policy_passed=True,
            differential_status="passed",
            baseline_execution_json=val_res.to_dict()["baseline"],
            patched_execution_json=val_res.to_dict()["patched"],
        )
        db.commit()
        user_id, role, job_id, suite_id = str(user.id), user.role, str(job.id), str(suite.id)

    app = create_app(cfg)
    client = TestClient(app)
    token = create_access_token(user_id, username="p12diff", role=role, settings=cfg)
    headers = {"Authorization": f"Bearer {token}"}

    r1 = client.get(f"/api/jobs/{job_id}/test-suites", headers=headers)
    assert r1.status_code == 200
    assert r1.json()["total"] == 1
    assert r1.json()["test_suites"][0]["differential_status"] == "passed"

    r2 = client.get(f"/api/jobs/{job_id}/test-suites/{suite_id}", headers=headers)
    assert r2.status_code == 200
    assert "/logs/verifier/reward.txt" in r2.json()["test_sh"]


def test_differential_reward_partial_regression_failure_and_crash_null(tmp_path: Path, env_db):
    cfg = env_db
    repo_path, sha = _seed_sample_repo(tmp_path)

    class _ScenarioRunner:
        def __init__(self, mode: str):
            self.mode = mode

        def run_command(self, **kwargs):
            junit = (kwargs.get("copy_out_relpaths") or [""])[0]
            if self.mode == "crash" and junit == ".rtf_o_f2p.xml":
                return (
                    ContainerExecutionResult(
                        classification="TIMEOUT",
                        exit_code=124,
                        stdout="",
                        stderr="timed out",
                        duration_sec=1.0,
                    ),
                    {},
                )
            if junit == ".rtf_b_f2p.xml":
                xml = b'<testsuite tests="2" failures="2" errors="0"><testcase name="a"><failure/></testcase><testcase name="b"><failure/></testcase></testsuite>'
            elif junit in (".rtf_b_p2p.xml", ".rtf_o_p2p.xml"):
                if self.mode == "reg_fail" and junit == ".rtf_o_p2p.xml":
                    xml = b'<testsuite tests="2" failures="1" errors="0"><testcase name="r1"><failure/></testcase><testcase name="r2"/></testsuite>'
                else:
                    xml = b'<testsuite tests="2" failures="0" errors="0"><testcase name="r1"/><testcase name="r2"/></testsuite>'
            else:
                if self.mode == "partial":
                    xml = b'<testsuite tests="2" failures="1" errors="0"><testcase name="a"/><testcase name="b"><failure/></testcase></testsuite>'
                else:
                    xml = b'<testsuite tests="2" failures="0" errors="0"><testcase name="a"/><testcase name="b"/></testsuite>'
            return (
                ContainerExecutionResult(
                    classification="SUCCESS",
                    exit_code=0,
                    stdout="",
                    stderr="",
                    duration_sec=0.05,
                ),
                {junit: xml},
            )

    # Partial feature pass -> oracle_reward == 0.5 and validation fails
    partial_res = DifferentialValidator(settings=cfg, execution_runner=_ScenarioRunner("partial")).validate_differential(
        repo_path=repo_path,
        base_commit=sha,
        diff_text="diff --git a/src/mini/core.py b/src/mini/core.py\n--- a/src/mini/core.py\n+++ b/src/mini/core.py\n@@ -1,2 +1,4 @@\n def echo(val: str) -> str:\n     return val\n+def shout(val: str) -> str:\n+    return val.upper()\n",
        test_files={"tests/test_shout.py": "def test_a(): pass\ndef test_b(): pass\n"},
        fail_to_pass=["tests/test_shout.py::test_a", "tests/test_shout.py::test_b"],
        pass_to_pass=["tests/test_core.py::test_core_0", "tests/test_core.py::test_core_1"],
    )
    assert partial_res.passed is False
    assert partial_res.nop_reward == 0.0
    assert partial_res.oracle_reward == 0.5
    assert partial_res.to_dict()["validation_mode"] == {"baseline": "NOP_EQUIVALENT", "patched": "ORACLE_EQUIVALENT"}

    # Regression failure -> oracle_reward == 0.0 even when feature tests pass
    reg_fail_res = DifferentialValidator(settings=cfg, execution_runner=_ScenarioRunner("reg_fail")).validate_differential(
        repo_path=repo_path,
        base_commit=sha,
        diff_text="diff --git a/src/mini/core.py b/src/mini/core.py\n--- a/src/mini/core.py\n+++ b/src/mini/core.py\n@@ -1,2 +1,4 @@\n def echo(val: str) -> str:\n     return val\n+def shout(val: str) -> str:\n+    return val.upper()\n",
        test_files={"tests/test_shout.py": "def test_a(): pass\ndef test_b(): pass\n"},
        fail_to_pass=["tests/test_shout.py::test_a", "tests/test_shout.py::test_b"],
        pass_to_pass=["tests/test_core.py::test_core_0", "tests/test_core.py::test_core_1"],
    )
    assert reg_fail_res.passed is False
    assert reg_fail_res.oracle_reward == 0.0

    # Timeout/crash -> oracle_reward is None (null), never fabricated 0.0
    crash_res = DifferentialValidator(settings=cfg, execution_runner=_ScenarioRunner("crash")).validate_differential(
        repo_path=repo_path,
        base_commit=sha,
        diff_text="diff --git a/src/mini/core.py b/src/mini/core.py\n--- a/src/mini/core.py\n+++ b/src/mini/core.py\n@@ -1,2 +1,4 @@\n def echo(val: str) -> str:\n     return val\n+def shout(val: str) -> str:\n+    return val.upper()\n",
        test_files={"tests/test_shout.py": "def test_a(): pass\ndef test_b(): pass\n"},
        fail_to_pass=["tests/test_shout.py::test_a", "tests/test_shout.py::test_b"],
        pass_to_pass=["tests/test_core.py::test_core_0", "tests/test_core.py::test_core_1"],
    )
    assert crash_res.passed is False
    assert crash_res.patched_f2p.status == "crashed"
    assert crash_res.oracle_reward is None


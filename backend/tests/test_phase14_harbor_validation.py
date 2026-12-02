"""Real Harbor 0.25.0 CLI + Docker Engine integration tests for Phase 14."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import docker
import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.artifacts import ArtifactStore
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
from services.differential_validator import render_harbor_test_sh
from services.harbor_container_cleanup import (
    CLEANUP_ALREADY_REMOVED,
    CLEANUP_CLEANED,
    HarborContainerCleanup,
)
from services.harbor_packager import HarborPackager
from services.harbor_validator import HarborValidator
from services.patch_verifier import render_solve_sh


def _git(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _docker_and_harbor_ready() -> tuple[bool, str]:
    if shutil.which("harbor") is None:
        return False, "harbor CLI not found on PATH"
    try:
        client = docker.from_env()
        client.ping()
        client.close()
        return True, ""
    except Exception as exc:
        return False, f"Docker daemon unreachable: {exc}"


def _seed_clean_package_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "mini_pkg"
    (repo / "src" / "mini_pkg").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    (repo / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["flit_core >=3.2,<4"]\nbuild-backend = "flit_core.buildapi"\n\n'
        '[project]\nname = "mini-pkg"\nversion = "0.1.0"\ndescription = "Test package"\n',
        encoding="utf-8",
        newline="\n",
    )
    (repo / "src" / "mini_pkg" / "__init__.py").write_text(
        '"""Minimal package."""\n\n\ndef greet(name: str) -> str:\n    return f"hello {name}"\n',
        encoding="utf-8",
        newline="\n",
    )
    (repo / "tests" / "test_greet.py").write_text(
        "from mini_pkg import greet\n\n\ndef test_greet():\n    assert greet('world') == 'hello world'\n",
        encoding="utf-8",
        newline="\n",
    )
    _git(["init", "-b", "main"], repo)
    _git(["config", "user.email", "ci@example.com"], repo)
    _git(["config", "user.name", "CI"], repo)
    _git(["add", "."], repo)
    _git(["commit", "-m", "baseline mini_pkg"], repo)
    return repo, _git(["rev-parse", "HEAD"], repo)


def _create_packaged_task(
    *,
    db,
    cfg,
    owner,
    proj,
    snap,
    job,
    repo_path: Path,
    commit_sha: str,
    task_slug: str,
    diff_text: str,
    test_filename: str,
    test_content: str,
    f2p_nodeid: str,
    test_sh_override: str | None = None,
):
    cand = TaskRepository.create_candidate(
        db,
        job_id=str(job.id),
        snapshot_id=str(snap.id),
        title=f"Feature {task_slug}",
        target_subsystem="mini_pkg",
        task_type="feature",
        proposal_summary="Add farewell(name) helper.",
        target_files_json=["src/mini_pkg/__init__.py"],
        novelty_status="verified_novel",
        rank_score=0.9,
    )
    store = ArtifactStore.from_settings(cfg)
    instr = "# Add farewell helper\n\nAdd `farewell(name: str) -> str` returning `f'bye {name}'`.\n"
    spec_art = store.store_bytes(
        db,
        owner_id=str(owner.id),
        artifact_type="feature_spec",
        logical_name="instruction.md",
        data=instr.encode("utf-8"),
        project_id=str(proj.id),
        job_id=str(job.id),
    )
    spec = TaskRepository.create_specification(
        db,
        candidate_id=str(cand.id),
        version=1,
        instruction_md_artifact_id=str(spec_art.id),
        leakage_check_passed=True,
        lint_status="passed",
        clarity_score=0.95,
        immutable_locked=True,
        content_sha256=hashlib.sha256(instr.encode("utf-8")).hexdigest(),
    )
    patch_art = store.store_bytes(
        db,
        owner_id=str(owner.id),
        artifact_type="reference_patch",
        logical_name="reference.patch",
        data=diff_text.encode("utf-8"),
        project_id=str(proj.id),
        job_id=str(job.id),
    )
    solve_art = store.store_bytes(
        db,
        owner_id=str(owner.id),
        artifact_type="solve_script",
        logical_name="solve.sh",
        data=render_solve_sh(diff_text).encode("utf-8"),
        project_id=str(proj.id),
        job_id=str(job.id),
    )
    patch = TaskRepository.create_reference_patch(
        db,
        spec_id=str(spec.id),
        snapshot_id=str(snap.id),
        version=1,
        base_commit=commit_sha,
        patch_artifact_id=str(patch_art.id),
        solve_sh_artifact_id=str(solve_art.id),
        patch_sha256=hashlib.sha256(diff_text.encode("utf-8")).hexdigest(),
        git_apply_clean=True,
        sast_passed=True,
        verification_status="passed",
        files_changed_json=["src/mini_pkg/__init__.py"],
    )
    tests_bundle = {"test_files": {f"tests/{test_filename}": test_content}}
    tests_art = store.store_bytes(
        db,
        owner_id=str(owner.id),
        artifact_type="test_suite",
        logical_name="tests.json",
        data=json.dumps(tests_bundle).encode("utf-8"),
        project_id=str(proj.id),
        job_id=str(job.id),
    )
    test_sh = test_sh_override or render_harbor_test_sh(
        fail_to_pass=[f2p_nodeid],
        pass_to_pass=["tests/test_greet.py"],
        feature_test_files=[f"tests/{test_filename}"],
    )
    sh_art = store.store_bytes(
        db,
        owner_id=str(owner.id),
        artifact_type="verifier_script",
        logical_name="test.sh",
        data=test_sh.encode("utf-8"),
        project_id=str(proj.id),
        job_id=str(job.id),
    )
    suite = TaskRepository.create_test_suite(
        db,
        patch_id=str(patch.id),
        version=1,
        fail_to_pass_json=[f2p_nodeid],
        pass_to_pass_json=["tests/test_greet.py"],
        test_files_artifact_id=str(tests_art.id),
        test_sh_artifact_id=str(sh_art.id),
        test_suite_sha256=hashlib.sha256(test_content.encode("utf-8")).hexdigest(),
        offline_policy_passed=True,
        differential_status="passed",
    )
    ht = HarborPackager(settings=cfg).package_task(
        db=db,
        job_id=str(job.id),
        project_id=str(proj.id),
        owner_id=str(owner.id),
        task_slug=task_slug,
        repo_path=repo_path,
        repo_slug="pallets/click",
        license_spdx="BSD-3-Clause",
        base_commit=commit_sha,
        candidate=cand,
        spec=spec,
        patch=patch,
        test_suite=suite,
    )
    db.commit()
    return ht


def test_real_harbor_nop_oracle_broken_task_and_crash_handling(tmp_path: Path, monkeypatch) -> None:
    ready, reason = _docker_and_harbor_ready()
    if not ready:
        pytest.skip(reason)

    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{(tmp_path / 'p14_real.db').as_posix()}",
            "data_root": (tmp_path / "data").as_posix(),
            "harbor_output_root": (tmp_path / "harbor_pkgs").as_posix(),
            "harbor_validation_output_root": (tmp_path / "harbor_vals").as_posix(),
            "jwt_secret_key": "p14-real-harbor-jwt-secret-key-32chars!",
            "harbor_nop_timeout_sec": 300,
            "harbor_oracle_timeout_sec": 300,
        }
    )
    configure_database(cfg)
    create_tables()

    try:
        repo_path, commit_sha = _seed_clean_package_repo(tmp_path)
        valid_diff = (
            "diff --git a/src/mini_pkg/__init__.py b/src/mini_pkg/__init__.py\n"
            "--- a/src/mini_pkg/__init__.py\n"
            "+++ b/src/mini_pkg/__init__.py\n"
            "@@ -2,4 +2,7 @@\n"
            " \n"
            " \n"
            " def greet(name: str) -> str:\n"
            '     return f"hello {name}"\n'
            "+\n"
            "+def farewell(name: str) -> str:\n"
            '+    return f"bye {name}"\n'
        )
        broken_diff = (
            "diff --git a/src/mini_pkg/__init__.py b/src/mini_pkg/__init__.py\n"
            "--- a/src/mini_pkg/__init__.py\n"
            "+++ b/src/mini_pkg/__init__.py\n"
            "@@ -2,4 +2,7 @@\n"
            " \n"
            " \n"
            " def greet(name: str) -> str:\n"
            '     return f"hello {name}"\n'
            "+\n"
            "+def farewell(name: str) -> str:\n"
            '+    return f"wrong {name}"\n'
        )
        test_code = (
            "def test_farewell():\n"
            "    from mini_pkg import farewell\n\n"
            "    assert farewell('alice') == 'bye alice'\n"
        )

        with get_db() as db:
            owner = UserRepository.create(
                db, username="u_p14real", email="p14real@example.com", hashed_password="x", role="operator"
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
                db, owner_id=str(owner.id), repository_id=str(repo.id), name="proj-p14-real"
            )
            snap = SnapshotRepository.create(
                db, repository_id=str(repo.id), git_ref="main", commit_sha=commit_sha, is_clean=True
            )
            job = JobRepository.create(
                db, project_id=str(proj.id), owner_id=str(owner.id), snapshot_id=str(snap.id)
            )
            ht_ok = _create_packaged_task(
                db=db, cfg=cfg, owner=owner, proj=proj, snap=snap, job=job,
                repo_path=repo_path, commit_sha=commit_sha,
                task_slug="mini-ok", diff_text=valid_diff,
                test_filename="test_farewell.py", test_content=test_code,
                f2p_nodeid="tests/test_farewell.py::test_farewell",
            )
            ht_bad = _create_packaged_task(
                db=db, cfg=cfg, owner=owner, proj=proj, snap=snap, job=job,
                repo_path=repo_path, commit_sha=commit_sha,
                task_slug="mini-bad", diff_text=broken_diff,
                test_filename="test_farewell.py", test_content=test_code,
                f2p_nodeid="tests/test_farewell.py::test_farewell",
            )
            ht_crash = _create_packaged_task(
                db=db, cfg=cfg, owner=owner, proj=proj, snap=snap, job=job,
                repo_path=repo_path, commit_sha=commit_sha,
                task_slug="mini-crash", diff_text=valid_diff,
                test_filename="test_farewell.py", test_content=test_code,
                f2p_nodeid="tests/test_farewell.py::test_farewell",
                test_sh_override=(
                    "#!/usr/bin/env bash\n"
                    "set -uo pipefail\n"
                    "mkdir -p /logs/verifier\n"
                    "echo 'collection crash' > /logs/verifier/test-stdout.txt\n"
                    "echo '{\"reward\": null}' > /logs/verifier/reward.json\n"
                    "exit 0\n"
                ),
            )
            shared_ids = (str(job.id), str(proj.id), str(owner.id))
            db.commit()

        val = HarborValidator(settings=cfg)

        # 1. Genuine Harbor NOP -> 0.0
        nop_out = val.validate_task(
            db_session_factory=get_db, harbor_task=ht_ok,
            job_id=shared_ids[0], project_id=shared_ids[1], owner_id=shared_ids[2],
            repo_slug="pallets/click", mode="nop",
        )
        assert nop_out.passed is True
        assert nop_out.status == "passed"
        assert nop_out.reward == 0.0
        assert nop_out.exception_type is None
        assert nop_out.cleanup_report.status in (CLEANUP_CLEANED, CLEANUP_ALREADY_REMOVED)

        # 2. Genuine Harbor ORACLE -> 1.0
        ora_out = val.validate_task(
            db_session_factory=get_db, harbor_task=ht_ok,
            job_id=shared_ids[0], project_id=shared_ids[1], owner_id=shared_ids[2],
            repo_slug="pallets/click", mode="oracle",
        )
        assert ora_out.passed is True
        assert ora_out.status == "passed"
        assert ora_out.reward == 1.0
        assert ora_out.exception_type is None
        assert ora_out.cleanup_report.status in (CLEANUP_CLEANED, CLEANUP_ALREADY_REMOVED)

        # 3. Genuine Harbor ORACLE on broken implementation -> failed with reward 0.0
        bad_out = val.validate_task(
            db_session_factory=get_db, harbor_task=ht_bad,
            job_id=shared_ids[0], project_id=shared_ids[1], owner_id=shared_ids[2],
            repo_slug="pallets/click", mode="oracle",
        )
        assert bad_out.passed is False
        assert bad_out.status == "failed"
        assert bad_out.reward == 0.0
        assert bad_out.cleanup_report.status in (CLEANUP_CLEANED, CLEANUP_ALREADY_REMOVED)

        # 4. Genuine Harbor VerifierOutputParseError on null reward -> crashed (NEVER 0.0)
        crash_out = val.validate_task(
            db_session_factory=get_db, harbor_task=ht_crash,
            job_id=shared_ids[0], project_id=shared_ids[1], owner_id=shared_ids[2],
            repo_slug="pallets/click", mode="nop",
        )
        assert crash_out.passed is False
        assert crash_out.status == "crashed"
        assert crash_out.reward is None
        assert crash_out.exception_type is not None
        assert crash_out.cleanup_report.status in (CLEANUP_CLEANED, CLEANUP_ALREADY_REMOVED)

        # Verify 0 leftover trial containers for all 4 trials
        dclient = docker.from_env()
        try:
            all_conts = dclient.containers.list(all=True)
            for out_ref in (nop_out, ora_out, bad_out, crash_out):
                if out_ref.harbor_trial_id:
                    prefixes = HarborContainerCleanup.expected_compose_projects_for_trial(
                        out_ref.harbor_trial_id
                    )
                    for cont in all_conts:
                        proj_lbl = str((cont.labels or {}).get("com.docker.compose.project", "")).lower()
                        assert not any(proj_lbl.startswith(px) for px in prefixes)
        finally:
            dclient.close()
    finally:
        dispose_database()
        reset_settings_cache()

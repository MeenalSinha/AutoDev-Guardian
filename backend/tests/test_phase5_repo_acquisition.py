"""
Phase 5 Interim Tests: Repository Acquisition, Integrity, Identity, Stable Commit
Selection, Archiving & Baseline Contract (Offline Deterministic Bare-Git Fixtures).

Does NOT depend on GitHub network connectivity and NEVER executes untrusted
repository install/test commands on the host.
"""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys
import tarfile

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.artifacts import ArtifactStore
from core.config import load_settings, reset_settings_cache
from core.database import configure_database, create_tables, get_db
from core.models import Repository
from core.path_manager import PathManager
from core.repo_allowlist import validate_repository_identity
from core.repositories import ProjectRepository, RepositoryRegistry, SnapshotRepository, UserRepository
from core.auth import hash_password
from services.baseline_service import (
    BaselineRunner,
    parse_pytest_collect_output,
    parse_pytest_junit_xml,
)
from services.repo_service import (
    CleanRepoVerifier,
    CommitSelectionError,
    CommitSelector,
    RepoAcquirer,
    RepoAcquisitionError,
    RepoIdentityError,
    RepoIntegrityError,
    RepositoryIdentityVerifier,
    archive_commit_to_artifact,
    persist_verified_snapshot,
)


def _git(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "phase5_test.db"
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("JWT_SECRET_KEY", "test-jwt-secret-key-phase5-at-least-32-chars!!")
    monkeypatch.setenv("DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path / "data" / "workspaces"))
    monkeypatch.setenv("ARTIFACT_STORAGE_ROOT", str(tmp_path / "data" / "artifacts"))
    monkeypatch.setenv("TEMP_ROOT", str(tmp_path / "data" / "temp"))
    monkeypatch.setenv("REPO_STORAGE_ROOT", str(tmp_path / "data" / "repos"))
    reset_settings_cache()
    cfg = load_settings()
    configure_database(cfg)
    create_tables()
    yield cfg
    reset_settings_cache()


def _create_click_fixture_bare_repo(base: Path) -> tuple[Path, str, str]:
    """Create a realistic local bare Git repository mimicking pallets/click layout."""
    work = base / "seed_work"
    bare = base / "click.git"
    work.mkdir(parents=True)
    _git(["init", "-b", "main"], work)
    _git(["config", "user.email", "ci@example.com"], work)
    _git(["config", "user.name", "CI Fixture"], work)

    (work / "pyproject.toml").write_text(
        '[project]\nname = "click"\nversion = "8.5.1"\n\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
        encoding="utf-8",
    )
    (work / "LICENSE.txt").write_text(
        "Redistribution and use in source and binary forms, with or without modification.\n"
        "Neither the name of the copyright holder nor the names of its contributors...\n",
        encoding="utf-8",
    )
    (work / "src" / "click").mkdir(parents=True)
    (work / "src" / "click" / "__init__.py").write_text('__version__ = "8.5.1"\n', encoding="utf-8")
    (work / "tests").mkdir()
    (work / "tests" / "test_core.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")

    _git(["add", "."], work)
    _git(["commit", "-m", "Release 8.5.1"], work)
    _git(["tag", "-a", "8.5.1", "-m", "Click 8.5.1 release"], work)
    stable_sha = _git(["rev-parse", "refs/tags/8.5.1^{commit}"], work)

    # Add a pre-release dev/rc commit after 8.5.1
    (work / "CHANGELOG.md").write_text("unreleased changes\n", encoding="utf-8")
    _git(["add", "CHANGELOG.md"], work)
    _git(["commit", "-m", "Prep 8.6.0.dev0"], work)
    _git(["tag", "-a", "8.6.0rc1", "-m", "Pre-release"], work)
    prerelease_sha = _git(["rev-parse", "refs/tags/8.6.0rc1^{commit}"], work)

    _git(["clone", "--bare", str(work), str(bare)], base)
    return bare, stable_sha, prerelease_sha


def test_repo_acquirer_rejects_unlisted_repos_and_production_local_fixture(isolated_env, tmp_path: Path):
    acquirer = RepoAcquirer(settings=isolated_env)
    with pytest.raises(RepoAcquisitionError):
        acquirer.acquire("evil-org/malware", workspace_scope="job-1")
    with pytest.raises(RepoAcquisitionError):
        acquirer.acquire("http://github.com/pallets/click.git", workspace_scope="job-1")
    with pytest.raises(RepoAcquisitionError):
        acquirer.acquire(
            "pallets/click",
            workspace_scope="job-1",
            local_mirror_override=tmp_path,
            allow_local_fixture=False,
        )


def test_acquire_clean_identity_commit_selection_and_snapshot_persistence(
    isolated_env, tmp_path: Path
):
    bare_repo, stable_sha, prerelease_sha = _create_click_fixture_bare_repo(tmp_path)
    allowed_cfg = validate_repository_identity("pallets/click")

    acquirer = RepoAcquirer(settings=isolated_env)
    acquired = acquirer.acquire(
        "pallets/click",
        workspace_scope="job-click-1",
        local_mirror_override=bare_repo,
        allow_local_fixture=True,
    )
    assert acquired.local_path.is_relative_to(PathManager.from_settings(isolated_env).repo_storage_root)

    # Reject pre-release tag when ALLOW_PRERELEASE_BASELINE=False
    selector = CommitSelector(settings=isolated_env)
    with pytest.raises(CommitSelectionError):
        selector.select_and_checkout(acquired.local_path, requested_ref="8.6.0rc1")

    # Reject flag-injection ref
    with pytest.raises(CommitSelectionError):
        selector.select_and_checkout(acquired.local_path, requested_ref="--upload-pack=evil")

    # Auto-select latest stable semver tag -> 8.5.1 (never copies hardcoded SHA, computes dynamically)
    selected = selector.select_and_checkout(acquired.local_path)
    assert selected.git_ref == "8.5.1"
    assert selected.commit_sha == stable_sha
    assert selected.commit_sha != prerelease_sha
    assert selected.tag_object_sha is not None

    clean_res = CleanRepoVerifier(settings=isolated_env).verify(
        acquired.local_path,
        allowed_cfg,
        expected_origin_url=str(bare_repo),
    )
    assert clean_res.is_clean is True
    assert clean_res.fsck_ok is True
    assert clean_res.head_commit_sha == stable_sha

    id_res = RepositoryIdentityVerifier().verify(acquired.local_path, allowed_cfg)
    assert id_res.package_identity == "click"
    assert id_res.package_version == "8.5.1"
    assert id_res.license_spdx == "BSD-3-Clause"

    # Persist snapshot, tar archive artifact, and blocked baseline contract in DB
    store = ArtifactStore.from_settings(isolated_env)
    with get_db() as db:
        user = UserRepository.create(
            db,
            username="p5user",
            email="p5@example.com",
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
            name="click-p5",
        )
        arch_art = archive_commit_to_artifact(
            db,
            store=store,
            repo_path=acquired.local_path,
            commit_sha=selected.commit_sha,
            owner_id=user.id,
            project_id=project.id,
            job_id=None,
            repo_slug=allowed_cfg.slug,
            settings=isolated_env,
        )
        snap = persist_verified_snapshot(
            db,
            repository_id=repo_row.id,
            selected=selected,
            clean_result=clean_res,
            identity_result=id_res,
            mirror_artifact_id=arch_art.id,
        )
        assert snap.commit_sha == stable_sha
        assert snap.package_version == "8.5.1"
        assert snap.tag_object_sha is not None

        # Verify archive extracts deterministic pyproject.toml
        _, loaded_bytes = store.retrieve_bytes(db, arch_art.id, actor_user_id=user.id)
        tar_tmp = tmp_path / "snap.tar.gz"
        tar_tmp.write_bytes(loaded_bytes)
        with tarfile.open(tar_tmp, "r:gz") as tf:
            assert "pyproject.toml" in tf.getnames()

        # BaselineRunner without ExecutionRunner MUST block & NEVER execute on host
        outcome = BaselineRunner(settings=isolated_env, execution_runner=None).verify_baseline(
            db,
            snapshot_id=snap.id,
            repo_path=acquired.local_path,
            allowed_cfg=allowed_cfg,
            git_ref=selected.git_ref,
            commit_sha=selected.commit_sha,
            owner_id=user.id,
            project_id=project.id,
        )
        assert outcome.status == "blocked"
        assert outcome.failure_classification == "INFRASTRUCTURE_ERROR"


def test_clean_and_identity_verifiers_detect_tampering(isolated_env, tmp_path: Path):
    bare_repo, _, _ = _create_click_fixture_bare_repo(tmp_path)
    allowed_cfg = validate_repository_identity("pallets/click")
    acquirer = RepoAcquirer(settings=isolated_env)
    acquired = acquirer.acquire(
        "pallets/click",
        workspace_scope="job-tamper",
        ref="8.5.1",
        local_mirror_override=bare_repo,
        allow_local_fixture=True,
    )

    # Dirty untracked file -> RepoIntegrityError
    dirty_file = acquired.local_path / "untracked_secret.txt"
    dirty_file.write_text("oops", encoding="utf-8")
    with pytest.raises(RepoIntegrityError):
        CleanRepoVerifier(settings=isolated_env).verify(
            acquired.local_path, allowed_cfg, expected_origin_url=str(bare_repo)
        )
    dirty_file.unlink()

    # Wrong remote -> RepoIntegrityError
    with pytest.raises(RepoIntegrityError):
        CleanRepoVerifier(settings=isolated_env).verify(
            acquired.local_path,
            allowed_cfg,
            expected_origin_url="https://github.com/other/fork.git",
        )

    # Package name tampering -> RepoIdentityError
    pyproject = acquired.local_path / "pyproject.toml"
    original_toml = pyproject.read_text(encoding="utf-8")
    pyproject.write_text(original_toml.replace('name = "click"', 'name = "not-click"'), encoding="utf-8")
    with pytest.raises(RepoIdentityError):
        RepositoryIdentityVerifier().verify(acquired.local_path, allowed_cfg)


def test_pytest_collection_and_junit_parsers():
    collect_stdout = (
        "tests/test_basic.py::test_alpha\n"
        "tests/test_basic.py::test_beta\n"
        "2 tests collected, 5 deselected in 0.12s\n"
    )
    stats = parse_pytest_collect_output(collect_stdout)
    assert stats.nodeids == ["tests/test_basic.py::test_alpha", "tests/test_basic.py::test_beta"]
    assert stats.deselected == 5

    junit = """<?xml version="1.0" encoding="utf-8"?>
    <testsuites><testsuite name="pytest" tests="5" failures="1" errors="0" skipped="2" time="1.234">
      <testcase name="test_1"/><testcase name="test_2"/>
      <testcase name="test_3"><skipped type="pytest.skip"/></testcase>
      <testcase name="test_4"><skipped type="pytest.xfail"/></testcase>
      <testcase name="test_5"><failure message="boom"/></testcase>
    </testsuite></testsuites>"""
    counts = parse_pytest_junit_xml(junit)
    assert counts is not None
    assert counts.total_collected == 5
    assert counts.passed == 2
    assert counts.failed == 1
    assert counts.skipped == 1
    assert counts.xfailed == 1
    assert counts.duration_sec == 1.234


def test_repo_acquirer_enforces_size_quota_and_cleans_up(isolated_env, tmp_path: Path, monkeypatch):
    bare_repo, _, _ = _create_click_fixture_bare_repo(tmp_path)
    monkeypatch.setattr(isolated_env, "max_repo_size_mb", 0)
    acquirer = RepoAcquirer(settings=isolated_env)
    with pytest.raises(RepoAcquisitionError):
        acquirer.acquire(
            "pallets/click",
            workspace_scope="job-quota",
            local_mirror_override=bare_repo,
            allow_local_fixture=True,
        )
    expected_dir = (
        PathManager.from_settings(isolated_env).repo_storage_root
        / "pallets"
        / "click"
        / "job-quota"
    )
    assert not expected_dir.exists()


def test_baseline_runner_rejects_incomplete_collection_even_when_executor_succeeds(
    isolated_env, tmp_path: Path
):
    allowed_cfg = validate_repository_identity("pallets/click")

    class _EmptyCollectionExecutor:
        def execute_baseline(self, **_kwargs):
            return {
                "classification": "SUCCESS",
                "exit_code": 0,
                "stdout": "0 passed in 0.01s",
                "stderr": "",
                "collect_stdout": "ERROR collecting tests/test_broken.py\n",
                "junit_xml": "",
                "duration_sec": 0.01,
                "environment": {},
            }

    with get_db() as db:
        user = UserRepository.create(
            db,
            username="p5col",
            email="p5col@example.com",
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
        snap = SnapshotRepository.create(
            db,
            repository_id=repo_row.id,
            git_ref="8.5.1",
            commit_sha="a" * 40,
            is_clean=True,
        )
        outcome = BaselineRunner(
            settings=isolated_env,
            execution_runner=_EmptyCollectionExecutor(),
        ).verify_baseline(
            db,
            snapshot_id=snap.id,
            repo_path=tmp_path,
            allowed_cfg=allowed_cfg,
            git_ref="8.5.1",
            commit_sha="a" * 40,
            owner_id=user.id,
        )
        assert outcome.status == "failed"
        assert outcome.failure_classification == "FAILED"

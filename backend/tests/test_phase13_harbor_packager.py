"""Tests for Phase 13 HarborPackager, Harbor 0.25.0 CLI lint, visibility separation & API."""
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
    JobRepository,
    ProjectRepository,
    RepositoryRegistry,
    SnapshotRepository,
    TaskRepository,
    UserRepository,
)
from main import create_app
from services.differential_validator import render_harbor_test_sh
from services.harbor_packager import (
    HarborPackager,
    HarborPackagingError,
    build_environment_dockerfile,
    build_task_toml,
    check_visibility_separation,
)
from services.patch_verifier import render_solve_sh


def _git(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _seed_clean_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "pkg_repo"
    (repo / "src" / "mini").mkdir(parents=True)
    (repo / "src" / "mini" / "__init__.py").write_text(
        "def echo(val: str) -> str:\n    return val\n",
        encoding="utf-8",
        newline="\n",
    )
    (repo / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["flit_core"]\nbuild-backend = "flit_core.buildapi"\n'
        '[project]\nname = "mini"\nversion = "0.1.0"\ndescription = "mini"\n',
        encoding="utf-8",
        newline="\n",
    )
    (repo / "tests").mkdir()
    (repo / "tests" / "test_basic.py").write_text(
        "from mini import echo\n\ndef test_echo():\n    assert echo('a') == 'a'\n",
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
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'p13.db'}")
    monkeypatch.setenv("JWT_SECRET_KEY", "p13-jwt-secret-key-at-least-32-chars!!")
    reset_settings_cache()
    cfg = load_settings()
    configure_database(cfg)
    create_tables()
    yield cfg
    dispose_database()
    reset_settings_cache()


def test_task_toml_and_dockerfile_lint_compliance(env_db):
    cfg = env_db
    toml_str = build_task_toml(
        task_slug="task-001-shout",
        title="Add shout formatter",
        repo_slug="pallets/click",
        base_commit="a" * 40,
        license_spdx="BSD-3-Clause",
        subsystem="mini",
        settings=cfg,
    )
    assert 'schema_version = "1.4"' in toml_str
    assert 'environment_mode = "shared"' in toml_str
    assert 'user = "rtf"' in toml_str

    df = build_environment_dockerfile(
        repo_slug="pallets/click",
        base_commit="a" * 40,
        settings=cfg,
    )
    assert "@sha256:" in df
    assert "USER rtf" in df
    assert "pytest==" in df
    assert "\r" not in df


def test_harbor_packager_real_cli_lint_and_api(tmp_path: Path, env_db):
    cfg = env_db
    repo_path, sha = _seed_clean_repo(tmp_path)

    diff_text = (
        "diff --git a/src/mini/__init__.py b/src/mini/__init__.py\n"
        "--- a/src/mini/__init__.py\n"
        "+++ b/src/mini/__init__.py\n"
        "@@ -1,2 +1,4 @@\n"
        " def echo(val: str) -> str:\n"
        "     return val\n"
        "+def shout(val: str) -> str:\n"
        "+    return val.upper()\n"
    )
    solve_sh = render_solve_sh(diff_text)
    feature_test = (
        "from mini import shout\n\n"
        "def test_shout_basic():\n    assert shout('hi') == 'HI'\n"
    )
    test_sh = render_harbor_test_sh(
        fail_to_pass=["tests/test_shout.py::test_shout_basic"],
        pass_to_pass=["tests/test_basic.py::test_echo"],
        feature_test_files=["tests/test_shout.py"],
    )
    instr_md = "# Add shout formatter\n\nImplement `shout(val: str) -> str` returning uppercase string.\n"

    with get_db() as db:
        user = UserRepository.create(
            db,
            username="p13user",
            hashed_password=hash_password("Pass123456!"),
            role="operator",
            email="p13@example.com",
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
            name="P13 Packaging",
            target_task_count=1,
        )
        snap = SnapshotRepository.create(
            db,
            repository_id=str(repo_row.id),
            git_ref="main",
            commit_sha=sha,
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
            title="Add shout formatter",
            target_subsystem="mini",
            task_type="feature",
            proposal_summary="Add shout(val) -> str",
            target_files_json=["src/mini/__init__.py"],
            novelty_status="verified_novel",
            rank_score=0.9,
        )
        store = ArtifactStore.from_settings(cfg)
        instr_art = store.store_bytes(
            db,
            owner_id=str(user.id),
            artifact_type="feature_spec",
            logical_name="instruction.md",
            data=instr_md.encode("utf-8"),
            media_type="text/markdown",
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
            immutable_locked=True,
            content_sha256=hashlib.sha256(instr_md.encode("utf-8")).hexdigest(),
        )
        patch_art = store.store_bytes(
            db,
            owner_id=str(user.id),
            artifact_type="reference_patch",
            logical_name="reference.patch",
            data=diff_text.encode("utf-8"),
            media_type="text/x-diff",
            project_id=str(project.id),
            job_id=str(job.id),
        )
        solve_art = store.store_bytes(
            db,
            owner_id=str(user.id),
            artifact_type="solve_script",
            logical_name="solve.sh",
            data=solve_sh.encode("utf-8"),
            media_type="text/x-shellscript",
            project_id=str(project.id),
            job_id=str(job.id),
        )
        patch = TaskRepository.create_reference_patch(
            db,
            spec_id=str(spec.id),
            snapshot_id=str(snap.id),
            base_commit=sha,
            patch_artifact_id=str(patch_art.id),
            solve_sh_artifact_id=str(solve_art.id),
            patch_sha256=hashlib.sha256(diff_text.encode("utf-8")).hexdigest(),
            files_changed_json=["src/mini/__init__.py"],
            lines_added=2,
            git_apply_clean=True,
            sast_passed=True,
            verification_status="passed",
        )
        tbundle_art = store.store_bytes(
            db,
            owner_id=str(user.id),
            artifact_type="test_suite",
            logical_name="bundle.json",
            data=json.dumps({"test_files": {"tests/test_shout.py": feature_test}}).encode("utf-8"),
            media_type="application/json",
            project_id=str(project.id),
            job_id=str(job.id),
        )
        tsh_art = store.store_bytes(
            db,
            owner_id=str(user.id),
            artifact_type="verifier_script",
            logical_name="test.sh",
            data=test_sh.encode("utf-8"),
            media_type="text/x-shellscript",
            project_id=str(project.id),
            job_id=str(job.id),
        )
        suite = TaskRepository.create_test_suite(
            db,
            patch_id=str(patch.id),
            fail_to_pass_json=["tests/test_shout.py::test_shout_basic"],
            pass_to_pass_json=["tests/test_basic.py::test_echo"],
            test_files_artifact_id=str(tbundle_art.id),
            test_sh_artifact_id=str(tsh_art.id),
            offline_policy_passed=True,
            differential_status="passed",
        )

        packager = HarborPackager(settings=cfg)
        ht = packager.package_task(
            db=db,
            job_id=str(job.id),
            project_id=str(project.id),
            owner_id=str(user.id),
            task_slug="task_001_shout",
            repo_path=repo_path,
            repo_slug="pallets/click",
            license_spdx="BSD-3-Clause",
            base_commit=sha,
            candidate=cand,
            spec=spec,
            patch=patch,
            test_suite=suite,
        )
        db.commit()

        assert ht.status == "packaged"
        assert ht.lint_passed is True
        assert ht.lint_report_json["sdk_valid"] is True
        assert ht.lint_report_json["findings"] == []
        pkg_dir = Path(ht.package_dir)
        assert (pkg_dir / "instruction.md").is_file()
        assert (pkg_dir / "task.toml").is_file()
        assert (pkg_dir / "environment" / "Dockerfile").is_file()
        assert (pkg_dir / "solution" / "solve.sh").is_file()
        assert (pkg_dir / "solution" / "reference.patch").is_file()
        assert (pkg_dir / "tests" / "test.sh").is_file()
        assert (pkg_dir / "tests" / "fail_to_pass.json").is_file()
        assert (pkg_dir / "tests" / "pass_to_pass.json").is_file()
        assert (pkg_dir / "tests" / "test_shout.py").is_file()
        assert not (pkg_dir / "environment" / "repo" / ".git").exists()
        assert not (pkg_dir / "environment" / "repo" / "tests" / "test_shout.py").exists()
        assert b"\r" not in (pkg_dir / "solution" / "solve.sh").read_bytes()
        assert b"\r" not in (pkg_dir / "tests" / "test.sh").read_bytes()
        assert check_visibility_separation(pkg_dir) == []

        user_id, role, job_id, task_id = str(user.id), user.role, str(job.id), str(ht.id)

    app = create_app(cfg)
    client = TestClient(app)
    token = create_access_token(user_id, username="p13user", role=role, settings=cfg)
    headers = {"Authorization": f"Bearer {token}"}

    r_list = client.get(f"/api/jobs/{job_id}/harbor-tasks", headers=headers)
    assert r_list.status_code == 200
    assert r_list.json()["total"] == 1
    assert r_list.json()["harbor_tasks"][0]["lint_passed"] is True

    r_one = client.get(f"/api/jobs/{job_id}/harbor-tasks/{task_id}", headers=headers)
    assert r_one.status_code == 200
    assert r_one.json()["status"] == "packaged"


def test_visibility_checker_rejects_leaks(tmp_path: Path):
    task_dir = tmp_path / "leaky"
    (task_dir / "environment" / "repo" / ".git").mkdir(parents=True)
    (task_dir / "instruction.md").write_text("See /solution/solve.sh\n", encoding="utf-8")
    (task_dir / "environment" / "Dockerfile").write_text("COPY solution/solve.sh /tmp\r\n", encoding="utf-8")
    errs = check_visibility_separation(task_dir)
    assert len(errs) >= 4


def test_packager_audit_baseline_integrity_version_immutability_collisions_and_determinism(
    tmp_path: Path, env_db
):
    cfg = env_db
    repo_path, sha = _seed_clean_repo(tmp_path)

    # 1. Strict task.toml metadata validation (no fabricated defaults)
    with pytest.raises(HarborPackagingError):
        build_task_toml(
            task_slug="t",
            title="t",
            repo_slug="pallets/click",
            base_commit="short",
            license_spdx="BSD-3-Clause",
            subsystem="mini",
            settings=cfg,
        )
    with pytest.raises(HarborPackagingError):
        build_task_toml(
            task_slug="t",
            title="t",
            repo_slug="evil/repo",
            base_commit="a" * 40,
            license_spdx="BSD-3-Clause",
            subsystem="mini",
            settings=cfg,
        )

    diff_text = (
        "diff --git a/src/mini/__init__.py b/src/mini/__init__.py\n"
        "--- a/src/mini/__init__.py\n"
        "+++ b/src/mini/__init__.py\n"
        "@@ -1,2 +1,4 @@\n"
        " def echo(val: str) -> str:\n"
        "     return val\n"
        "+def shout(val: str) -> str:\n"
        "+    return val.upper()\n"
    )
    solve_sh = render_solve_sh(diff_text)
    feature_test = "from mini import shout\n\ndef test_shout_basic():\n    assert shout('hi') == 'HI'\n"
    test_sh = render_harbor_test_sh(
        fail_to_pass=["tests/test_shout.py::test_shout_basic"],
        pass_to_pass=["tests/test_basic.py::test_echo"],
        feature_test_files=["tests/test_shout.py"],
    )
    instr_md = "# Add shout formatter\n\nImplement `shout(val: str) -> str`.\n"

    with get_db() as db:
        user = UserRepository.create(db, username="p13audit", hashed_password=hash_password("Pass123456!"), role="operator", email="p13audit@example.com")
        repo_row = RepositoryRegistry.upsert_allowlisted(
            db, slug="pallets/click", owner_name="pallets", repo_name="click",
            remote_url="https://github.com/pallets/click.git", language="python",
            package_manager="pip", test_runner="pytest", license_spdx="BSD-3-Clause",
        )
        project = ProjectRepository.create(db, owner_id=str(user.id), repository_id=str(repo_row.id), name="P13 Audit", target_task_count=5)
        snap = SnapshotRepository.create(db, repository_id=str(repo_row.id), git_ref="main", commit_sha=sha, is_clean=True)
        job = JobRepository.create(db, project_id=str(project.id), owner_id=str(user.id), snapshot_id=str(snap.id))
        cand = TaskRepository.create_candidate(
            db, job_id=str(job.id), snapshot_id=str(snap.id), title="Add shout formatter",
            target_subsystem="mini", task_type="feature", proposal_summary="Add shout",
            target_files_json=["src/mini/__init__.py"], novelty_status="verified_novel", rank_score=0.9,
        )
        store = ArtifactStore.from_settings(cfg)
        instr_art = store.store_bytes(db, owner_id=str(user.id), artifact_type="feature_spec", logical_name="instruction.md", data=instr_md.encode("utf-8"), media_type="text/markdown", project_id=str(project.id), job_id=str(job.id))
        spec = TaskRepository.create_specification(db, candidate_id=str(cand.id), version=1, instruction_md_artifact_id=str(instr_art.id), leakage_check_passed=True, lint_status="passed", immutable_locked=True, content_sha256="a" * 64)
        patch_art = store.store_bytes(db, owner_id=str(user.id), artifact_type="reference_patch", logical_name="reference.patch", data=diff_text.encode("utf-8"), media_type="text/x-diff", project_id=str(project.id), job_id=str(job.id))
        solve_art = store.store_bytes(db, owner_id=str(user.id), artifact_type="solve_script", logical_name="solve.sh", data=solve_sh.encode("utf-8"), media_type="text/x-shellscript", project_id=str(project.id), job_id=str(job.id))
        patch = TaskRepository.create_reference_patch(db, spec_id=str(spec.id), snapshot_id=str(snap.id), base_commit=sha, patch_artifact_id=str(patch_art.id), solve_sh_artifact_id=str(solve_art.id), patch_sha256=hashlib.sha256(diff_text.encode("utf-8")).hexdigest(), files_changed_json=["src/mini/__init__.py"], lines_added=2, git_apply_clean=True, sast_passed=True, verification_status="passed")
        tbundle_art = store.store_bytes(db, owner_id=str(user.id), artifact_type="test_suite", logical_name="bundle.json", data=json.dumps({"test_files": {"tests/test_shout.py": feature_test}}).encode("utf-8"), media_type="application/json", project_id=str(project.id), job_id=str(job.id))
        tsh_art = store.store_bytes(db, owner_id=str(user.id), artifact_type="verifier_script", logical_name="test.sh", data=test_sh.encode("utf-8"), media_type="text/x-shellscript", project_id=str(project.id), job_id=str(job.id))
        suite = TaskRepository.create_test_suite(db, patch_id=str(patch.id), fail_to_pass_json=["tests/test_shout.py::test_shout_basic"], pass_to_pass_json=["tests/test_basic.py::test_echo"], test_files_artifact_id=str(tbundle_art.id), test_sh_artifact_id=str(tsh_art.id), offline_policy_passed=True, differential_status="passed")

        packager = HarborPackager(settings=cfg)
        v1 = packager.package_task(
            db=db, job_id=str(job.id), project_id=str(project.id), owner_id=str(user.id),
            task_slug="task_001_shout", repo_path=repo_path, repo_slug="pallets/click",
            license_spdx="BSD-3-Clause", base_commit=sha, candidate=cand, spec=spec, patch=patch, test_suite=suite,
        )
        v2 = packager.package_task(
            db=db, job_id=str(job.id), project_id=str(project.id), owner_id=str(user.id),
            task_slug="task_001_shout", repo_path=repo_path, repo_slug="pallets/click",
            license_spdx="BSD-3-Clause", base_commit=sha, candidate=cand, spec=spec, patch=patch, test_suite=suite,
        )
        db.commit()

        # 2. Version immutability & deterministic archive checksum
        assert v1.task_version == 1 and v2.task_version == 2
        assert Path(v1.package_dir).is_dir() and Path(v2.package_dir).is_dir()
        assert v1.package_dir != v2.package_dir
        assert v1.package_checksum_sha256 == v2.package_checksum_sha256

        # 3. Baseline test collision rejected without deleting baseline test
        collide_art = store.store_bytes(db, owner_id=str(user.id), artifact_type="test_suite", logical_name="collide.json", data=json.dumps({"test_files": {"tests/test_basic.py": feature_test}}).encode("utf-8"), media_type="application/json", project_id=str(project.id), job_id=str(job.id))
        collide_suite = TaskRepository.create_test_suite(db, patch_id=str(patch.id), version=2, fail_to_pass_json=["tests/test_basic.py::test_shout_basic"], pass_to_pass_json=[], test_files_artifact_id=str(collide_art.id), test_sh_artifact_id=str(tsh_art.id), offline_policy_passed=True, differential_status="passed")
        with pytest.raises(HarborPackagingError, match="collides"):
            packager.package_task(
                db=db, job_id=str(job.id), project_id=str(project.id), owner_id=str(user.id),
                task_slug="task_001_collide", repo_path=repo_path, repo_slug="pallets/click",
                license_spdx="BSD-3-Clause", base_commit=sha, candidate=cand, spec=spec, patch=patch, test_suite=collide_suite,
            )

        # 4. Dirty baseline checkout rejected
        (repo_path / "untracked.txt").write_text("dirty\n", encoding="utf-8")
        with pytest.raises(HarborPackagingError, match="dirty"):
            packager.package_task(
                db=db, job_id=str(job.id), project_id=str(project.id), owner_id=str(user.id),
                task_slug="task_001_dirty", repo_path=repo_path, repo_slug="pallets/click",
                license_spdx="BSD-3-Clause", base_commit=sha, candidate=cand, spec=spec, patch=patch, test_suite=suite,
            )


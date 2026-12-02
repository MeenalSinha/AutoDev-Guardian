"""Tests for Phase 15 MutationTester: AST operators, classifier, weak tests & Docker runs."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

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
from services.execution_runner import ContainerExecutionResult, ExecutionRunner
from services.quality.mutation_classifier import (
    classify_mutant_execution,
    compute_mutation_kill_rate,
)
from services.quality.mutation_operators import (
    generate_mutants_for_patched_workspace,
    parse_diff_added_lines,
)
from services.quality.mutation_tester import MutationTester
from services.quality.schemas import MutantSpec


def _git(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _docker_available(image_ref: str) -> bool:
    try:
        import docker

        client = docker.from_env()
        client.ping()
        client.images.get(image_ref)
        client.close()
        return True
    except Exception:
        return False


def _seed_pkg(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "mut_pkg"
    (repo / "src" / "mini").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["flit_core>=3.2,<5"]\nbuild-backend = "flit_core.buildapi"\n'
        '[project]\nname = "mini"\nversion = "0.1.0"\ndescription = "Minimal test package"\n',
        encoding="utf-8",
        newline="\n",
    )
    (repo / "src" / "mini" / "__init__.py").write_text(
        "def echo(x: str) -> str:\n    return x\n",
        encoding="utf-8",
        newline="\n",
    )
    (repo / "tests" / "test_base.py").write_text(
        "from mini import echo\ndef test_base():\n    assert echo('a') == 'a'\n",
        encoding="utf-8",
        newline="\n",
    )
    _git(["init", "-b", "main"], repo)
    _git(["config", "user.email", "ci@example.com"], repo)
    _git(["config", "user.name", "CI"], repo)
    _git(["add", "."], repo)
    _git(["commit", "-m", "baseline"], repo)
    return repo, _git(["rev-parse", "HEAD"], repo)


def test_deterministic_patch_scoped_operators() -> None:
    diff_text = (
        "diff --git a/src/mini/feat.py b/src/mini/feat.py\n"
        "--- a/src/mini/feat.py\n"
        "+++ b/src/mini/feat.py\n"
        "@@ -1,2 +1,8 @@\n"
        " def existing():\n"
        "     return True\n"
        "+def validate_limit(n: int) -> int:\n"
        "+    if n <= 0:\n"
        "+        raise ValueError('must be positive')\n"
        "+    return n * 2\n"
    )
    changed = parse_diff_added_lines(diff_text)
    assert changed == {"src/mini/feat.py": {3, 4, 5, 6}}

    import tempfile

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "src" / "mini").mkdir(parents=True)
        (root / "src" / "mini" / "feat.py").write_text(
            "def existing():\n"
            "    return True\n"
            "def validate_limit(n: int) -> int:\n"
            "    if n <= 0:\n"
            "        raise ValueError('must be positive')\n"
            "    return n * 2\n",
            encoding="utf-8",
        )
        m1 = generate_mutants_for_patched_workspace(
            patched_repo_dir=root,
            diff_text=diff_text,
            operators=["bool_invert", "cmp_reverse", "return_none", "const_tweak", "guard_remove"],
            max_attempts=6,
            seed=42,
        )
        m2 = generate_mutants_for_patched_workspace(
            patched_repo_dir=root,
            diff_text=diff_text,
            operators=["bool_invert", "cmp_reverse", "return_none", "const_tweak", "guard_remove"],
            max_attempts=6,
            seed=42,
        )
        assert len(m1) >= 4
        assert [x.mutant_id for x in m1] == [x.mutant_id for x in m2]
        assert all(x.symbol_name == "validate_limit" for x in m1)
        assert all(x.syntax_valid for x in m1)


def test_classifier_excludes_infra_invalid_equiv_and_null_denom() -> None:
    base_spec = MutantSpec(
        mutant_id="m1", operator_id="cmp_reverse", file_path="a.py", symbol_name="fn",
        line_number=10, original_snippet="x > 0", mutated_snippet="x <= 0",
        mutated_source="def fn(): pass\n", mutated_source_sha256="0" * 64, syntax_valid=True,
    )
    infra = classify_mutant_execution(
        mutant=base_spec,
        run_res=ContainerExecutionResult(
            classification="INFRASTRUCTURE_ERROR", exit_code=None, stdout="", stderr="daemon error", duration_sec=0.5
        ),
        junit_bytes=b"",
    )
    assert infra.classification == "INFRASTRUCTURE_ERROR"

    invalid = classify_mutant_execution(
        mutant=MutantSpec(
            mutant_id="m2", operator_id="const_tweak", file_path="a.py", symbol_name="fn",
            line_number=10, original_snippet="a", mutated_snippet="b",
            mutated_source="def broken(:", mutated_source_sha256="1" * 64, syntax_valid=False, equivalent_evidence="SyntaxError",
        ),
        run_res=ContainerExecutionResult(classification="SUCCESS", exit_code=0, stdout="", stderr="", duration_sec=0.0),
        junit_bytes=b"",
    )
    assert invalid.classification == "INVALID"

    install_fail = classify_mutant_execution(
        mutant=base_spec,
        run_res=ContainerExecutionResult(
            classification="SUCCESS",
            exit_code=0,
            stdout="__RTF_MUTANT_INSTALL_FAILED__=1\n__RTF_MUTANT_RC__=2\n",
            stderr="metadata-generation-failed",
            duration_sec=1.0,
        ),
        junit_bytes=b"",
    )
    assert install_fail.classification == "INVALID"

    timed = classify_mutant_execution(
        mutant=base_spec,
        run_res=ContainerExecutionResult(classification="TIMED_OUT", exit_code=137, stdout="", stderr="", duration_sec=120.0),
        junit_bytes=b"",
    )
    assert timed.classification == "TIMED_OUT"

    # When only INVALID + INFRASTRUCTURE_ERROR exist, denominator is 0 -> kill_rate MUST be None (never 1.0)
    assert compute_mutation_kill_rate([infra, invalid, timed]) is None

    killed = classify_mutant_execution(
        mutant=base_spec,
        run_res=ContainerExecutionResult(classification="SUCCESS", exit_code=0, stdout="__RTF_MUTANT_RC__=1", stderr="", duration_sec=1.0),
        junit_bytes=b'<testsuite tests="2" failures="1" errors="0" skipped="0"></testsuite>',
    )
    survived = classify_mutant_execution(
        mutant=base_spec,
        run_res=ContainerExecutionResult(classification="SUCCESS", exit_code=0, stdout="__RTF_MUTANT_RC__=0", stderr="", duration_sec=1.0),
        junit_bytes=b'<testsuite tests="2" failures="0" errors="0" skipped="0"></testsuite>',
    )
    assert killed.classification == "KILLED"
    assert survived.classification == "SURVIVED"
    assert compute_mutation_kill_rate([killed, survived, infra, invalid]) == 0.5


def test_mutation_tester_real_docker_strong_vs_weak_tests(tmp_path: Path) -> None:
    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{(tmp_path / 'p15_mut.db').as_posix()}",
            "data_root": (tmp_path / "data").as_posix(),
            "jwt_secret_key": "p15-mut-jwt-secret-key-at-least-32chars!",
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
        repo_path, commit_sha = _seed_pkg(tmp_path)
        diff_text = (
            "diff --git a/src/mini/__init__.py b/src/mini/__init__.py\n"
            "--- a/src/mini/__init__.py\n"
            "+++ b/src/mini/__init__.py\n"
            "@@ -1,2 +1,7 @@\n"
            " def echo(x: str) -> str:\n"
            "     return x\n"
            "+\n"
            "+def score_positive(n: int) -> int:\n"
            "+    if n <= 0:\n"
            "+        raise ValueError('positive required')\n"
            "+    return n * 10\n"
        )
        strong_test = (
            "import pytest\n"
            "def test_score_positive():\n"
            "    from mini import score_positive\n"
            "    assert score_positive(3) == 30\n"
            "    with pytest.raises(ValueError):\n"
            "        score_positive(0)\n"
        )
        weak_test = (
            "def test_score_tautology():\n"
            "    from mini import score_positive\n"
            "    assert callable(score_positive)\n"
        )
        store = ArtifactStore.from_settings(cfg)
        with get_db() as db:
            user = UserRepository.create(
                db, username="m15", email="m15@example.com", hashed_password="x", role="operator"
            )
            repo = RepositoryRegistry.upsert_allowlisted(
                db, slug="pallets/click", owner_name="pallets", repo_name="click",
                remote_url="https://github.com/pallets/click.git", language="python",
                package_manager="pip", test_runner="pytest", license_spdx="BSD-3-Clause",
            )
            proj = ProjectRepository.create(db, owner_id=str(user.id), repository_id=str(repo.id), name="mut15")
            snap = SnapshotRepository.create(db, repository_id=str(repo.id), git_ref="main", commit_sha=commit_sha, is_clean=True)
            job = JobRepository.create(db, project_id=str(proj.id), owner_id=str(user.id), snapshot_id=str(snap.id))
            cand = TaskRepository.create_candidate(
                db, job_id=str(job.id), snapshot_id=str(snap.id),
                title="Add score_positive", target_subsystem="mini", task_type="feature",
                proposal_summary="Add score_positive helper.", target_files_json=["src/mini/__init__.py"],
                novelty_status="verified_novel", rank_score=0.9,
            )
            spec_art = store.store_bytes(
                db, owner_id=str(user.id), artifact_type="feature_spec",
                logical_name="i.md", data=b"# Add score_positive\n", project_id=str(proj.id), job_id=str(job.id),
            )
            spec = TaskRepository.create_specification(
                db, candidate_id=str(cand.id), version=1, instruction_md_artifact_id=str(spec_art.id),
                leakage_check_passed=True, lint_status="passed", clarity_score=0.9, immutable_locked=True,
                content_sha256=hashlib.sha256(b"i").hexdigest(),
            )
            p_art = store.store_bytes(
                db, owner_id=str(user.id), artifact_type="reference_patch",
                logical_name="p.diff", data=diff_text.encode("utf-8"), project_id=str(proj.id), job_id=str(job.id),
            )
            patch = TaskRepository.create_reference_patch(
                db, spec_id=str(spec.id), snapshot_id=str(snap.id), version=1, base_commit=commit_sha,
                patch_artifact_id=str(p_art.id), patch_sha256=hashlib.sha256(diff_text.encode()).hexdigest(),
                git_apply_clean=True, sast_passed=True, verification_status="passed",
                files_changed_json=["src/mini/__init__.py"], lines_added=5,
            )

            t_strong_art = store.store_bytes(
                db, owner_id=str(user.id), artifact_type="test_suite", logical_name="strong.json",
                data=json.dumps({"test_files": {"tests/test_feat.py": strong_test}}).encode(),
                project_id=str(proj.id), job_id=str(job.id),
            )
            suite_strong = TaskRepository.create_test_suite(
                db, patch_id=str(patch.id), version=1,
                fail_to_pass_json=["tests/test_feat.py::test_score_positive"],
                pass_to_pass_json=["tests/test_base.py::test_base"],
                test_files_artifact_id=str(t_strong_art.id),
                test_suite_sha256=hashlib.sha256(strong_test.encode()).hexdigest(),
                offline_policy_passed=True, differential_status="passed",
            )
            ht_strong = TaskRepository.create_harbor_task(
                db, job_id=str(job.id), candidate_id=str(cand.id), test_suite_id=str(suite_strong.id),
                task_slug="strong-task", task_version=1, base_commit=commit_sha,
                status="packaged", lint_passed=True, package_checksum_sha256="a" * 64,
            )

            t_weak_art = store.store_bytes(
                db, owner_id=str(user.id), artifact_type="test_suite", logical_name="weak.json",
                data=json.dumps({"test_files": {"tests/test_weak.py": weak_test}}).encode(),
                project_id=str(proj.id), job_id=str(job.id),
            )
            suite_weak = TaskRepository.create_test_suite(
                db, patch_id=str(patch.id), version=2,
                fail_to_pass_json=["tests/test_weak.py::test_score_tautology"],
                pass_to_pass_json=["tests/test_base.py::test_base"],
                test_files_artifact_id=str(t_weak_art.id),
                test_suite_sha256=hashlib.sha256(weak_test.encode()).hexdigest(),
                offline_policy_passed=True, differential_status="passed",
            )
            ht_weak = TaskRepository.create_harbor_task(
                db, job_id=str(job.id), candidate_id=str(cand.id), test_suite_id=str(suite_weak.id),
                task_slug="weak-task", task_version=1, base_commit=commit_sha,
                status="packaged", lint_passed=True, package_checksum_sha256="b" * 64,
            )
            ids = (str(snap.id), str(job.id), str(proj.id), str(user.id))
            db.commit()

        tester = MutationTester(settings=cfg)
        rep_strong = tester.evaluate_task(
            db_session_factory=get_db, harbor_task=ht_strong, repo_path=repo_path,
            snapshot_id=ids[0], job_id=ids[1], project_id=ids[2], owner_id=ids[3],
        )
        assert rep_strong.valid_mutants >= 2
        assert rep_strong.accepted is True
        assert rep_strong.mutation_kill_rate is not None and rep_strong.mutation_kill_rate >= 0.75
        assert rep_strong.report_json_artifact_id and rep_strong.report_md_artifact_id

        rep_weak = tester.evaluate_task(
            db_session_factory=get_db, harbor_task=ht_weak, repo_path=repo_path,
            snapshot_id=ids[0], job_id=ids[1], project_id=ids[2], owner_id=ids[3],
        )
        assert rep_weak.accepted is False
        assert rep_weak.survived_mutants >= 2
        assert len(rep_weak.weak_test_areas) >= 2
    finally:
        dispose_database()
        reset_settings_cache()

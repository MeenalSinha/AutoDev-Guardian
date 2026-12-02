"""Tests for Phase 14 bounded HarborValidationRepairService & immutability."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx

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
from services.differential_validator import (
    DifferentialRunMetrics,
    DifferentialValidationResult,
    render_harbor_test_sh,
)
from services.harbor_container_cleanup import CLEANUP_CLEANED, ContainerCleanupReport
from services.harbor_packager import HarborPackager
from services.harbor_repair import HarborValidationRepairService
from services.harbor_validator import HarborTaskValidationOutcome
from services.llm import LLMGateway
from services.patch_generator import PatchVerifier
from services.patch_verifier import render_solve_sh
from services.repo_intelligence.indexer import RepositoryIntelligenceService


def _git(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _seed_mini_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "mini_repair_repo"
    (repo / "src" / "mini_rep").mkdir(parents=True)
    (repo / "src" / "mini_rep" / "__init__.py").write_text(
        'def echo(msg: str) -> str:\n    return msg\n',
        encoding="utf-8",
        newline="\n",
    )
    (repo / "tests").mkdir()
    (repo / "tests" / "test_echo.py").write_text(
        "from mini_rep import echo\n\ndef test_echo():\n    assert echo('hi') == 'hi'\n",
        encoding="utf-8",
        newline="\n",
    )
    _git(["init"], repo)
    _git(["config", "user.email", "ci@example.com"], repo)
    _git(["config", "user.name", "CI"], repo)
    _git(["add", "."], repo)
    _git(["commit", "-m", "baseline"], repo)
    return repo, _git(["rev-parse", "HEAD"], repo)


def _setup_repair_env(tmp_path: Path, monkeypatch, *, max_repairs: int = 2):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'p14_repair.db').as_posix()}")
    monkeypatch.setenv("DATA_ROOT", (tmp_path / "data").as_posix())
    monkeypatch.setenv("ARTIFACT_STORAGE_ROOT", (tmp_path / "artifacts").as_posix())
    monkeypatch.setenv("HARBOR_ORACLE_MAX_REPAIR_ATTEMPTS", str(max_repairs))
    monkeypatch.setenv("AI_API_KEY", "test-key")
    monkeypatch.setenv("AI_PROVIDER", "openai")
    monkeypatch.setenv("AI_MODEL", "gpt-4o-mini")
    reset_settings_cache()
    cfg = load_settings()
    configure_database(cfg)
    create_tables()
    return cfg


def test_classify_failure_prohibits_repair_on_crash_null_and_bad_nop() -> None:
    clean_cleanup = ContainerCleanupReport(status=CLEANUP_CLEANED)
    nop_ok = HarborTaskValidationOutcome(
        harbor_task_id="t1", task_slug="s1", task_version=1, mode="nop",
        status="passed", passed=True, reward=0.0, exception_type=None,
        failure_case=None, reason="ok", validation_run_id="r1",
        harbor_run_id="run1", harbor_trial_id="tr1", cleanup_report=clean_cleanup,
        output_dir=Path("/tmp/x"),
    )
    nop_bad = HarborTaskValidationOutcome(
        harbor_task_id="t1", task_slug="s1", task_version=1, mode="nop",
        status="failed", passed=False, reward=1.0, exception_type="Case_A",
        failure_case="Case_A_feature_already_exists_or_weak_tests", reason="bad",
        validation_run_id="r1", harbor_run_id="run1", harbor_trial_id="tr1",
        cleanup_report=clean_cleanup, output_dir=Path("/tmp/x"),
    )
    oracle_crash = HarborTaskValidationOutcome(
        harbor_task_id="t1", task_slug="s1", task_version=1, mode="oracle",
        status="crashed", passed=False, reward=None, exception_type="VerifierOutputParseError",
        failure_case="harbor_exception", reason="crash", validation_run_id="r2",
        harbor_run_id="run2", harbor_trial_id="tr2", cleanup_report=clean_cleanup,
        output_dir=Path("/tmp/y"),
    )
    oracle_feat_fail = HarborTaskValidationOutcome(
        harbor_task_id="t1", task_slug="s1", task_version=1, mode="oracle",
        status="failed", passed=False, reward=0.0, exception_type=None,
        failure_case="oracle_feature_failure", reason="f2p failed", validation_run_id="r2",
        harbor_run_id="run2", harbor_trial_id="tr2", cleanup_report=clean_cleanup,
        output_dir=Path("/tmp/y"),
    )

    assert HarborValidationRepairService.classify_failure(
        nop_outcome=nop_bad, oracle_outcome=oracle_feat_fail
    ).eligible is False
    assert HarborValidationRepairService.classify_failure(
        nop_outcome=nop_ok, oracle_outcome=oracle_crash
    ).eligible is False
    assert HarborValidationRepairService.classify_failure(
        nop_outcome=nop_ok, oracle_outcome=oracle_feat_fail
    ).eligible is True


def test_repair_creates_immutable_v2_and_preserves_v1_and_caps_attempts(
    tmp_path: Path, monkeypatch
) -> None:
    cfg = _setup_repair_env(tmp_path, monkeypatch, max_repairs=2)
    repo_path, commit_sha = _seed_mini_repo(tmp_path)

    repaired_diff = (
        "diff --git a/src/mini_rep/__init__.py b/src/mini_rep/__init__.py\n"
        "--- a/src/mini_rep/__init__.py\n"
        "+++ b/src/mini_rep/__init__.py\n"
        "@@ -1,2 +1,5 @@\n"
        " def echo(msg: str) -> str:\n"
        "     return msg\n"
        "+\n"
        "+def shout(msg: str) -> str:\n"
        "+    return msg.upper()\n"
    )
    bad_v1_diff = (
        "diff --git a/src/mini_rep/__init__.py b/src/mini_rep/__init__.py\n"
        "--- a/src/mini_rep/__init__.py\n"
        "+++ b/src/mini_rep/__init__.py\n"
        "@@ -1,2 +1,5 @@\n"
        " def echo(msg: str) -> str:\n"
        "     return msg\n"
        "+\n"
        "+def shout(msg: str) -> str:\n"
        "+    return msg\n"
    )

    try:
        with get_db() as db:
            user = UserRepository.create(
                db, email="rep14@example.com", username="rep14", hashed_password="x", role="operator"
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
                db, owner_id=str(user.id), repository_id=str(repo.id), name="rep14-proj"
            )
            snap = SnapshotRepository.create(
                db, repository_id=str(repo.id), git_ref="main", commit_sha=commit_sha, is_clean=True
            )
            job = JobRepository.create(
                db, project_id=str(proj.id), owner_id=str(user.id), snapshot_id=str(snap.id)
            )
            intel = RepositoryIntelligenceService(settings=cfg).build_snapshot_index(
                repo_path=repo_path, repo_slug="pallets/click", commit_sha=commit_sha,
                db=db, snapshot_id=str(snap.id), project_id=str(proj.id),
                job_id=str(job.id), owner_id=str(user.id),
            )
            cand = TaskRepository.create_candidate(
                db, job_id=str(job.id), snapshot_id=str(snap.id),
                title="Add shout", target_subsystem="mini_rep", task_type="feature",
                proposal_summary="Add shout(msg) returning uppercase msg.",
                target_files_json=["src/mini_rep/__init__.py"],
                novelty_status="verified_novel", rank_score=0.9,
            )
            store = ArtifactStore.from_settings(cfg)
            spec_md = "# Add shout\n\nAdd `shout(msg: str) -> str` returning `msg.upper()`.\n"
            spec_art = store.store_bytes(
                db, owner_id=str(user.id), artifact_type="feature_spec",
                logical_name="instruction.md", data=spec_md.encode("utf-8"),
                project_id=str(proj.id), job_id=str(job.id),
            )
            spec = TaskRepository.create_specification(
                db, candidate_id=str(cand.id), version=1,
                instruction_md_artifact_id=str(spec_art.id),
                leakage_check_passed=True, lint_status="passed", clarity_score=0.95,
                immutable_locked=True, content_sha256=hashlib.sha256(spec_md.encode("utf-8")).hexdigest(),
            )
            patch_art = store.store_bytes(
                db, owner_id=str(user.id), artifact_type="reference_patch",
                logical_name="v1.diff", data=bad_v1_diff.encode("utf-8"),
                project_id=str(proj.id), job_id=str(job.id),
            )
            solve_art = store.store_bytes(
                db, owner_id=str(user.id), artifact_type="verifier_script",
                logical_name="solve_v1.sh", data=render_solve_sh(bad_v1_diff).encode("utf-8"),
                project_id=str(proj.id), job_id=str(job.id),
            )
            patch_v1 = TaskRepository.create_reference_patch(
                db, spec_id=str(spec.id), snapshot_id=str(snap.id), version=1,
                base_commit=commit_sha, patch_artifact_id=str(patch_art.id),
                solve_sh_artifact_id=str(solve_art.id), patch_sha256=hashlib.sha256(bad_v1_diff.encode("utf-8")).hexdigest(),
                git_apply_clean=True, sast_passed=True, verification_status="passed",
                files_changed_json=["src/mini_rep/__init__.py"],
            )
            tests_bundle = {"test_files": {"tests/test_shout.py": "from mini_rep import shout\ndef test_shout():\n    assert shout('hi') == 'HI'\n"}}
            tests_art = store.store_bytes(
                db, owner_id=str(user.id), artifact_type="test_suite",
                logical_name="tests.json", data=json.dumps(tests_bundle).encode("utf-8"),
                project_id=str(proj.id), job_id=str(job.id),
            )
            sh_art = store.store_bytes(
                db, owner_id=str(user.id), artifact_type="verifier_script",
                logical_name="test.sh",
                data=render_harbor_test_sh(
                    fail_to_pass=["tests/test_shout.py"],
                    pass_to_pass=["tests/test_echo.py"],
                    feature_test_files=["tests/test_shout.py"],
                ).encode("utf-8"),
                project_id=str(proj.id), job_id=str(job.id),
            )
            suite_v1 = TaskRepository.create_test_suite(
                db, patch_id=str(patch_v1.id), version=1,
                fail_to_pass_json=["tests/test_shout.py"], pass_to_pass_json=["tests/test_echo.py"],
                test_files_artifact_id=str(tests_art.id), test_sh_artifact_id=str(sh_art.id),
                test_suite_sha256=hashlib.sha256(b"t1").hexdigest(),
                offline_policy_passed=True, differential_status="passed",
            )
            ht_v1 = HarborPackager(settings=cfg).package_task(
                db=db, job_id=str(job.id), project_id=str(proj.id), owner_id=str(user.id),
                task_slug="click-shout", repo_path=repo_path, repo_slug="pallets/click",
                license_spdx="BSD-3-Clause", base_commit=commit_sha,
                candidate=cand, spec=spec, patch=patch_v1, test_suite=suite_v1,
            )
            v1_id = str(ht_v1.id)
            v1_checksum = str(ht_v1.package_checksum_sha256)
            user_id, proj_id, job_id, snap_id, index_id = (
                str(user.id), str(proj.id), str(job.id), str(snap.id), str(intel.index_id)
            )
            db.commit()

        # Fake LLM transport emits ImplementationPlanPayload then GeneratedReferencePatchPayload
        def _handler(request: httpx.Request) -> httpx.Response:
            req_body = request.content.decode("utf-8", errors="replace")
            if "unified_diff" in req_body:
                content = json.dumps({
                    "unified_diff": repaired_diff,
                    "rationale": "Fix uppercase shout return implementation",
                    "modified_files": ["src/mini_rep/__init__.py"],
                })
            else:
                content = json.dumps({
                    "summary": "Implement shout(msg) returning uppercase msg cleanly.",
                    "target_files": ["src/mini_rep/__init__.py"],
                    "symbols_to_modify": [],
                    "new_symbols": ["shout"],
                    "step_by_step_changes": ["Add shout function returning msg.upper()"],
                    "edge_cases": ["empty string"],
                    "backward_compatibility_notes": ["echo remains unchanged"],
                })
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-rep",
                    "model": "gpt-4o-mini",
                    "choices": [{
                        "index": 0,
                        "message": {"role": "assistant", "content": content},
                        "finish_reason": "stop",
                    }],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 20, "total_tokens": 40},
                },
            )

        gw = LLMGateway(settings=cfg, transport=httpx.MockTransport(_handler))

        # Stub DifferentialValidator so Docker isn't invoked in this unit test, and stub HarborValidator
        class _FakeValidator:
            def __init__(self):
                self.calls: list[tuple[int, str]] = []

            def validate_task(self, *, db_session_factory, harbor_task, mode, **kwargs):
                self.calls.append((int(harbor_task.task_version), mode))
                reward = 0.0 if mode == "nop" else 1.0
                return HarborTaskValidationOutcome(
                    harbor_task_id=str(harbor_task.id),
                    task_slug=harbor_task.task_slug,
                    task_version=int(harbor_task.task_version),
                    mode=mode,
                    status="passed",
                    passed=True,
                    reward=reward,
                    exception_type=None,
                    failure_case=None,
                    reason="ok",
                    validation_run_id=f"vr_{harbor_task.task_version}_{mode}",
                    harbor_run_id=f"run_{mode}",
                    harbor_trial_id=f"trial_{mode}",
                    cleanup_report=ContainerCleanupReport(status=CLEANUP_CLEANED),
                    output_dir=tmp_path,
                )

        fake_val = _FakeValidator()
        repair_svc = HarborValidationRepairService(gateway=gw, validator=fake_val, settings=cfg)
        repair_svc.diff_validator.validate_differential = lambda **kw: DifferentialValidationResult(
            passed=True,
            baseline_f2p=DifferentialRunMetrics(status="failed", passed=0, failed=1, errors=0, skipped=0, total=1),
            baseline_p2p=DifferentialRunMetrics(status="passed", passed=1, failed=0, errors=0, skipped=0, total=1),
            patched_f2p=DifferentialRunMetrics(status="passed", passed=1, failed=0, errors=0, skipped=0, total=1),
            patched_p2p=DifferentialRunMetrics(status="passed", passed=1, failed=0, errors=0, skipped=0, total=1),
            nop_reward=0.0,
            oracle_reward=1.0,
        )

        nop_v1 = HarborTaskValidationOutcome(
            harbor_task_id=v1_id, task_slug="click-shout", task_version=1, mode="nop",
            status="passed", passed=True, reward=0.0, exception_type=None,
            failure_case=None, reason="ok", validation_run_id="vr1_nop",
            harbor_run_id="r1_nop", harbor_trial_id="t1_nop",
            cleanup_report=ContainerCleanupReport(status=CLEANUP_CLEANED), output_dir=tmp_path,
        )
        oracle_v1_fail = HarborTaskValidationOutcome(
            harbor_task_id=v1_id, task_slug="click-shout", task_version=1, mode="oracle",
            status="failed", passed=False, reward=0.0, exception_type=None,
            failure_case="oracle_feature_failure", reason="shout returned lower",
            validation_run_id="vr1_ora", harbor_run_id="r1_ora", harbor_trial_id="t1_ora",
            cleanup_report=ContainerCleanupReport(status=CLEANUP_CLEANED), output_dir=tmp_path,
        )

        outcome = repair_svc.repair_and_revalidate(
            db_session_factory=get_db,
            harbor_task=ht_v1,
            nop_outcome=nop_v1,
            oracle_outcome=oracle_v1_fail,
            repo_path=repo_path,
            repo_slug="pallets/click",
            license_spdx="BSD-3-Clause",
            snapshot_id=snap_id,
            index_id=index_id,
            job_id=job_id,
            project_id=proj_id,
            owner_id=user_id,
            verify_in_docker=False,
        )
        assert outcome.repaired is True
        assert outcome.attempts_used == 1
        assert outcome.latest_harbor_task.task_version == 2
        assert fake_val.calls == [(2, "nop"), (2, "oracle")]

        # Verify v1 HarborTask remains completely untouched in DB
        with get_db() as db:
            all_tasks = TaskRepository.list_harbor_tasks_for_job(db, job_id)
            assert [t.task_version for t in all_tasks] == [2, 1]
            v1_row = [t for t in all_tasks if t.task_version == 1][0]
            assert v1_row.package_checksum_sha256 == v1_checksum
    finally:
        dispose_database()
        reset_settings_cache()

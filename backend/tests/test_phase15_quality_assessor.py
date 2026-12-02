"""Tests for Phase 15 QualityAssessor rubric & critical fail-closed overrides."""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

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
from services.quality.quality_assessor import QualityAssessor
from services.quality.schemas import MutationReportPayload


def _seed_quality_context(tmp_path: Path):
    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{(tmp_path / 'p15_qual.db').as_posix()}",
            "data_root": (tmp_path / "data").as_posix(),
            "jwt_secret_key": "p15-qual-jwt-secret-key-at-least-32chars!",
            "mutation_min_kill_rate": 0.60,
            "quality_min_acceptance_score": 0.70,
        }
    )
    configure_database(cfg)
    create_tables()
    sha = "a" * 40
    store = ArtifactStore.from_settings(cfg)
    with get_db() as db:
        u = UserRepository.create(db, username="q15", email="q15@example.com", hashed_password="x", role="operator")
        r = RepositoryRegistry.upsert_allowlisted(
            db, slug="pallets/click", owner_name="pallets", repo_name="click",
            remote_url="https://github.com/pallets/click.git", language="python",
            package_manager="pip", test_runner="pytest", license_spdx="BSD-3-Clause",
        )
        p = ProjectRepository.create(db, owner_id=str(u.id), repository_id=str(r.id), name="q15-proj")
        s = SnapshotRepository.create(db, repository_id=str(r.id), git_ref="8.5.1", commit_sha=sha, is_clean=True)
        j = JobRepository.create(db, project_id=str(p.id), owner_id=str(u.id), snapshot_id=str(s.id))
        cand = TaskRepository.create_candidate(
            db, job_id=str(j.id), snapshot_id=str(s.id),
            title="Add feature", target_subsystem="click.core", task_type="feature",
            proposal_summary="Clean feature", target_files_json=["src/click/core.py"],
            novelty_status="verified_novel", rank_score=0.92,
        )
        spec_art = store.store_bytes(
            db, owner_id=str(u.id), artifact_type="feature_spec", logical_name="i.md", data=b"# Spec\n",
            project_id=str(p.id), job_id=str(j.id),
        )
        spec = TaskRepository.create_specification(
            db, candidate_id=str(cand.id), version=1, instruction_md_artifact_id=str(spec_art.id),
            leakage_check_passed=True, lint_status="passed", clarity_score=0.92, immutable_locked=True,
            content_sha256=hashlib.sha256(b"# Spec\n").hexdigest(),
        )
        patch = TaskRepository.create_reference_patch(
            db, spec_id=str(spec.id), snapshot_id=str(s.id), version=1, base_commit=sha,
            patch_sha256="b" * 64, git_apply_clean=True, sast_passed=True,
            verification_status="passed", files_changed_json=["src/click/core.py"], lines_added=20,
        )
        suite = TaskRepository.create_test_suite(
            db, patch_id=str(patch.id), version=1,
            fail_to_pass_json=["t1", "t2", "t3"], pass_to_pass_json=["p1", "p2", "p3", "p4", "p5"],
            test_suite_sha256="c" * 64, offline_policy_passed=True, differential_status="passed",
        )
        ht = TaskRepository.create_harbor_task(
            db, job_id=str(j.id), candidate_id=str(cand.id), test_suite_id=str(suite.id),
            task_slug="click-q", task_version=1, base_commit=sha,
            status="packaged", lint_passed=True, package_checksum_sha256="d" * 64,
        )
        nop = TaskRepository.record_validation_run(
            db, harbor_task_id=str(ht.id), job_id=str(j.id), mode="nop",
            harbor_version="0.25.0", cli_command="harbor run", status="passed", reward=0.0,
        )
        ora = TaskRepository.record_validation_run(
            db, harbor_task_id=str(ht.id), job_id=str(j.id), mode="oracle",
            harbor_version="0.25.0", cli_command="harbor run", status="passed", reward=1.0,
        )
        db.commit()
        return cfg, sha, ht, nop, ora


def test_quality_assessor_accepts_complete_evidence_and_overrides_on_critical_failures(
    tmp_path: Path,
) -> None:
    cfg, sha, ht, nop, ora = _seed_quality_context(tmp_path)
    assessor = QualityAssessor(settings=cfg)
    try:
        mut_ok = MutationReportPayload(
            harbor_task_id=str(ht.id), task_slug=ht.task_slug, base_commit=sha,
            reference_patch_sha256="b" * 64, feature_test_suite_sha256="c" * 64,
            mutation_engine_version="1.0.0", operator_version="1.0.0",
            threshold_version="project-calibrated-v1", mutation_seed=1,
            total_attempts=4, valid_mutants=4, killed_mutants=3, survived_mutants=1,
            invalid_mutants=0, equivalent_mutants=0, timed_out_mutants=0,
            infra_error_mutants=0, unresolved_mutants=0,
            mutation_kill_rate=0.75, threshold=0.60, accepted=True,
        )
        with get_db() as db:
            db_ht = db.merge(ht)
            db_nop = db.merge(nop)
            db_ora = db.merge(ora)
            res = assessor.assess_task(
                db=db, harbor_task=db_ht, mutation_report=mut_ok,
                nop_run=db_nop, oracle_run=db_ora, verified_base_commit=sha,
            )
            assert res.verdict == "accepted"
            assert res.overall_score >= 0.85
            assert len(res.dimensions) == 7

            # Critical failure override #1: Oracle failed despite high other dimensions
            db_ora.reward = 0.5
            db_ora.status = "failed"
            res_bad_ora = assessor.assess_task(
                db=db, harbor_task=db_ht, mutation_report=mut_ok,
                nop_run=db_nop, oracle_run=db_ora, verified_base_commit=sha,
            )
            assert res_bad_ora.verdict == "rejected"
            assert any("ORACLE" in f for f in res_bad_ora.critical_failures)

            # Critical failure override #2: Zero valid mutants -> kill_rate None -> rejected
            db_ora.reward = 1.0
            db_ora.status = "passed"
            mut_null = MutationReportPayload(
                harbor_task_id=str(ht.id), task_slug=ht.task_slug, base_commit=sha,
                reference_patch_sha256="b" * 64, feature_test_suite_sha256="c" * 64,
                mutation_engine_version="1.0.0", operator_version="1.0.0",
                threshold_version="project-calibrated-v1", mutation_seed=1,
                total_attempts=1, valid_mutants=0, killed_mutants=0, survived_mutants=0,
                invalid_mutants=1, equivalent_mutants=0, timed_out_mutants=0,
                infra_error_mutants=0, unresolved_mutants=0,
                mutation_kill_rate=None, threshold=0.60, accepted=False,
            )
            res_null = assessor.assess_task(
                db=db, harbor_task=db_ht, mutation_report=mut_null,
                nop_run=db_nop, oracle_run=db_ora, verified_base_commit=sha,
            )
            assert res_null.verdict == "rejected"
            assert any("zero valid mutants" in f for f in res_null.critical_failures)
    finally:
        dispose_database()
        reset_settings_cache()

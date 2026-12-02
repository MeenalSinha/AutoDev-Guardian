"""Shared helper + tests for Phase 16 EvidenceReporter completeness and schema checks."""
from __future__ import annotations

import hashlib
import io
import json
import sys
import tarfile
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.artifacts import ArtifactStore
from core.config import Settings, load_settings, reset_settings_cache
from core.database import configure_database, create_tables, dispose_database, get_db
from core.models import Artifact
from core.repositories import (
    BaselineRepository,
    JobRepository,
    LLMCallLogRepository,
    ProjectRepository,
    RepositoryRegistry,
    SnapshotRepository,
    TaskRepository,
    UserRepository,
)
from services.evidence_reporter import (
    EvidenceCompletenessError,
    EvidenceReporter,
    JobEvidenceDocument,
)
from worker.dag import STAGE_DEFINITIONS


def _build_minimal_package_targz(slug: str, patch_diff: str, test_code: str) -> tuple[bytes, str]:
    files = {
        "instruction.md": f"# Task {slug}\n\nImplement {slug}.\n".encode("utf-8"),
        "task.toml": f'version = "1.4"\n[metadata]\ntask_id = "{slug}"\n'.encode("utf-8"),
        "environment/Dockerfile": b"FROM repotask-forge/python-click-runner:3.12\nWORKDIR /app\n",
        "solution/solve.sh": b"#!/bin/sh\ngit apply solution/reference.patch\n",
        "solution/reference.patch": patch_diff.encode("utf-8"),
        "tests/test.sh": b"#!/bin/sh\npytest -q tests\n",
        f"tests/test_{slug.replace('-', '_')}.py": test_code.encode("utf-8"),
    }
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for rel, data in sorted(files.items()):
            ti = tarfile.TarInfo(name=rel)
            ti.size = len(data)
            ti.mtime = 0
            ti.mode = 0o644
            tf.addfile(ti, io.BytesIO(data))
    raw = buf.getvalue()
    return raw, hashlib.sha256(raw).hexdigest()


def seed_complete_validated_job(cfg: Settings, *, inject_secret_in_log: bool = False) -> str:
    store = ArtifactStore.from_settings(cfg)
    commit_sha = "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1"
    with get_db() as db:
        user = UserRepository.create(
            db, username="p16user", email="p16@example.com", hashed_password="h", role="operator"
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
            db, owner_id=str(user.id), repository_id=str(repo.id), name="click-p16", target_task_count=5
        )
        snap = SnapshotRepository.create(
            db,
            repository_id=str(repo.id),
            git_ref="8.5.1",
            commit_sha=commit_sha,
            package_version="8.5.1",
            license_spdx="BSD-3-Clause",
            is_clean=True,
        )
        n_art = store.store_bytes(
            db, owner_id=str(user.id), artifact_type="analysis_report",
            logical_name="nodeids.json", data=b'["tests/test_basic.py::test_a"]', project_id=str(proj.id),
        )
        BaselineRepository.record(
            db, snapshot_id=str(snap.id), status="passed", install_cmd="pip install -e .",
            test_cmd="pytest", total_collected=10, passed=10, nodeids_artifact_id=str(n_art.id), duration_sec=1.2,
        )
        job = JobRepository.create(
            db, project_id=str(proj.id), owner_id=str(user.id), snapshot_id=str(snap.id),
            stage_names=[sd.stage_id for sd in STAGE_DEFINITIONS],
        )
        for sd in STAGE_DEFINITIONS[:16]:
            JobRepository.transition_stage(db, str(job.id), sd.stage_id, "running")
            JobRepository.transition_stage(db, str(job.id), sd.stage_id, "completed", metrics_json={"ok": True})

        subsystems = ("core", "shell_completion", "types", "termui", "parser")
        selected_ids: list[str] = []
        for idx, sub in enumerate(subsystems, start=1):
            slug = f"task-00{idx}-{sub.replace('_', '-')}"
            diff = f"--- a/src/click/{sub}.py\n+++ b/src/click/{sub}.py\n+def f_{sub}(): return {idx}\n"
            tcode = f"def test_{sub}(): assert True\n"
            cand = TaskRepository.create_candidate(
                db, job_id=str(job.id), snapshot_id=str(snap.id),
                title=f"Click {sub} feature {idx}", target_subsystem=f"click.{sub}",
                task_type="feature", proposal_summary=f"Add {sub} capability",
                target_files_json=[f"src/click/{sub}.py"], novelty_status="verified_novel", rank_score=0.9,
            )
            spec_art = store.store_bytes(
                db, owner_id=str(user.id), artifact_type="feature_spec",
                logical_name=f"spec_{slug}.md", data=f"# {slug}\n".encode(), project_id=str(proj.id), job_id=str(job.id),
            )
            spec = TaskRepository.create_specification(
                db, candidate_id=str(cand.id), version=1, instruction_md_artifact_id=str(spec_art.id),
                leakage_check_passed=True, lint_status="passed", clarity_score=0.9,
                immutable_locked=True, content_sha256=hashlib.sha256(slug.encode()).hexdigest(),
            )
            p_art = store.store_bytes(
                db, owner_id=str(user.id), artifact_type="reference_patch",
                logical_name=f"patch_{slug}.diff", data=diff.encode(), project_id=str(proj.id), job_id=str(job.id),
            )
            patch = TaskRepository.create_reference_patch(
                db, spec_id=str(spec.id), snapshot_id=str(snap.id), version=1, base_commit=commit_sha,
                patch_artifact_id=str(p_art.id), patch_sha256=hashlib.sha256(diff.encode()).hexdigest(),
                git_apply_clean=True, sast_passed=True, verification_status="passed",
                files_changed_json=[f"src/click/{sub}.py"], lines_added=1,
            )
            t_art = store.store_bytes(
                db, owner_id=str(user.id), artifact_type="test_suite",
                logical_name=f"tests_{slug}.json",
                data=json.dumps({"test_files": {f"tests/test_{sub}.py": tcode}}).encode(),
                project_id=str(proj.id), job_id=str(job.id),
            )
            suite = TaskRepository.create_test_suite(
                db, patch_id=str(patch.id), version=1,
                fail_to_pass_json=[f"tests/test_{sub}.py::test_{sub}"],
                pass_to_pass_json=["tests/test_basic.py::test_a"],
                test_files_artifact_id=str(t_art.id),
                test_suite_sha256=hashlib.sha256(tcode.encode()).hexdigest(),
                offline_policy_passed=True, differential_status="passed",
            )
            pkg_bytes, pkg_sha = _build_minimal_package_targz(slug, diff, tcode)
            pkg_art = store.store_bytes(
                db, owner_id=str(user.id), artifact_type="harbor_package",
                logical_name=f"{slug}.tar.gz", data=pkg_bytes, project_id=str(proj.id), job_id=str(job.id),
            )
            ht = TaskRepository.create_harbor_task(
                db, job_id=str(job.id), candidate_id=str(cand.id), test_suite_id=str(suite.id),
                task_slug=slug, task_version=1, base_commit=commit_sha, status="packaged",
                lint_passed=True, package_checksum_sha256=pkg_sha, package_artifact_id=str(pkg_art.id),
            )
            ht.is_final_selected = True
            selected_ids.append(str(ht.id))

            secret_note = "ghp_0123456789abcdef0123456789abcdef" if inject_secret_in_log and idx == 1 else "clean"
            res_nop_art = store.store_bytes(
                db, owner_id=str(user.id), artifact_type="validation_log",
                logical_name=f"{slug}_nop.json",
                data=json.dumps({"reward": 0.0, "trace": secret_note}).encode(),
                project_id=str(proj.id), job_id=str(job.id),
            )
            res_ora_art = store.store_bytes(
                db, owner_id=str(user.id), artifact_type="validation_log",
                logical_name=f"{slug}_oracle.json",
                data=json.dumps({"reward": 1.0, "status": "ok"}).encode(),
                project_id=str(proj.id), job_id=str(job.id),
            )
            TaskRepository.record_validation_run(
                db, harbor_task_id=str(ht.id), job_id=str(job.id), mode="nop",
                harbor_version="0.25.0", cli_command="harbor run -a nop", status="passed",
                reward=0.0, cleanup_status="ALREADY_REMOVED",
                result_json_artifact_id=str(res_nop_art.id),
            )
            TaskRepository.record_validation_run(
                db, harbor_task_id=str(ht.id), job_id=str(job.id), mode="oracle",
                harbor_version="0.25.0", cli_command="harbor run -a oracle", status="passed",
                reward=1.0, cleanup_status="ALREADY_REMOVED",
                result_json_artifact_id=str(res_ora_art.id),
            )

            m_art = store.store_bytes(
                db, owner_id=str(user.id), artifact_type="quality_report",
                logical_name=f"{slug}_MUTATION.json",
                data=json.dumps({"task_slug": slug, "kill_rate": 0.8}).encode(),
                project_id=str(proj.id), job_id=str(job.id),
            )
            TaskRepository.record_quality_report(
                db, harbor_task_id=str(ht.id), job_id=str(job.id),
                mutation_threshold=0.60, mutation_total=5, mutation_valid=5,
                mutation_killed=4, mutation_survived=1, mutation_kill_rate=0.80,
                overall_score=0.90, selection_status="selected",
                mutation_report_artifact_id=str(m_art.id),
                verdict="accepted", rationale="All gates verified.",
            )

        div_art = store.store_bytes(
            db, owner_id=str(user.id), artifact_type="quality_report",
            logical_name="DIVERSITY_REPORT.json",
            data=json.dumps(
                {
                    "passed": True,
                    "strategy": "exhaustive_optimal",
                    "distinct_subsystems": [f"click.{s}" for s in subsystems],
                    "max_selected_similarity": 0.22,
                    "selected_task_ids": selected_ids,
                    "selection_rationale": "5 distinct Click subsystems verified.",
                }
            ).encode(),
            project_id=str(proj.id), job_id=str(job.id),
        )
        for tid in selected_ids:
            TaskRepository.update_quality_selection(
                db,
                tid,
                selection_status="selected",
                similarity_max=0.22,
                diversity_report_artifact_id=str(div_art.id),
                is_final_selected=True,
            )
        LLMCallLogRepository.record_call(
            db, job_id=str(job.id), project_id=str(proj.id), stage_name="feature_spec_generation",
            provider="openai", model="gpt-4o", operation="chat", status="success",
            tokens_in=500, tokens_out=250, token_source="provider_reported",
            estimated_cost_usd=None, cost_status="unavailable", latency_ms=120.0,
        )
        db.commit()
        return str(job.id)


def test_evidence_reporter_complete_chain_and_fail_closed_corruption(tmp_path: Path) -> None:
    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{(tmp_path / 'p16_rep.db').as_posix()}",
            "data_root": (tmp_path / "data").as_posix(),
            "jwt_secret_key": "p16-rep-jwt-secret-key-at-least-32chars!",
        }
    )
    configure_database(cfg)
    create_tables()
    try:
        job_id = seed_complete_validated_job(cfg)
        rep = EvidenceReporter(settings=cfg)
        with get_db() as db:
            res = rep.build_and_persist(db, job_id=job_id)
            db.commit()

        parsed = JobEvidenceDocument.model_validate_json(res.json_bytes.decode("utf-8"))
        assert parsed.evidence_status == "final"
        assert parsed.integrity.completeness_passed is True
        assert parsed.selected_task_count == 5
        assert parsed.llm_usage.has_unavailable_costs is True
        assert "unavailable" in parsed.llm_usage.disclosure.lower()
        assert b"VALIDATION_REPORT" in res.markdown_bytes

        # Tamper one ORACLE ValidationRun -> must fail closed on strict build, warn on diagnostic
        with get_db() as db:
            tasks = TaskRepository.list_harbor_tasks_for_job(db, job_id)
            vruns = TaskRepository.list_validation_runs_for_task(db, str(tasks[0].id))
            oracle_vr = next(v for v in vruns if v.mode == "oracle")
            oracle_vr.reward = 0.0
            oracle_vr.status = "failed"
            db.commit()

        with get_db() as db:
            with pytest.raises(EvidenceCompletenessError):
                rep.build_and_persist(db, job_id=job_id, allow_incomplete_diagnostic=False)
            diag = rep.build_and_persist(db, job_id=job_id, allow_incomplete_diagnostic=True)
            assert diag.document.evidence_status == "incomplete_diagnostic"
            assert diag.document.integrity.completeness_passed is False
    finally:
        dispose_database()
        reset_settings_cache()

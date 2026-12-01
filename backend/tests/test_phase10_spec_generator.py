"""Phase 10 tests: FeatureSpecification Generation, Repair, Versioning & Stage 8."""
from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.auth import create_access_token, hash_password
from core.config import load_settings, reset_settings_cache
from core.database import configure_database, create_tables, get_db
from core.repositories import (
    JobRepository,
    ProjectRepository,
    RepositoryRegistry,
    SnapshotRepository,
    TaskRepository,
    UserRepository,
)
from main import create_app
from services.novelty_verifier import REJECTED_EXISTING_FEATURE, VERIFIED_NOVEL
from services.llm import LLMGateway
from services.repo_intelligence import RepoIntelligenceQuery, RepositoryIntelligenceService
from services.spec_generator import SpecGenerationError, SpecGenerator
from worker.coordinator import StageExecutionContext
from worker.dag import STAGE_DEFINITIONS, ordered_stage_ids
from worker.stage_handlers_phase7_10 import (
    handle_feature_spec_generation,
    handle_repository_intelligence,
)


def _make_cfg(tmp_path: Path, name: str = "phase10_gen", **overrides: Any):
    db_path = tmp_path / f"{name}.db"
    data_root = tmp_path / f"{name}_var"
    cfg_overrides = {
        "app_env": "test",
        "database_url": f"sqlite:///{db_path.as_posix()}",
        "data_root": str(data_root),
        "jwt_secret_key": "phase10-gen-jwt-secret-key-32-chars-minimum",
        "demo_mode": False,
        "ai_provider": "openai",
        "ai_model": "gpt-4o-mini",
        "ai_api_key": "sk-p10-test-key",
        "discovery_target_task_count": 5,
        "spec_max_repair_attempts": 2,
    }
    cfg_overrides.update(overrides)
    reset_settings_cache()
    return load_settings(overrides=cfg_overrides)


def _spec_json_for(title: str, *, leak: bool = False) -> dict[str, Any]:
    examples = [
        f"# Public API demo for {title}\nfrom click import Command"
    ]
    if leak:
        examples = [
            "```python\nimport pytest\ndef test_leak_example():\n    assert True\n```\nCheck `/logs/verifier` and `fail_to_pass.json`."
        ]
    return {
        "title": title,
        "problem_statement": f"Click currently lacks {title}, forcing CLI developers to implement bespoke wrappers rather than relying on built-in library ergonomics.",
        "user_facing_requirements": [
            f"Implement clean public API entrypoint supporting {title} in the target Click module.",
            "Expose deterministic configuration and typed exceptions matching Click conventions.",
        ],
        "public_api_contract": [
            f"Public interface supporting {title} without breaking existing signatures.",
        ],
        "usage_examples": examples,
        "edge_cases_and_errors": [
            "Reject empty or invalid parameter values cleanly using BadParameter / UsageError.",
            "Preserve behavior safely under non-TTY / CliRunner isolated filesystem streams.",
        ],
        "compatibility_constraints": [
            "Existing Click options, commands, and default behaviors remain 100% backward compatible.",
        ],
        "non_goals": [
            "Do not alter unrelated terminal paging or deprecated shims.",
        ],
        "acceptance_criteria": [
            f"Public behavior for {title} works cleanly via direct API calls and CliRunner.",
            "Invalid inputs raise clear, formatted UsageError or BadParameter exceptions.",
            "Default existing CLI output and help text stay unchanged when feature is unused.",
        ],
        "referenced_existing_symbols": ["Command", "Context"],
    }


def test_spec_generator_blocks_unverified_repairs_leakage_versions_and_stage8(tmp_path: Path):
    click_zip = REPO_ROOT / "click-main.zip"
    if not click_zip.exists():
        pytest.skip("click-main.zip not present in repository root")

    extract_dir = tmp_path / "click_src"
    extract_dir.mkdir()
    with zipfile.ZipFile(click_zip, "r") as zf:
        zf.extractall(extract_dir)
    click_repo = next(p for p in extract_dir.iterdir() if p.is_dir())

    cfg = _make_cfg(tmp_path)
    configure_database(cfg)
    create_tables()

    with get_db() as db:
        owner = UserRepository.create(
            db, username="p10op", email="p10@example.com", hashed_password=hash_password("Pass1234!"), role="operator"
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
        snap = SnapshotRepository.create(
            db,
            repository_id=repo_row.id,
            git_ref="refs/tags/8.5.1",
            commit_sha="cf19179e8e2fd54c601378cec9e0d21bb12b6fb1",
            package_version="8.5.1",
        )
        project = ProjectRepository.create(db, owner_id=owner.id, repository_id=repo_row.id, name="p10-proj")
        job, _ = JobRepository.create_with_outbox(
            db,
            project_id=project.id,
            owner_id=owner.id,
            config_snapshot_json={},
            stage_names=ordered_stage_ids(),
            stage_max_retries={s.stage_id: s.max_retries for s in STAGE_DEFINITIONS},
            task_name="worker.run_generation_job",
            queue_name=cfg.celery_default_queue,
        )
        job.snapshot_id = snap.id
        for st_name, metrics in (
            ("repo_acquisition", {"local_path": str(click_repo), "repo_slug": "pallets/click"}),
            ("identity_verification", {"repo_slug": "pallets/click", "verified": True}),
            ("stable_commit_selection", {"snapshot_id": snap.id, "commit_sha": snap.commit_sha, "git_ref": snap.git_ref}),
            ("baseline_test_verification", {"passed": 100, "failed": 0}),
        ):
            JobRepository.transition_stage(db, job.id, st_name, "running")
            JobRepository.transition_stage(db, job.id, st_name, "completed", metrics_json=metrics)

        rejected_cand = TaskRepository.create_candidate(
            db,
            job_id=job.id,
            snapshot_id=snap.id,
            title="PowerShellComplete Duplicate",
            target_subsystem="click.shell_completion",
            target_files_json=["src/click/shell_completion.py"],
            proposal_summary="Already exists in Click.",
            novelty_status=REJECTED_EXISTING_FEATURE,
            rank_score=0.99,
            selected_for_generation=False,
        )
        novel_specs = [
            ("Structured JSON help output mode for Command", "click.core", ["src/click/core.py"]),
            ("NushellComplete completion backend", "click.shell_completion", ["src/click/shell_completion.py"]),
            ("DurationParamType timedelta parser", "click.types", ["src/click/types.py"]),
            ("OSC-8 terminal hyperlink helper in termui", "click.termui", ["src/click/termui.py"]),
            ("NoSuchOption closest flag suggestion formatter", "click.parser", ["src/click/parser.py"]),
        ]
        for idx, (t, s, f) in enumerate(novel_specs):
            TaskRepository.create_candidate(
                db,
                job_id=job.id,
                snapshot_id=snap.id,
                title=t,
                target_subsystem=s,
                target_files_json=f,
                proposal_summary=f"Detailed new capability proposal: {t}.",
                rationale=f"Improves {s}.",
                acceptance_criteria_outline_json=["Criterion A", "Criterion B", "Criterion C"],
                novelty_status=VERIFIED_NOVEL,
                rank_score=0.90 - idx * 0.02,
                selected_for_generation=True,
            )
        uid, pid, jid, rej_id = owner.id, project.id, job.id, rejected_cand.id

    # Run Stage 5
    st5 = next(s for s in STAGE_DEFINITIONS if s.stage_id == "repository_intelligence")
    ctx5 = StageExecutionContext(
        job_id=jid,
        project_id=pid,
        owner_id=uid,
        stage_def=st5,
        attempt_number=1,
        lease_token="l5",
        worker_id="w5",
        settings=cfg,
        config_snapshot={},
        session_factory=get_db,
        cancel_checker=lambda: False,
    )
    res5 = handle_repository_intelligence(ctx5)
    assert res5.classification == "SUCCESS"
    with get_db() as db:
        for st_name, m in (
            ("repository_intelligence", res5.metrics),
            ("feature_opportunity_discovery", {"candidate_count": 6}),
            ("novelty_verification", {"verified_novel_count": 5, "selected_count": 5}),
        ):
            JobRepository.transition_stage(db, jid, st_name, "running")
            JobRepository.transition_stage(db, jid, st_name, "completed", metrics_json=m)

    # First LLM call emits leaky spec -> linter triggers repair -> 2nd call clean! Remaining 4 clean immediately.
    call_counter = 0

    def mock_spec_llm(request: httpx.Request) -> httpx.Response:
        nonlocal call_counter
        call_counter += 1
        body = json.loads(request.content.decode("utf-8"))
        user_msg = body["messages"][1]["content"]
        # Identify which candidate title is in user_msg
        chosen_title = "Unknown Feature"
        for t, _, _ in novel_specs:
            if t in user_msg:
                chosen_title = t
                break
        is_leaky = call_counter == 1
        payload = _spec_json_for(chosen_title, leak=is_leaky)
        if chosen_title == "Unknown Feature":
            raise AssertionError(f"Unmatched title at call {call_counter}: {user_msg[:200]}")
        return httpx.Response(
            200,
            json={
                "model": "gpt-4o-mini",
                "choices": [{"message": {"content": json.dumps(payload)}}],
                "usage": {"prompt_tokens": 900, "completion_tokens": 400},
            },
        )

    gw = LLMGateway(settings=cfg, transport=httpx.MockTransport(mock_spec_llm))

    # 1. Verify SpecGenerator blocks unverified candidates deterministically
    gen = SpecGenerator(gateway=gw, settings=cfg)
    snap_idx = RepositoryIntelligenceService(settings=cfg).build_snapshot_index(
        repo_path=click_repo,
        repo_slug="pallets/click",
        commit_sha="cf19179e8e2fd54c601378cec9e0d21bb12b6fb1",
    )
    rq = RepoIntelligenceQuery(snap_idx, settings=cfg)
    with get_db() as db:
        rej = next(c for c in TaskRepository.list_candidates_for_job(db, jid) if c.id == rej_id)
        with pytest.raises(SpecGenerationError):
            gen.generate_for_candidate(
                db=db,
                candidate=rej,
                repo_query=rq,
                job_id=jid,
                project_id=pid,
                owner_id=uid,
            )

    # 2. Execute Stage 8 end-to-end across all 5 VERIFIED_NOVEL candidates
    st8 = next(s for s in STAGE_DEFINITIONS if s.stage_id == "feature_spec_generation")
    ctx8 = StageExecutionContext(
        job_id=jid,
        project_id=pid,
        owner_id=uid,
        stage_def=st8,
        attempt_number=1,
        lease_token="l8",
        worker_id="w8",
        settings=cfg,
        config_snapshot={},
        session_factory=get_db,
        cancel_checker=lambda: False,
    )
    res8 = handle_feature_spec_generation(ctx8, gateway=gw)
    assert res8.classification == "SUCCESS", res8.error_message
    assert res8.metrics["total_specifications"] == 5
    assert res8.metrics["accepted_specifications"] == 5
    assert res8.metrics["avg_clarity_score"] >= cfg.spec_min_clarity_score

    # 3. Verify immutable spec versions, repair tracking, instruction.md API & SHA-256 checksum
    app = create_app(cfg)
    with TestClient(app) as client:
        tok = create_access_token(user_id=uid, username="p10op", role="operator", settings=cfg)
        res_list = client.get(
            f"/api/jobs/{jid}/specifications",
            headers={"Authorization": f"Bearer {tok}"},
        )
        assert res_list.status_code == 200
        specs = res_list.json()["specifications"]
        assert len(specs) == 5
        assert all(s["leakage_check_passed"] is True and s["immutable_locked"] is True for s in specs)
        assert any(s["repair_attempts"] == 1 for s in specs), f"call_counter={call_counter}, specs={[(s['id'], s['repair_attempts']) for s in specs]}"

        spec_id = specs[0]["id"]
        res_md = client.get(
            f"/api/jobs/{jid}/specifications/{spec_id}/instruction",
            headers={"Authorization": f"Bearer {tok}"},
        )
        assert res_md.status_code == 200
        assert "## Acceptance Criteria" in res_md.json()["instruction_md"]


def test_stage8_fails_and_does_not_lock_persistently_leaky_specs(tmp_path: Path):
    click_zip = REPO_ROOT / "click-main.zip"
    if not click_zip.exists():
        pytest.skip("click-main.zip not present in repository root")

    extract_dir = tmp_path / "click_src_neg"
    extract_dir.mkdir()
    with zipfile.ZipFile(click_zip, "r") as zf:
        zf.extractall(extract_dir)
    click_repo = next(p for p in extract_dir.iterdir() if p.is_dir())

    cfg = _make_cfg(tmp_path, name="phase10_neg", spec_max_repair_attempts=1, discovery_target_task_count=5)
    configure_database(cfg)
    create_tables()

    with get_db() as db:
        owner = UserRepository.create(
            db, username="p10neg", email="p10neg@example.com", hashed_password=hash_password("Pass1234!"), role="operator"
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
        snap = SnapshotRepository.create(
            db,
            repository_id=repo_row.id,
            git_ref="refs/tags/8.5.1",
            commit_sha="cf19179e8e2fd54c601378cec9e0d21bb12b6fb1",
            package_version="8.5.1",
        )
        project = ProjectRepository.create(db, owner_id=owner.id, repository_id=repo_row.id, name="p10-neg")
        job, _ = JobRepository.create_with_outbox(
            db,
            project_id=project.id,
            owner_id=owner.id,
            config_snapshot_json={},
            stage_names=ordered_stage_ids(),
            stage_max_retries={s.stage_id: s.max_retries for s in STAGE_DEFINITIONS},
            task_name="worker.run_generation_job",
            queue_name=cfg.celery_default_queue,
        )
        job.snapshot_id = snap.id
        for st_name, metrics in (
            ("repo_acquisition", {"local_path": str(click_repo), "repo_slug": "pallets/click"}),
            ("identity_verification", {"repo_slug": "pallets/click", "verified": True}),
            ("stable_commit_selection", {"snapshot_id": snap.id, "commit_sha": snap.commit_sha, "git_ref": snap.git_ref}),
            ("baseline_test_verification", {"passed": 100, "failed": 0}),
        ):
            JobRepository.transition_stage(db, job.id, st_name, "running")
            JobRepository.transition_stage(db, job.id, st_name, "completed", metrics_json=metrics)

        titles = [
            "Persistently Leaky Feature Proposal",
            "NushellComplete completion backend",
            "DurationParamType timedelta parser",
            "OSC-8 terminal hyperlink helper",
            "NoSuchOption suggestion formatter",
        ]
        for idx, t in enumerate(titles):
            TaskRepository.create_candidate(
                db,
                job_id=job.id,
                snapshot_id=snap.id,
                title=t,
                target_subsystem="click.core",
                target_files_json=["src/click/core.py"],
                proposal_summary=f"Detailed proposal for {t}.",
                rationale="Verifies Stage 8 hard failure gate.",
                acceptance_criteria_outline_json=["Criterion A", "Criterion B", "Criterion C"],
                novelty_status=VERIFIED_NOVEL,
                rank_score=0.95 - idx * 0.01,
                selected_for_generation=True,
            )
        uid, pid, jid = owner.id, project.id, job.id

    st5 = next(s for s in STAGE_DEFINITIONS if s.stage_id == "repository_intelligence")
    ctx5 = StageExecutionContext(
        job_id=jid,
        project_id=pid,
        owner_id=uid,
        stage_def=st5,
        attempt_number=1,
        lease_token="l5n",
        worker_id="w5n",
        settings=cfg,
        config_snapshot={},
        session_factory=get_db,
        cancel_checker=lambda: False,
    )
    res5 = handle_repository_intelligence(ctx5)
    assert res5.classification == "SUCCESS"
    with get_db() as db:
        for st_name, m in (
            ("repository_intelligence", res5.metrics),
            ("feature_opportunity_discovery", {"candidate_count": 5}),
            ("novelty_verification", {"verified_novel_count": 5, "selected_count": 5}),
        ):
            JobRepository.transition_stage(db, jid, st_name, "running")
            JobRepository.transition_stage(db, jid, st_name, "completed", metrics_json=m)

    always_leaky_gw = LLMGateway(
        settings=cfg,
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={
                    "model": "gpt-4o-mini",
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    _spec_json_for("Persistently Leaky Feature Proposal", leak=True)
                                )
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 500, "completion_tokens": 200},
                },
            )
        ),
    )

    st8 = next(s for s in STAGE_DEFINITIONS if s.stage_id == "feature_spec_generation")
    ctx8 = StageExecutionContext(
        job_id=jid,
        project_id=pid,
        owner_id=uid,
        stage_def=st8,
        attempt_number=1,
        lease_token="l8n",
        worker_id="w8n",
        settings=cfg,
        config_snapshot={},
        session_factory=get_db,
        cancel_checker=lambda: False,
    )
    res8 = handle_feature_spec_generation(ctx8, gateway=always_leaky_gw)
    assert res8.classification == "FAILED"
    assert res8.metrics["accepted_specifications"] == 0

    with get_db() as db:
        specs = TaskRepository.list_specifications_for_job(db, jid)
        assert len(specs) == 5
        assert all(s.lint_status == "failed" for s in specs)
        assert all(s.leakage_check_passed is False for s in specs)
        assert all(s.immutable_locked is False for s in specs)
        assert all(s.repair_attempts == 1 for s in specs)


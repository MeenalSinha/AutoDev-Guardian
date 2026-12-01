"""Phase 9 tests: Subsystem-grounded Feature Opportunity Discovery (Stage 6)."""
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
from core.models import FeatureCandidate
from core.repositories import (
    JobRepository,
    ProjectRepository,
    RepositoryRegistry,
    SnapshotRepository,
    UserRepository,
)
from main import create_app
from services.discovery_service import DiscoveryService
from services.llm import LLMGateway
from services.repo_intelligence import RepositoryIntelligenceService
from worker.coordinator import StageExecutionContext
from worker.dag import STAGE_DEFINITIONS, ordered_stage_ids
from worker.stage_handlers_phase7_10 import (
    handle_feature_opportunity_discovery,
    handle_repository_intelligence,
)


def _make_cfg(tmp_path: Path, name: str = "phase9_disc", **overrides: Any):
    db_path = tmp_path / f"{name}.db"
    data_root = tmp_path / f"{name}_var"
    cfg_overrides = {
        "app_env": "test",
        "database_url": f"sqlite:///{db_path.as_posix()}",
        "data_root": str(data_root),
        "jwt_secret_key": "phase9-test-jwt-secret-key-32-chars-minimum",
        "demo_mode": False,
        "ai_provider": "openai",
        "ai_model": "gpt-4o-mini",
        "ai_api_key": "sk-p9-test-key",
        "discovery_candidate_oversample_count": 10,
        "discovery_min_candidates": 8,
    }
    cfg_overrides.update(overrides)
    reset_settings_cache()
    return load_settings(overrides=cfg_overrides)


def test_discovery_oversampling_bugfix_rejection_scoring_and_stage6(tmp_path: Path):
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
            db, username="p9disc", email="p9disc@example.com", hashed_password=hash_password("Pass1234!"), role="operator"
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
        project = ProjectRepository.create(db, owner_id=owner.id, repository_id=repo_row.id, name="p9-disc-proj")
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
        uid, pid, jid = owner.id, project.id, job.id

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
        JobRepository.transition_stage(db, jid, "repository_intelligence", "running")
        JobRepository.transition_stage(
            db,
            jid,
            "repository_intelligence",
            "completed",
            metrics_json=res5.metrics,
            output_artifact_id=res5.output_artifact_id,
        )

    # Recorded HTTP discovery payload containing >=8 proposals across subsystems + 2 non-features (bug_fix + refactor)
    proposals = [
        {
            "title": "Structured JSON help output mode for Command",
            "target_subsystem": "click.core",
            "target_files": ["src/click/core.py", "src/click/formatting.py"],
            "proposed_symbols": ["format_help_json", "help_json_mode"],
            "target_parameters": ["help_format"],
            "proposal_summary": "Add optional machine-readable JSON help emission alongside standard text help output.",
            "rationale": "Automated CLI wrappers benefit from inspecting command options/arguments cleanly as structured JSON.",
            "task_type": "feature",
            "acceptance_criteria_outline": [
                "Command.format_help_json returns serialized options and subcommands",
                "HelpFormatter exposes structured schema mapping",
                "Existing CLI text help output remains unchanged by default",
            ],
            "test_strategy": "Unit tests verifying JSON keys, option metadata, nested Group recursion, and CliRunner invocation.",
            "complexity_tier": "medium",
            "utility_rationale": "Enables tooling introspection without scraping ANSI text help.",
            "user_facing_behavior_addition": True,
        },
        {
            "title": "Nushell shell completion generator class",
            "target_subsystem": "click.shell_completion",
            "target_files": ["src/click/shell_completion.py"],
            "proposed_symbols": ["NushellComplete"],
            "target_parameters": [],
            "proposal_summary": "Introduce NushellComplete subclass of ShellComplete supporting Nushell extern completion syntax.",
            "rationale": "Expands Click built-in completion registry alongside bash, zsh, and fish.",
            "task_type": "feature",
            "acceptance_criteria_outline": [
                "Register NushellComplete for shell name nushell",
                "Emit valid extern completion block with flags and descriptions",
                "Provide runtime completion response formatting",
            ],
            "test_strategy": "Completion source generation tests and simulated completion env variable invocations.",
            "complexity_tier": "medium",
            "utility_rationale": "Brings modern shell support to Click CLI apps.",
            "user_facing_behavior_addition": True,
        },
        {
            "title": "DurationRange parsed parameter type for human time intervals",
            "target_subsystem": "click.types",
            "target_files": ["src/click/types.py"],
            "proposed_symbols": ["DurationParamType", "DURATION"],
            "target_parameters": [],
            "proposal_summary": "Add DurationParamType parsing ISO/short durations like 5m, 2h, 30s into datetime.timedelta.",
            "rationale": "Eliminates repetitive manual string parsing for timeout and interval CLI options.",
            "task_type": "feature",
            "acceptance_criteria_outline": [
                "Accept timedelta objects and strings such as 10s, 5m, 2h",
                "Support optional min/max timedelta bounds validation",
                "Raise localized BadParameter on invalid units",
            ],
            "test_strategy": "Parameter conversion and boundary validation unit tests via CliRunner.",
            "complexity_tier": "low",
            "utility_rationale": "Common reusable CLI option type cleanly matching existing DateTime pattern.",
            "user_facing_behavior_addition": True,
        },
        {
            "title": "Structured key-value table helper in formatting",
            "target_subsystem": "click.formatting",
            "target_files": ["src/click/formatting.py"],
            "proposed_symbols": ["write_key_value_table"],
            "target_parameters": [],
            "proposal_summary": "Add HelpFormatter.write_key_value_table helper for aligned tabular metadata rendering.",
            "rationale": "Supports multi-column aligned reports in CLI help and status screens cleanly.",
            "task_type": "feature",
            "acceptance_criteria_outline": [
                "Support custom separators and max width wrapping",
                "Preserve indentation stack semantics of HelpFormatter",
                "Handle empty row sequences gracefully",
            ],
            "test_strategy": "Formatting width, wrapping, and multiline cell alignment tests.",
            "complexity_tier": "low",
            "utility_rationale": "Improves formatting primitives without changing legacy definition lists.",
            "user_facing_behavior_addition": True,
        },
        {
            "title": "ANSI hyperlink OSC-8 escape helper in termui",
            "target_subsystem": "click.termui",
            "target_files": ["src/click/termui.py"],
            "proposed_symbols": ["format_terminal_link"],
            "target_parameters": [],
            "proposal_summary": "Provide styleable OSC-8 terminal hyperlink helper respecting color auto-detection flags.",
            "rationale": "Enables clickable documentation/URL references in modern terminal emulators.",
            "task_type": "feature",
            "acceptance_criteria_outline": [
                "Emit OSC-8 wrapper when ANSI output is enabled",
                "Fallback cleanly to plain text or label (url) when ANSI is stripped",
                "Validate non-control characters in URL target",
            ],
            "test_strategy": "TermUI unit tests verifying color=True, color=False, and piped output.",
            "complexity_tier": "low",
            "utility_rationale": "Clean terminal UX enhancement integrated with Click color policy.",
            "user_facing_behavior_addition": True,
        },
        {
            "title": "Environment variable prefix namespace support on Context",
            "target_subsystem": "click.core",
            "target_files": ["src/click/core.py"],
            "proposed_symbols": ["envvar_prefix_joiner", "resolve_prefixed_envvar"],
            "target_parameters": ["envvar_prefix_separator"],
            "proposal_summary": "Allow Context to customize separator and multi-prefix fallback chain for auto_envvar_prefix.",
            "rationale": "Helps complex nested Group hierarchies resolve migrated or nested config prefixes cleanly.",
            "task_type": "behavior_change",
            "acceptance_criteria_outline": [
                "Respect Context.envvar_prefix_separator across nested groups",
                "Preserve exact underscore default when unset",
                "Report resolved envvar names in Option error messages",
            ],
            "test_strategy": "CliRunner tests invoking nested commands with custom env dictionaries.",
            "complexity_tier": "medium",
            "utility_rationale": "Backward-compatible enhancement for enterprise CLI hierarchies.",
            "user_facing_behavior_addition": True,
        },
        {
            "title": "Parser unknown-option suggestion hint hook",
            "target_subsystem": "click.parser",
            "target_files": ["src/click/parser.py", "src/click/exceptions.py"],
            "proposed_symbols": ["format_unknown_option_suggestions"],
            "target_parameters": [],
            "proposal_summary": "Attach closest valid option flag suggestions to NoSuchOption using difflib.",
            "rationale": "Improves interactive CLI ergonomics on typos in long flag names.",
            "task_type": "behavior_change",
            "acceptance_criteria_outline": [
                "Include close option matches on NoSuchOption message",
                "Expose possibilities attribute on NoSuchOption",
                "Skip suggestions cleanly when disabled or no match exists",
            ],
            "test_strategy": "Parser exception tests checking formatted suggestions and exact error codes.",
            "complexity_tier": "low",
            "utility_rationale": "Direct user-visible improvement matching Python 3.11+ UX conventions.",
            "user_facing_behavior_addition": True,
        },
        {
            "title": "Diagnostic JSON trace callback on Testing CliRunner",
            "target_subsystem": "click.testing",
            "target_files": ["src/click/testing.py"],
            "proposed_symbols": ["ResultMetricsRecorder", "capture_timing"],
            "target_parameters": [],
            "proposal_summary": "Add optional invocation timing and exit metadata capture to CliRunner.invoke.",
            "rationale": "Allows test suites using CliRunner to inspect elapsed runtime cleanly without custom timers.",
            "task_type": "feature",
            "acceptance_criteria_outline": [
                "Add non-negative duration_ms field to Result",
                "Opt-in record_timing flag preserves default repr",
                "Works identically under isolated_filesystem",
            ],
            "test_strategy": "CliRunner self-tests measuring invoke Result duration attributes.",
            "complexity_tier": "low",
            "utility_rationale": "Helpful benchmarking aid for Click test authors.",
            "user_facing_behavior_addition": True,
        },
        {
            "title": "Fix crash when Option nargs is negative edge case",
            "target_subsystem": "click.core",
            "target_files": ["src/click/core.py"],
            "proposed_symbols": [],
            "target_parameters": [],
            "proposal_summary": "Fix bug causing ValueError crash when negative nargs edge case is passed.",
            "rationale": "Prevents crash in edge case input.",
            "task_type": "bug_fix",
            "acceptance_criteria_outline": ["Reject negative nargs cleanly"],
            "test_strategy": "Add regression unit test for negative nargs.",
            "complexity_tier": "low",
            "utility_rationale": "Bug fix only.",
            "user_facing_behavior_addition": False,
        },
        {
            "title": "Code cleanup and internal rename without changing behavior in utils",
            "target_subsystem": "click._utils",
            "target_files": ["src/click/_utils.py"],
            "proposed_symbols": [],
            "target_parameters": [],
            "proposal_summary": "Refactor internal helpers and perform dead code cleanup without changing behavior.",
            "rationale": "Cleaner internal style.",
            "task_type": "refactor",
            "acceptance_criteria_outline": ["All existing tests pass identically"],
            "test_strategy": "Run existing tests.",
            "complexity_tier": "low",
            "utility_rationale": "Internal cleanup.",
            "user_facing_behavior_addition": False,
        },
    ]

    def mock_llm(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "gpt-4o-mini",
                "choices": [{"message": {"content": json.dumps({"candidates": proposals})}}],
                "usage": {"prompt_tokens": 1200, "completion_tokens": 800},
            },
        )

    gw = LLMGateway(settings=cfg, transport=httpx.MockTransport(mock_llm))
    st6 = next(s for s in STAGE_DEFINITIONS if s.stage_id == "feature_opportunity_discovery")
    ctx6 = StageExecutionContext(
        job_id=jid,
        project_id=pid,
        owner_id=uid,
        stage_def=st6,
        attempt_number=1,
        lease_token="l6",
        worker_id="w6",
        settings=cfg,
        config_snapshot={},
        session_factory=get_db,
        cancel_checker=lambda: False,
    )
    res6 = handle_feature_opportunity_discovery(ctx6, gateway=gw)
    assert res6.classification == "SUCCESS", res6.error_message
    assert res6.metrics["candidate_count"] == 10
    assert res6.metrics["pending_for_novelty_count"] == 8
    assert res6.metrics["pre_filtered_non_feature_count"] == 2
    assert len(res6.metrics["subsystems"]) >= 5

    # Inspect persisted candidates & explainable rubric + API routes
    app = create_app(cfg)
    with TestClient(app) as client:
        tok = create_access_token(user_id=uid, username="p9disc", role="operator", settings=cfg)
        resp = client.get(f"/api/jobs/{jid}/candidates", headers={"Authorization": f"Bearer {tok}"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["count"] == 10
        statuses = {c["title"]: c["novelty_status"] for c in data["candidates"]}
        assert statuses["Fix crash when Option nargs is negative edge case"] == "rejected_bug_fix"
        assert statuses["Code cleanup and internal rename without changing behavior in utils"] == "rejected_refactor_only"
        # Check scoring rubric breakdown exists
        first = data["candidates"][0]
        assert {"utility", "novelty_prior", "testability", "feasibility", "diversity"}.issubset(
            first["score_breakdown"].keys()
        )

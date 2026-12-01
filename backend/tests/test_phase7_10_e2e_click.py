"""Combined Integration & E2E Tests for Phases 7–10 (DAG Stages 1–8 -> Stage 9 BLOCKED)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import inspect

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.auth import create_access_token, hash_password
from core.config import load_settings, reset_settings_cache
from core.database import configure_database, create_tables, dispose_database, get_db
from core.models import (
    BaselineVerification,
    ExecutionRun,
    FeatureCandidate,
    FeatureSpecification,
    LLMCallLog,
    RepositoryIndex,
    RepositorySnapshot,
)
from core.repositories import (
    JobRepository,
    LLMCallLogRepository,
    ProjectRepository,
    RepositoryIndexRepository,
    RepositoryRegistry,
    SnapshotRepository,
    TaskRepository,
    UserRepository,
)
from core.repo_allowlist import validate_repository_identity
from main import create_app
from services.discovery_service import DiscoveryProposalBatch
from services.llm import LLMGateway
from services.novelty_verifier import (
    REJECTED_BUG_FIX,
    REJECTED_DUPLICATE,
    REJECTED_EXISTING_FEATURE,
    VERIFIED_NOVEL,
)
from worker.coordinator import StageHandlerRegistry, execute_generation_job
from worker.dag import STAGE_DEFINITIONS, ordered_stage_ids
from worker.stage_handlers import register_phase5_6_handlers
from worker.stage_handlers_phase7_10 import (
    handle_feature_opportunity_discovery,
    handle_feature_spec_generation,
    handle_novelty_verification,
    handle_repository_intelligence,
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


def _docker_available(image_ref: str) -> bool:
    try:
        import docker
        from docker.errors import DockerException

        client = docker.from_env()
        client.ping()
        client.images.get(image_ref)
        client.close()
        return True
    except Exception:
        return False


def _recorded_discovery_candidates() -> list[dict[str, Any]]:
    return [
        {
            "title": "Structured JSON help emitter for Command",
            "target_subsystem": "click.core",
            "target_files": ["src/click/core.py"],
            "proposed_symbols": ["format_help_json"],
            "target_parameters": [],
            "proposal_summary": "Detailed proposal for Structured JSON help emitter for Command cleanly extending click.core.",
            "rationale": "Automated CLI tooling and IDE extensions benefit from structured option/argument schemas.",
            "task_type": "feature",
            "acceptance_criteria_outline": [
                "Export structured Command schema dictionary cleanly",
                "Preserve default human-readable --help layout",
                "Serialize nested Group subcommands cleanly",
            ],
            "test_strategy": "Invoke Command help formatter via CliRunner and validate schema output.",
            "complexity_tier": "medium",
            "utility_rationale": "Enables programmatic introspection of arbitrary Click CLIs.",
            "user_facing_behavior_addition": True,
        },
        {
            "title": "NushellComplete completion backend",
            "target_subsystem": "click.shell_completion",
            "target_files": ["src/click/shell_completion.py"],
            "proposed_symbols": ["NushellComplete"],
            "target_parameters": [],
            "proposal_summary": "Detailed proposal for NushellComplete completion backend cleanly extending click.shell_completion.",
            "rationale": "Nushell lacks an official completion script generator in Click 8.5.1.",
            "task_type": "feature",
            "acceptance_criteria_outline": [
                "Register NushellComplete with add_completion_class",
                "Generate valid extern completion blocks",
                "Return tab-delimited candidate values during runtime completion",
            ],
            "test_strategy": "Exercise get_completion_args and source() generation against Click commands.",
            "complexity_tier": "medium",
            "utility_rationale": "Extends Click shell completion to Nushell users.",
            "user_facing_behavior_addition": True,
        },
        {
            "title": "DurationParamType timedelta parser",
            "target_subsystem": "click.types",
            "target_files": ["src/click/types.py"],
            "proposed_symbols": ["DurationParamType"],
            "target_parameters": [],
            "proposal_summary": "Detailed proposal for DurationParamType timedelta parser cleanly extending click.types.",
            "rationale": "CLIs commonly parse timeout/interval options manually via custom callbacks.",
            "task_type": "feature",
            "acceptance_criteria_outline": [
                "Parse composite units like 1h30m15s into timedelta",
                "Raise BadParameter on negative or malformed duration tokens",
                "Support optional bounds validation cleanly",
            ],
            "test_strategy": "Pass valid and malformed inputs through ParamType.convert and CliRunner.",
            "complexity_tier": "low",
            "utility_rationale": "Eliminates repetitive duration-parsing boilerplate across Click apps.",
            "user_facing_behavior_addition": True,
        },
        {
            "title": "OSC-8 terminal hyperlink formatter in termui",
            "target_subsystem": "click.termui",
            "target_files": ["src/click/termui.py"],
            "proposed_symbols": ["format_terminal_link"],
            "target_parameters": [],
            "proposal_summary": "Detailed proposal for OSC-8 terminal hyperlink formatter in termui cleanly extending click.termui.",
            "rationale": "Rich terminal UIs frequently emit clickable URLs while falling back cleanly on plain streams.",
            "task_type": "feature",
            "acceptance_criteria_outline": [
                "Wrap label and target URL in OSC-8 escapes on TTY streams",
                "Degrade cleanly to plain fallback text when color=False",
                "Reject control characters inside URLs",
            ],
            "test_strategy": "Test terminal vs redirected non-TTY output via StringIO and CliRunner.",
            "complexity_tier": "low",
            "utility_rationale": "Standardizes safe clickable links across Click terminal helpers.",
            "user_facing_behavior_addition": True,
        },
        {
            "title": "NoSuchOption closest flag suggestion formatter",
            "target_subsystem": "click.parser",
            "target_files": ["src/click/parser.py"],
            "proposed_symbols": ["format_unknown_option_suggestions"],
            "target_parameters": [],
            "proposal_summary": "Detailed proposal for NoSuchOption closest flag suggestion formatter cleanly extending click.parser.",
            "rationale": "Users typing mistyped long options get immediate typo recovery hints.",
            "task_type": "behavior_change",
            "acceptance_criteria_outline": [
                "Include close flag candidate in NoSuchOption.format_message",
                "Remain silent when no close match exceeds threshold",
                "Preserve existing UsageError exit_code conventions",
            ],
            "test_strategy": "Invoke mismatched options through CliRunner and inspect stderr messages.",
            "complexity_tier": "medium",
            "utility_rationale": "Improves CLI ergonomics on mistyped flags.",
            "user_facing_behavior_addition": True,
        },
        {
            "title": "JSON help emitter for Command formatting",
            "target_subsystem": "click.core",
            "target_files": ["src/click/core.py"],
            "proposed_symbols": ["format_help_json"],
            "target_parameters": [],
            "proposal_summary": "Detailed proposal for JSON help emitter for Command formatting cleanly extending click.core.",
            "rationale": "Duplicate of Structured JSON help emitter for Command.",
            "task_type": "feature",
            "acceptance_criteria_outline": ["Emit JSON schema"],
            "test_strategy": "Short check.",
            "complexity_tier": "high",
            "utility_rationale": "Duplicate entry for Stage 7 dedup verification.",
            "user_facing_behavior_addition": True,
        },
        {
            "title": "Add PowerShellComplete shell completion class",
            "target_subsystem": "click.shell_completion",
            "target_files": ["src/click/shell_completion.py"],
            "proposed_symbols": ["PowerShellComplete"],
            "target_parameters": [],
            "proposal_summary": "Implement PowerShellComplete class for Click CLI shell completions.",
            "rationale": "Intentional existing-feature trap to verify Stage 7 rejects already-implemented symbols.",
            "task_type": "feature",
            "acceptance_criteria_outline": ["Support PowerShell completion"],
            "test_strategy": "Test PowerShellComplete.",
            "complexity_tier": "medium",
            "utility_rationale": "Existing feature negative control.",
            "user_facing_behavior_addition": True,
        },
        {
            "title": "Fix bug in Context exit traceback handling",
            "target_subsystem": "click.core",
            "target_files": ["src/click/core.py"],
            "proposed_symbols": [],
            "target_parameters": [],
            "proposal_summary": "Fix regression traceback crash inside Context.exit.",
            "rationale": "Intentional bug-fix negative control filtered deterministically by Stage 6.",
            "task_type": "bug_fix",
            "acceptance_criteria_outline": ["Do not crash"],
            "test_strategy": "Verify exit path.",
            "complexity_tier": "low",
            "utility_rationale": "Negative control for competition no-bug-fix rule.",
            "user_facing_behavior_addition": True,
        },
    ]


def _build_mock_gateway(cfg) -> tuple[LLMGateway, dict[str, int]]:
    counters = {"discovery": 0, "novelty": 0, "spec": 0}
    candidates = _recorded_discovery_candidates()
    spec_titles = [c["title"] for c in candidates[:5]]

    def _transport(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        sys_msg = body["messages"][0]["content"]
        user_msg = body["messages"][1]["content"]

        if "DiscoveryProposalBatch" in sys_msg:
            counters["discovery"] += 1
            payload = {"candidates": candidates}
        elif "SemanticNoveltyAudit" in sys_msg:
            counters["novelty"] += 1
            payload = {
                "appears_already_implemented": False,
                "confidence": 0.92,
                "explanation": "Distinct new public API behavior not implemented in baseline Click 8.5.1.",
                "matched_evidence": [],
            }
        elif "GeneratedSpecificationPayload" in sys_msg:
            counters["spec"] += 1
            chosen = next((t for t in spec_titles if t in user_msg), spec_titles[0])
            payload = {
                "title": chosen,
                "problem_statement": f"Click 8.5.1 currently lacks built-in support for {chosen}, requiring downstream CLI developers to reimplement boilerplate wrappers.",
                "user_facing_requirements": [
                    f"Implement public Click support for {chosen} within the designated subsystem.",
                    "Integrate cleanly with Context and Help/Parameter conventions without altering existing flags.",
                ],
                "public_api_contract": [
                    f"Public API surface providing {chosen} with typed parameters and documented error semantics.",
                ],
                "usage_examples": [
                    f"# Public CLI usage example for {chosen}\nfrom click import Command"
                ],
                "edge_cases_and_errors": [
                    "Raise UsageError or BadParameter with actionable messages on invalid inputs.",
                    "Handle non-TTY redirected output streams cleanly without corrupting payloads.",
                ],
                "compatibility_constraints": [
                    "Existing Click public signatures, defaults, and --help behavior remain unchanged when unused.",
                ],
                "non_goals": [
                    "Do not alter unrelated Click subsystems or add external third-party runtime dependencies.",
                ],
                "acceptance_criteria": [
                    f"Public behavior for {chosen} succeeds via direct API calls and CliRunner invocation.",
                    "Invalid configurations or inputs produce deterministic BadParameter / UsageError messages.",
                    "Default behavior when the new capability is not enabled matches baseline Click 8.5.1.",
                ],
                "referenced_existing_symbols": ["Command", "Context"],
            }
        else:
            raise AssertionError(f"Unexpected LLM prompt schema: {sys_msg[:200]}")

        return httpx.Response(
            200,
            json={
                "model": cfg.ai_model,
                "choices": [{"message": {"content": json.dumps(payload)}}],
                "usage": {"prompt_tokens": 800, "completion_tokens": 350},
            },
        )

    gw = LLMGateway(settings=cfg, transport=httpx.MockTransport(_transport))
    return gw, counters


def _register_p5_to_8_registry(gw: LLMGateway) -> StageHandlerRegistry:
    reg = StageHandlerRegistry()
    register_phase5_6_handlers(reg)
    reg.register("repository_intelligence", handle_repository_intelligence)
    reg.register(
        "feature_opportunity_discovery",
        lambda ctx: handle_feature_opportunity_discovery(ctx, gateway=gw),
    )
    reg.register(
        "novelty_verification",
        lambda ctx: handle_novelty_verification(ctx, gateway=gw),
    )
    reg.register(
        "feature_spec_generation",
        lambda ctx: handle_feature_spec_generation(ctx, gateway=gw),
    )
    return reg


def _seed_click_git_checkout(click_zip: Path, dest_root: Path) -> tuple[Path, Path, str]:
    extract_dir = dest_root / "extracted"
    extract_dir.mkdir(parents=True)
    with zipfile.ZipFile(click_zip, "r") as zf:
        zf.extractall(extract_dir)
    inner = next(p for p in extract_dir.iterdir() if p.is_dir())
    _git(["init", "-b", "main"], inner)
    _git(["config", "user.email", "e2e@example.com"], inner)
    _git(["config", "user.name", "E2E Click Seed"], inner)
    _git(["add", "."], inner)
    _git(["commit", "-m", "Baseline Click 8.5.1 source tree"], inner)
    _git(["tag", "-a", "8.5.1", "-m", "8.5.1"], inner)
    sha = _git(["rev-parse", "refs/tags/8.5.1^{commit}"], inner)
    bare = dest_root / "click_real.git"
    _git(["clone", "--bare", str(inner), str(bare)], dest_root)
    return inner, bare, sha


def _create_bare_click_smoke_repo(dest_root: Path) -> tuple[Path, str]:
    work = dest_root / "smoke_work"
    bare = dest_root / "click_smoke.git"
    work.mkdir(parents=True)
    _git(["init", "-b", "main"], work)
    _git(["config", "user.email", "smoke@example.com"], work)
    _git(["config", "user.name", "Smoke Seed"], work)
    (work / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["flit_core>=3.2,<5"]\nbuild-backend = "flit_core.buildapi"\n\n'
        '[project]\nname = "click"\nversion = "8.5.1"\ndescription = "Fixture CLI"\n\n'
        '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
        encoding="utf-8",
    )
    (work / "LICENSE.txt").write_text(
        "Redistribution and use in source and binary forms, with or without modification.\n"
        "Neither the name of the copyright holder nor the names of its contributors.\n",
        encoding="utf-8",
    )
    (work / "CHANGES.rst").write_text("Version 8.5.1\n-------------\nInitial fixture release.\n", encoding="utf-8")
    (work / "src" / "click").mkdir(parents=True)
    (work / "src" / "click" / "__init__.py").write_text(
        '__version__ = "8.5.1"\nfrom .core import Command, Context, Option\nfrom .shell_completion import PowerShellComplete\nfrom .types import ParamType\nfrom .termui import echo\nfrom .parser import OptionParser\nfrom .formatting import HelpFormatter\n',
        encoding="utf-8",
    )
    (work / "src" / "click" / "core.py").write_text(
        'class Context:\n    """Execution context."""\n    def exit(self, code: int = 0) -> None:\n        pass\n\n'
        'class Command:\n    """CLI command."""\n    def get_help(self, ctx: Context) -> str:\n        return ""\n\n'
        'class Option:\n    """CLI option."""\n    pass\n',
        encoding="utf-8",
    )
    (work / "src" / "click" / "shell_completion.py").write_text(
        'class ShellComplete:\n    """Base shell completer."""\n    pass\n\n'
        'class PowerShellComplete(ShellComplete):\n    """PowerShell completion."""\n    pass\n',
        encoding="utf-8",
    )
    (work / "src" / "click" / "types.py").write_text(
        'class ParamType:\n    """Base parameter type."""\n    def convert(self, value, param, ctx):\n        return value\n',
        encoding="utf-8",
    )
    (work / "src" / "click" / "termui.py").write_text(
        'def echo(message=None) -> None:\n    """Print message."""\n    pass\n',
        encoding="utf-8",
    )
    (work / "src" / "click" / "parser.py").write_text(
        'class OptionParser:\n    """CLI argument parser."""\n    pass\n',
        encoding="utf-8",
    )
    (work / "src" / "click" / "formatting.py").write_text(
        'class HelpFormatter:\n    """Help text formatter."""\n    pass\n',
        encoding="utf-8",
    )
    (work / "tests").mkdir()
    (work / "tests" / "test_smoke.py").write_text(
        "import click\n\n"
        "def test_smoke_cmd():\n"
        '    assert click.__version__ == "8.5.1"\n'
        "    assert click.Command is not None\n",
        encoding="utf-8",
    )
    _git(["add", "."], work)
    _git(["commit", "-m", "Release 8.5.1"], work)
    _git(["tag", "-a", "8.5.1", "-m", "8.5.1"], work)
    sha = _git(["rev-parse", "refs/tags/8.5.1^{commit}"], work)
    _git(["clone", "--bare", str(work), str(bare)], dest_root)
    return bare, sha


def test_e2e_coordinator_stages_5_to_8_real_click_851_and_stage9_blocked(tmp_path: Path):
    click_zip = REPO_ROOT / "click-main.zip"
    if not click_zip.exists():
        pytest.skip("click-main.zip not present in repository root")

    checkout_dir, _bare, _git_sha = _seed_click_git_checkout(click_zip, tmp_path / "repo")
    recorded_sha = "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1"

    db_path = tmp_path / "p7_10_e2e.db"
    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{db_path.as_posix()}",
            "data_root": str(tmp_path / "var"),
            "jwt_secret_key": "p7-10-e2e-jwt-secret-key-at-least-32-chars!!",
            "demo_mode": False,
            "ai_provider": "openai",
            "ai_model": "gpt-4o-mini",
            "ai_api_key": "sk-p7-10-e2e-secret",
            "discovery_candidate_oversample_count": 8,
            "discovery_min_candidates": 6,
            "discovery_target_task_count": 5,
            "discovery_duplicate_similarity_threshold": 0.45,
        }
    )
    configure_database(cfg)
    create_tables()

    allowed = validate_repository_identity("pallets/click")
    with get_db() as db:
        owner = UserRepository.create(
            db,
            username="e2e_op",
            email="e2e_op@example.com",
            hashed_password=hash_password("Pass1234!"),
            role="operator",
        )
        other_user = UserRepository.create(
            db,
            username="e2e_other",
            email="e2e_other@example.com",
            hashed_password=hash_password("Pass1234!"),
            role="operator",
        )
        repo_row = RepositoryRegistry.upsert_allowlisted(
            db,
            slug=allowed.slug,
            owner_name=allowed.owner,
            repo_name=allowed.name,
            remote_url=allowed.canonical_url,
            language=allowed.language,
            package_manager="pip",
            test_runner=allowed.test_framework,
            license_spdx=allowed.expected_license_spdx,
        )
        snap = SnapshotRepository.create(
            db,
            repository_id=repo_row.id,
            git_ref="refs/tags/8.5.1",
            commit_sha=recorded_sha,
            package_version="8.5.1",
        )
        project = ProjectRepository.create(db, owner_id=owner.id, repository_id=repo_row.id, name="click-7-10-e2e")
        job, _ = JobRepository.create_with_outbox(
            db,
            project_id=project.id,
            owner_id=owner.id,
            config_snapshot_json={"baseline_tag": "8.5.1"},
            stage_names=ordered_stage_ids(),
            stage_max_retries={s.stage_id: s.max_retries for s in STAGE_DEFINITIONS},
            task_name="worker.run_generation_job",
            queue_name=cfg.celery_default_queue,
        )
        job.snapshot_id = snap.id
        # Record verified Stages 1-4 completion so coordinator runs Stages 5..8 -> Stage 9 BLOCKED
        for st_name, m in (
            ("repo_acquisition", {"local_path": str(checkout_dir), "repo_slug": "pallets/click"}),
            ("identity_verification", {"repo_slug": "pallets/click", "verified": True}),
            ("stable_commit_selection", {"snapshot_id": snap.id, "commit_sha": recorded_sha, "git_ref": "refs/tags/8.5.1"}),
            ("baseline_test_verification", {"passed": 612, "failed": 0}),
        ):
            JobRepository.transition_stage(db, job.id, st_name, "running")
            JobRepository.transition_stage(db, job.id, st_name, "completed", metrics_json=m)
        job_id, owner_id, other_id = job.id, owner.id, other_user.id

    gw, counters = _build_mock_gateway(cfg)
    reg = _register_p5_to_8_registry(gw)
    res = execute_generation_job(job_id, worker_id="p7-10-coord", settings=cfg, registry=reg)

    assert res["completed_stages"] == [
        "repository_intelligence",
        "feature_opportunity_discovery",
        "novelty_verification",
        "feature_spec_generation",
    ], res
    assert res["classification"] == "BLOCKED"
    assert counters["discovery"] >= 1
    assert counters["novelty"] == 6
    assert counters["spec"] == 5

    with get_db() as db:
        stages = {s.stage_name: s for s in JobRepository.list_stages(db, job_id)}
        assert stages["feature_spec_generation"].status == "completed"
        assert stages["reference_patch_generation"].status == "failed"
        assert stages["reference_patch_generation"].failure_classification == "BLOCKED"

        idx_row = RepositoryIndexRepository.get_latest_for_snapshot(db, snap.id)
        assert idx_row is not None and idx_row.symbol_count > 100 and idx_row.chunk_count > 100

        cands = TaskRepository.list_candidates_for_job(db, job_id)
        statuses = [c.novelty_status for c in cands]
        assert statuses.count(VERIFIED_NOVEL) == 5
        assert REJECTED_EXISTING_FEATURE in statuses
        assert REJECTED_BUG_FIX in statuses
        assert REJECTED_DUPLICATE in statuses

        specs = TaskRepository.list_specifications_for_job(db, job_id)
        assert len(specs) == 5
        assert all(s.leakage_check_passed and s.lint_status == "passed" and s.immutable_locked for s in specs)

        usage = LLMCallLogRepository.get_job_usage_summary(db, job_id)
        assert usage["call_count"] >= 11
        assert usage["tokens_in"] > 0 and usage["tokens_out"] > 0 and usage["estimated_cost_usd"] > 0.0

    # Verify authenticated API endpoints + cross-user 404 ownership isolation
    app = create_app(cfg)
    with TestClient(app) as client:
        op_tok = create_access_token(user_id=owner_id, username="e2e_op", role="operator", settings=cfg)
        other_tok = create_access_token(user_id=other_id, username="e2e_other", role="operator", settings=cfg)

        assert client.get(f"/api/jobs/{job_id}/repository-index", headers={"Authorization": f"Bearer {op_tok}"}).status_code == 200
        assert client.get(f"/api/jobs/{job_id}/repository-index/search?q=Command", headers={"Authorization": f"Bearer {op_tok}"}).status_code == 200
        assert client.get(f"/api/jobs/{job_id}/repository-index/impact?target=Command", headers={"Authorization": f"Bearer {op_tok}"}).status_code == 200
        assert client.get(f"/api/jobs/{job_id}/llm-usage", headers={"Authorization": f"Bearer {op_tok}"}).json()["call_count"] >= 11
        assert client.get(f"/api/jobs/{job_id}/candidates", headers={"Authorization": f"Bearer {op_tok}"}).json()["count"] == 8
        specs_res = client.get(f"/api/jobs/{job_id}/specifications", headers={"Authorization": f"Bearer {op_tok}"})
        assert specs_res.status_code == 200 and specs_res.json()["count"] == 5

        # Cross-user access must return 404 (not 200 or 403)
        for path in (
            f"/api/jobs/{job_id}/repository-index",
            f"/api/jobs/{job_id}/llm-usage",
            f"/api/jobs/{job_id}/candidates",
            f"/api/jobs/{job_id}/specifications",
        ):
            r_other = client.get(path, headers={"Authorization": f"Bearer {other_tok}"})
            assert r_other.status_code == 404, f"Expected 404 for cross-user {path}, got {r_other.status_code}"

    dispose_database()
    reset_settings_cache()


def test_postgresql_alembic_0003_and_stages_1_to_8_live_stack(tmp_path: Path):
    pg_url = os.environ.get("RTF_TEST_POSTGRES_URL")
    if not pg_url:
        pytest.skip("Set RTF_TEST_POSTGRES_URL to execute live PostgreSQL 16 + Alembic 0003 + E2E check.")

    redis_url = os.environ.get("RTF_TEST_REDIS_URL") or "redis://localhost:6379/0"
    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": pg_url,
            "redis_url": redis_url,
            "celery_broker_url": redis_url,
            "celery_result_backend": redis_url,
            "data_root": str(tmp_path / "pg_var"),
            "workspace_root": str(tmp_path / "pg_var" / "workspaces"),
            "artifact_storage_root": str(tmp_path / "pg_var" / "artifacts"),
            "temp_root": str(tmp_path / "pg_var" / "temp"),
            "repo_storage_root": str(tmp_path / "pg_var" / "repos"),
            "jwt_secret_key": "pg-0003-jwt-secret-key-at-least-32-chars!!",
            "demo_mode": False,
            "ai_provider": "openai",
            "ai_model": "gpt-4o-mini",
            "ai_api_key": "sk-pg-e2e-test-key",
            "discovery_candidate_oversample_count": 8,
            "discovery_min_candidates": 6,
            "discovery_target_task_count": 5,
            "discovery_duplicate_similarity_threshold": 0.45,
        }
    )

    # 1. Verify Alembic 0003 migration upgrade & zero schema drift against PostgreSQL 16
    alembic_cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", pg_url)
    old_db_env = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = pg_url
    try:
        command.upgrade(alembic_cfg, "head")
        command.check(alembic_cfg)
    finally:
        if old_db_env is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = old_db_env

    configure_database(cfg)
    with get_db() as db:
        inspector = inspect(db.bind)
        tables = set(inspector.get_table_names())
        assert "repository_indexes" in tables
        assert "llm_call_logs" in tables
        cand_cols = {c["name"] for c in inspector.get_columns("feature_candidates")}
        assert {"snapshot_id", "candidate_key", "verification_checks_json", "score_breakdown_json"}.issubset(cand_cols)
        spec_cols = {c["name"] for c in inspector.get_columns("feature_specifications")}
        assert {"spec_json_artifact_id", "lint_status", "repair_attempts", "immutable_locked", "content_sha256"}.issubset(spec_cols)

    # 2. Run Stages 1-8 end-to-end when Docker runner image is present; else Stages 5-8 on seeded baseline
    has_docker = _docker_available(cfg.runner_click_image) and not os.environ.get("RTF_SKIP_DOCKER_E2E")
    bare_repo, smoke_sha = _create_bare_click_smoke_repo(tmp_path / "pg_smoke")
    allowed = validate_repository_identity("pallets/click")

    with get_db() as db:
        suffix = os.urandom(4).hex()
        owner = UserRepository.create(
            db,
            username=f"pg_op_{suffix}",
            email=f"pg_op_{suffix}@example.com",
            hashed_password=hash_password("Pass1234!"),
            role="operator",
        )
        repo_row = RepositoryRegistry.upsert_allowlisted(
            db,
            slug=allowed.slug,
            owner_name=allowed.owner,
            repo_name=allowed.name,
            remote_url=allowed.canonical_url,
            language=allowed.language,
            package_manager="pip",
            test_runner=allowed.test_framework,
            license_spdx=allowed.expected_license_spdx,
        )
        project = ProjectRepository.create(db, owner_id=owner.id, repository_id=repo_row.id, name=f"pg-e2e-{suffix}")
        job, _ = JobRepository.create_with_outbox(
            db,
            project_id=project.id,
            owner_id=owner.id,
            config_snapshot_json={
                "local_fixture_path": str(bare_repo),
                "allow_local_fixture": True,
            },
            stage_names=ordered_stage_ids(),
            stage_max_retries={s.stage_id: s.max_retries for s in STAGE_DEFINITIONS},
            task_name="worker.run_generation_job",
            queue_name=cfg.celery_default_queue,
        )
        if not has_docker:
            checkout_dir = tmp_path / "pg_smoke" / "smoke_work"
            snap = SnapshotRepository.create(
                db,
                repository_id=repo_row.id,
                git_ref="refs/tags/8.5.1",
                commit_sha=smoke_sha,
                package_version="8.5.1",
            )
            job.snapshot_id = snap.id
            for st_name, m in (
                ("repo_acquisition", {"local_path": str(checkout_dir), "repo_slug": "pallets/click"}),
                ("identity_verification", {"repo_slug": "pallets/click", "verified": True}),
                ("stable_commit_selection", {"snapshot_id": snap.id, "commit_sha": smoke_sha, "git_ref": "refs/tags/8.5.1"}),
                ("baseline_test_verification", {"passed": 1, "failed": 0}),
            ):
                JobRepository.transition_stage(db, job.id, st_name, "running")
                JobRepository.transition_stage(db, job.id, st_name, "completed", metrics_json=m)
        job_id = job.id

    gw, _ = _build_mock_gateway(cfg)
    reg = _register_p5_to_8_registry(gw)
    res = execute_generation_job(job_id, worker_id="pg-e2e-worker", settings=cfg, registry=reg)

    expected_stages = (
        [
            "repo_acquisition",
            "identity_verification",
            "stable_commit_selection",
            "baseline_test_verification",
            "repository_intelligence",
            "feature_opportunity_discovery",
            "novelty_verification",
            "feature_spec_generation",
        ]
        if has_docker
        else [
            "repository_intelligence",
            "feature_opportunity_discovery",
            "novelty_verification",
            "feature_spec_generation",
        ]
    )
    assert res["completed_stages"] == expected_stages, res
    assert res["classification"] == "BLOCKED"

    with get_db() as db:
        job_row = JobRepository.get(db, job_id)
        assert job_row.snapshot_id is not None
        assert float(job_row.llm_cost_usd or 0.0) > 0.0
        assert int(job_row.llm_tokens_in or 0) > 0
        assert int(job_row.llm_tokens_out or 0) > 0
        assert len(TaskRepository.list_specifications_for_job(db, job_id)) == 5
        if has_docker:
            s4 = next(s for s in JobRepository.list_stages(db, job_id) if s.stage_name == "baseline_test_verification")
            bver = db.get(BaselineVerification, s4.metrics_json["baseline_verification_id"])
            assert bver is not None and bver.status == "passed"
            erun = db.get(ExecutionRun, s4.metrics_json["execution_run_id"])
            assert erun is not None and erun.status == "succeeded" and erun.cleanup_status == "cleaned"

    dispose_database()
    reset_settings_cache()

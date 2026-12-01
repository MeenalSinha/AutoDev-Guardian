"""Phase 9 tests: Deterministic Multi-Stage Novelty Verification (Stage 7)."""
from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.auth import hash_password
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
from services.discovery_service import DiscoveryService
from services.llm import LLMGateway
from services.novelty_verifier import (
    INSUFFICIENT_EVIDENCE,
    REJECTED_BUG_FIX,
    REJECTED_DUPLICATE,
    REJECTED_EXISTING_FEATURE,
    REJECTED_REFACTOR_ONLY,
    VERIFIED_NOVEL,
    NoveltyVerifier,
)
from services.repo_intelligence import RepoIntelligenceQuery, RepositoryIntelligenceService
from worker.coordinator import StageExecutionContext
from worker.dag import STAGE_DEFINITIONS, ordered_stage_ids
from worker.stage_handlers_phase7_10 import (
    handle_novelty_verification,
    handle_repository_intelligence,
)


def _make_cfg(tmp_path: Path, name: str = "phase9_nov", **overrides: Any):
    db_path = tmp_path / f"{name}.db"
    data_root = tmp_path / f"{name}_var"
    cfg_overrides = {
        "app_env": "test",
        "database_url": f"sqlite:///{db_path.as_posix()}",
        "data_root": str(data_root),
        "jwt_secret_key": "phase9-nov-jwt-secret-key-32-chars-minimum",
        "demo_mode": False,
        "ai_provider": "openai",
        "ai_model": "gpt-4o-mini",
        "ai_api_key": "sk-p9-nov-key",
        "discovery_target_task_count": 5,
    }
    cfg_overrides.update(overrides)
    reset_settings_cache()
    return load_settings(overrides=cfg_overrides)


def test_negative_existing_click_features_duplicates_and_incomplete_evidence(tmp_path: Path):
    """
    Negative test gate against real Click AST:
    - PowerShellComplete (already exists in src/click/shell_completion.py) -> rejected_existing_feature
    - custom_version_option / version_option (already exists in src/click/decorators.py) -> rejected_existing_feature
    - Argument(help=...) (already exists via Argument/Parameter) -> rejected_existing_feature
    - Duplicate proposals -> rejected_duplicate
    - Bug fix / refactor -> rejected_bug_fix / rejected_refactor_only
    - Missing target files -> insufficient_evidence (NEVER defaults to verified_novel!)
    """
    click_zip = REPO_ROOT / "click-main.zip"
    if not click_zip.exists():
        pytest.skip("click-main.zip not present in repository root")

    extract_dir = tmp_path / "click_src"
    extract_dir.mkdir()
    with zipfile.ZipFile(click_zip, "r") as zf:
        zf.extractall(extract_dir)
    click_repo = next(p for p in extract_dir.iterdir() if p.is_dir())

    cfg = _make_cfg(tmp_path, "click_nov")
    configure_database(cfg)
    create_tables()

    svc = RepositoryIntelligenceService(settings=cfg)
    snap_idx = svc.build_snapshot_index(
        repo_path=click_repo,
        repo_slug="pallets/click",
        commit_sha="cf19179e8e2fd54c601378cec9e0d21bb12b6fb1",
    )
    repo_query = RepoIntelligenceQuery(snap_idx, settings=cfg)

    with get_db() as db:
        owner = UserRepository.create(
            db, username="novuser", email="nov@example.com", hashed_password=hash_password("Pass1234!"), role="operator"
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
        snap_row = SnapshotRepository.create(
            db,
            repository_id=repo_row.id,
            git_ref="refs/tags/8.5.1",
            commit_sha="cf19179e8e2fd54c601378cec9e0d21bb12b6fb1",
            package_version="8.5.1",
        )
        project = ProjectRepository.create(db, owner_id=owner.id, repository_id=repo_row.id, name="nov-proj")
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

        # Negative existing Click features + duplicates + ungrounded + bugfix + 5 genuinely novel Click ideas
        cands_spec = [
            ("Add PowerShellComplete shell completion class", "click.shell_completion", ["src/click/shell_completion.py"], ["PowerShellComplete"], [], "feature", 0.95),
            ("Add custom_version_option decorator helper", "click.decorators", ["src/click/decorators.py"], ["custom_version_option"], [], "feature", 0.94),
            ("Add Argument(help=...) parameter support", "click.core", ["src/click/core.py"], ["Argument"], ["help"], "feature", 0.93),
            ("Structured JSON help emitter for Command", "click.core", ["src/click/core.py"], ["format_help_json"], [], "feature", 0.90),
            ("JSON help emitter for Command formatting", "click.core", ["src/click/core.py"], ["format_help_json"], [], "feature", 0.85),  # Duplicate of previous!
            ("Ungrounded hallucinated feature", "click.nonexistent", ["src/click/does_not_exist.py"], ["GhostClass"], [], "feature", 0.89),
            ("Fix crash bug in Option parsing", "click.core", ["src/click/core.py"], [], [], "bug_fix", 0.88),
            ("Refactor internal helpers only in utils", "click._utils", ["src/click/_utils.py"], [], [], "refactor", 0.87),
            ("NushellComplete completion backend", "click.shell_completion", ["src/click/shell_completion.py"], ["NushellComplete"], [], "feature", 0.84),
            ("DurationParamType timedelta parser", "click.types", ["src/click/types.py"], ["DurationParamType"], [], "feature", 0.83),
            ("OSC-8 terminal hyperlink formatter in termui", "click.termui", ["src/click/termui.py"], ["format_terminal_link"], [], "feature", 0.82),
            ("NoSuchOption closest flag suggestion formatter", "click.parser", ["src/click/parser.py"], ["format_unknown_option_suggestions"], [], "behavior_change", 0.81),
        ]
        created = []
        for title, sub, files, syms, params, ttype, score in cands_spec:
            created.append(
                TaskRepository.create_candidate(
                    db,
                    job_id=job.id,
                    snapshot_id=snap_row.id,
                    title=title,
                    target_subsystem=sub,
                    target_files_json=files,
                    proposal_summary=f"Detailed proposal for {title} cleanly extending {sub}.",
                    rationale=f"Adds new capability for {title}.",
                    task_type=ttype,
                    novelty_evidence_json={"proposed_symbols": syms, "target_parameters": params},
                    rank_score=score,
                )
            )

        verifier = NoveltyVerifier(settings=cfg)
        verified = verifier.verify_candidates(
            db=db,
            candidates=created,
            repo_query=repo_query,
            job_id=job.id,
            project_id=project.id,
            owner_id=owner.id,
        )
        by_title = {c.title: c for c in verified}

        assert by_title["Add PowerShellComplete shell completion class"].novelty_status == REJECTED_EXISTING_FEATURE
        assert by_title["Add custom_version_option decorator helper"].novelty_status == REJECTED_EXISTING_FEATURE
        assert by_title["Add Argument(help=...) parameter support"].novelty_status == REJECTED_EXISTING_FEATURE
        assert by_title["JSON help emitter for Command formatting"].novelty_status == REJECTED_DUPLICATE
        assert by_title["Ungrounded hallucinated feature"].novelty_status == INSUFFICIENT_EVIDENCE
        assert by_title["Fix crash bug in Option parsing"].novelty_status == REJECTED_BUG_FIX
        assert by_title["Refactor internal helpers only in utils"].novelty_status == REJECTED_REFACTOR_ONLY

        novel_rows = [c for c in verified if c.novelty_status == VERIFIED_NOVEL]
        selected_rows = [c for c in verified if c.selected_for_generation]
        assert len(novel_rows) == 5
        assert len(selected_rows) == 5
        assert len({c.target_subsystem for c in selected_rows}) >= 4


def test_post_baseline_upstream_git_history_check_and_stage7_gate(tmp_path: Path):
    """Verify Check 4 catches features added upstream AFTER baseline without mutating baseline checkout."""
    repo = tmp_path / "git_repo"
    (repo / "src" / "demo").mkdir(parents=True)
    (repo / "src" / "demo" / "core.py").write_text("class BaseCli:\n    pass\n", encoding="utf-8")

    def _git(args: list[str]) -> str:
        proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
        return proc.stdout.strip()

    _git(["init"])
    _git(["config", "user.email", "test@example.com"])
    _git(["config", "user.name", "Test"])
    _git(["add", "."])
    _git(["commit", "-m", "v1.0 baseline"])
    baseline_sha = _git(["rev-parse", "HEAD"])

    # Create post-baseline commit on another branch representing upstream future work
    _git(["checkout", "-b", "upstream-main"])
    (repo / "src" / "demo" / "core.py").write_text(
        "class BaseCli:\n    pass\n\nclass TomlConfigPlugin:\n    pass\n",
        encoding="utf-8",
    )
    _git(["add", "."])
    _git(["commit", "-m", "Add TomlConfigPlugin configuration loader"])
    # Return HEAD cleanly to baseline without TomlConfigPlugin
    _git(["checkout", baseline_sha])
    assert "TomlConfigPlugin" not in (repo / "src" / "demo" / "core.py").read_text(encoding="utf-8")

    cfg = _make_cfg(tmp_path, "git_hist", ai_provider="none")
    configure_database(cfg)
    create_tables()

    idx_svc = RepositoryIntelligenceService(settings=cfg)
    snap_idx = idx_svc.build_snapshot_index(
        repo_path=repo,
        repo_slug="pallets/click",
        commit_sha=baseline_sha,
    )
    repo_query = RepoIntelligenceQuery(snap_idx, settings=cfg)

    with get_db() as db:
        user = UserRepository.create(
            db, username="guser", email="g@example.com", hashed_password=hash_password("Pass1234!"), role="operator"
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
        project = ProjectRepository.create(db, owner_id=user.id, repository_id=repo_row.id, name="g-proj")
        job, _ = JobRepository.create_with_outbox(
            db,
            project_id=project.id,
            owner_id=user.id,
            config_snapshot_json={},
            stage_names=ordered_stage_ids(),
            stage_max_retries={s.stage_id: s.max_retries for s in STAGE_DEFINITIONS},
            task_name="worker.run_generation_job",
            queue_name=cfg.celery_default_queue,
        )
        c1 = TaskRepository.create_candidate(
            db,
            job_id=job.id,
            title="Add TomlConfigPlugin loader",
            target_subsystem="demo.core",
            target_files_json=["src/demo/core.py"],
            proposal_summary="Add TomlConfigPlugin for reading config.",
            novelty_evidence_json={"proposed_symbols": ["TomlConfigPlugin"]},
            rank_score=0.9,
        )
        c2 = TaskRepository.create_candidate(
            db,
            job_id=job.id,
            title="Add YamlPresetProvider helper",
            target_subsystem="demo.core",
            target_files_json=["src/demo/core.py"],
            proposal_summary="Add YamlPresetProvider helper for CLI presets.",
            novelty_evidence_json={"proposed_symbols": ["YamlPresetProvider"]},
            rank_score=0.85,
        )
        verifier = NoveltyVerifier(settings=cfg)
        verified = verifier.verify_candidates(
            db=db,
            candidates=[c1, c2],
            repo_query=repo_query,
            repo_path=repo,
        )
        statuses = {c.title: c for c in verified}
        # Baseline checkout STILL unmodified!
        assert _git(["rev-parse", "HEAD"]) == baseline_sha
        assert statuses["Add TomlConfigPlugin loader"].novelty_status == REJECTED_EXISTING_FEATURE
        assert len(statuses["Add TomlConfigPlugin loader"].novelty_evidence_json["upstream_git_matches"]) == 1
        assert statuses["Add YamlPresetProvider helper"].novelty_status == VERIFIED_NOVEL

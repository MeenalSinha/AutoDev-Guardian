"""
Phase 2 Verification Suite — SQLAlchemy 2.0 Models, Constraints, State Persistence,
Alembic Migrations, Legacy SQLite Data Migration, and Content-Addressed ArtifactStore.

Supports running against SQLite (default) AND real PostgreSQL when
`RTF_TEST_POSTGRES_URL` is set in the environment.
"""
from __future__ import annotations

import hashlib
import os
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from core.artifacts import (
    ArtifactAccessDeniedError,
    ArtifactIntegrityError,
    ArtifactSizeLimitError,
    ArtifactStore,
)
from core.auth import hash_password
from core.config import get_settings, load_settings
from core.database import configure_database, create_tables, get_db
from core.legacy_migration import migrate_legacy_sqlite_data
from core.models import Base, User
from core.path_manager import PathManager, PathSecurityError
from core.repositories import (
    AuditLogRepository,
    BaselineRepository,
    InvalidStateTransitionError,
    JobRepository,
    ProjectRepository,
    RepositoryRegistry,
    SnapshotRepository,
    TaskRepository,
    UserRepository,
)
from core.state import PipelineState

BACKEND_DIR = Path(__file__).resolve().parent.parent


def _alembic_cfg(db_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


@pytest.fixture()
def isolated_db(tmp_path: Path):
    """Provide a fresh migrated SQLite DB + SessionLocal, restoring global DB afterward."""
    db_path = tmp_path / "phase2_test.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    cfg = load_settings(
        overrides={
            "APP_ENV": "test",
            "DEMO_MODE": "true",
            "DATABASE_URL": db_url,
            "DATA_ROOT": str(tmp_path / "data"),
        }
    )
    command.upgrade(_alembic_cfg(db_url), "head")
    eng = configure_database(cfg)
    try:
        yield cfg, eng, tmp_path
    finally:
        eng.dispose()
        configure_database(get_settings())


# ── 1. Production create_tables guard ─────────────────────────────────────────

def test_create_tables_blocked_in_production(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    from core import database as db_mod

    prod_cfg = load_settings(
        overrides={
            "APP_ENV": "production",
            "JWT_SECRET_KEY": "a9f3b8c2d1e4f5061728394a5b6c7d8e9f0a1b2c3d4e5f60",
            "DATABASE_URL": "postgresql+psycopg://u:p@localhost:5432/repotask",
            "DEMO_MODE": "false",
            "GITLAB_MOCK": "false",
            "DATA_ROOT": str(tmp_path / "prod_data"),
        }
    )
    monkeypatch.setattr(db_mod, "get_settings", lambda: prod_cfg)
    with pytest.raises(RuntimeError, match="forbidden in production"):
        db_mod.create_tables()


# ── 2. Full 16-Entity Relational Model, FKs, Cascades & Transitions ───────────

def test_full_16_entity_lifecycle_and_cascades(isolated_db):
    cfg, _eng, _tmp = isolated_db
    store = ArtifactStore.from_settings(cfg)
    sha40 = "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1"

    with get_db() as db:
        owner = UserRepository.create(
            db,
            username="operator1",
            email="op1@example.com",
            hashed_password=hash_password("StrongPass123!"),
            role="operator",
        )
        # Validate UUID format
        assert uuid.UUID(owner.id)

        repo = RepositoryRegistry.upsert_allowlisted(
            db,
            slug="pallets/click",
            owner_name="pallets",
            repo_name="click",
            remote_url="https://github.com/pallets/click.git",
            language="python",
            package_manager="flit_core",
            test_runner="pytest",
            license_spdx="BSD-3-Clause",
        )
        project = ProjectRepository.create(
            db,
            owner_id=owner.id,
            repository_id=repo.id,
            name="click-benchmark-1",
            description="Click 8.5.1 benchmark factory",
        )
        snapshot = SnapshotRepository.create(
            db,
            repository_id=repo.id,
            git_ref="8.5.1",
            commit_sha=sha40,
            is_clean=True,
            repo_size_bytes=2_400_000,
        )
        nodeids_art = store.store_text(
            db,
            text="tests/test_basic.py::test_hello\n",
            logical_name="baseline_nodeids.txt",
            artifact_type="analysis_report",
            owner_id=owner.id,
            project_id=project.id,
        )
        baseline = BaselineRepository.record(
            db,
            snapshot_id=snapshot.id,
            status="passed",
            install_cmd="pip install -e .",
            test_cmd="pytest",
            total_collected=2459,
            passed=2350,
            skipped=108,
            xfailed=1,
            duration_sec=13.56,
            nodeids_artifact_id=nodeids_art.id,
        )
        assert baseline.passed == 2350

        job = JobRepository.create(
            db,
            project_id=project.id,
            snapshot_id=snapshot.id,
            owner_id=owner.id,
            stage_names=["repo_acquire", "baseline_verify", "feature_discover"],
        )
        JobRepository.transition_status(db, job.id, "running")
        JobRepository.transition_stage(db, job.id, "repo_acquire", "running")
        JobRepository.transition_stage(db, job.id, "repo_acquire", "completed")

        # Invalid backward stage transition must fail
        with pytest.raises(InvalidStateTransitionError):
            JobRepository.transition_stage(db, job.id, "repo_acquire", "running")

        cand = TaskRepository.create_candidate(
            db,
            job_id=job.id,
            title="Structured JSON help formatter",
            target_subsystem="formatting",
            proposal_summary="Add JSON help emission mode to HelpFormatter",
            target_files_json=["src/click/formatting.py"],
        )
        spec_art = store.store_text(
            db,
            text="# Feature Spec\nImplement JSON help output.",
            logical_name="instruction.md",
            artifact_type="feature_spec",
            owner_id=owner.id,
            project_id=project.id,
            job_id=job.id,
        )
        spec = TaskRepository.create_specification(
            db,
            candidate_id=cand.id,
            instruction_md_artifact_id=spec_art.id,
            leakage_check_passed=True,
            clarity_score=0.95,
        )
        patch_art = store.store_text(
            db,
            text="--- a/src/click/formatting.py\n+++ b/src/click/formatting.py\n",
            logical_name="reference.patch",
            artifact_type="reference_patch",
            owner_id=owner.id,
            project_id=project.id,
            job_id=job.id,
            parent_artifact_id=spec_art.id,
        )
        patch = TaskRepository.create_reference_patch(
            db,
            spec_id=spec.id,
            patch_artifact_id=patch_art.id,
            files_changed_json=["src/click/formatting.py"],
            lines_added=25,
            lines_removed=2,
            git_apply_clean=True,
            sast_passed=True,
        )
        suite = TaskRepository.create_test_suite(
            db,
            patch_id=patch.id,
            fail_to_pass_json=["tests/test_json_help.py::test_json_help"],
            pass_to_pass_json=["tests/test_formatting.py::test_basic"],
            offline_policy_passed=True,
        )
        task = TaskRepository.create_harbor_task(
            db,
            job_id=job.id,
            candidate_id=cand.id,
            test_suite_id=suite.id,
            task_slug="click-json-help",
            base_commit=sha40,
            lint_passed=True,
        )
        TaskRepository.record_validation_run(
            db,
            harbor_task_id=task.id,
            mode="nop",
            harbor_version="0.25.0",
            cli_command="harbor run -a nop",
            status="passed",
            reward=0.0,
            duration_sec=12.0,
        )
        TaskRepository.record_validation_run(
            db,
            harbor_task_id=task.id,
            mode="oracle",
            harbor_version="0.25.0",
            cli_command="harbor run -a oracle",
            status="passed",
            reward=1.0,
            duration_sec=14.0,
        )
        TaskRepository.record_quality_report(
            db,
            harbor_task_id=task.id,
            mutation_total=5,
            mutation_killed=5,
            mutation_kill_rate=1.0,
            verdict="accepted",
            rationale="All mutants killed; passes nop=0.0 and oracle=1.0",
        )
        AuditLogRepository.append(
            db,
            actor_user_id=owner.id,
            action="job.created",
            resource_type="generation_job",
            resource_id=job.id,
            outcome="success",
            request_id="req-phase2-001",
        )
        JobRepository.transition_status(db, job.id, "completed")
        with pytest.raises(InvalidStateTransitionError):
            JobRepository.transition_status(db, job.id, "running")

        project_id = project.id
        job_id = job.id

    # Verify cascade delete when Project is deleted
    with get_db() as db:
        proj = ProjectRepository.get(db, project_id)
        assert proj is not None
        db.delete(proj)

    with get_db() as db:
        assert JobRepository.get(db, job_id) is None


def test_unique_and_foreign_key_constraints_and_rollback(isolated_db):
    with get_db() as db:
        UserRepository.create(
            db,
            username="dupuser",
            email="dup@example.com",
            hashed_password=hash_password("Pass1234!"),
        )

    # Unique username constraint triggers IntegrityError and rolls back cleanly
    with pytest.raises(IntegrityError):
        with get_db() as db:
            UserRepository.create(
                db,
                username="dupuser",
                email="other@example.com",
                hashed_password=hash_password("Pass1234!"),
            )

    # Foreign key constraint rejects unknown owner_id
    with pytest.raises(IntegrityError):
        with get_db() as db:
            ProjectRepository.create(
                db,
                owner_id=str(uuid.uuid4()),
                repository_id=str(uuid.uuid4()),
                name="orphan-project",
            )


# ── 3. Persistent PipelineState (No In-Memory Cache) ──────────────────────────

def test_pipeline_state_persists_across_instances_without_memory_cache(isolated_db):
    s1 = PipelineState()
    pid = s1.create_pipeline("DB persistence test across instances")
    s1.set_pipeline_status(pid, "running")
    s1.set_running_agent(pid, "Feature Builder")
    s1.add_log(pid, "FeatureAgent", "Persisted log line", "info")
    s1.update_stage(pid, "feature_agent", "completed", {"lines": 42})
    sid = s1.create_research_session(pid, baseline_ms=120.5)
    s1.add_research_iteration(sid, {"iteration": 1, "execution_time_ms": 60.2})

    # Brand new PipelineState instance with empty instance attributes must read from DB
    s2 = PipelineState()
    p = s2.get_pipeline(pid)
    assert p is not None
    assert p["stages"]["feature_agent"] == "completed"
    assert p["artifacts"]["feature_agent"]["lines"] == 42
    assert s2.get_running_agents()[pid] == "Feature Builder"
    assert s2.get_log_count(pid) == 1
    assert s2.get_logs(pid)[0]["message"] == "Persisted log line"
    assert s2.get_research_session(sid)["best_ms"] == 60.2

    assert s2.request_cancel(pid) is True
    assert s1.is_cancelled(pid) is True


# ── 4. Content-Addressed ArtifactStore Security, Integrity & Reliability ──────

def test_artifact_store_integrity_dedup_security_and_concurrency(isolated_db):
    cfg, _eng, tmp_path = isolated_db
    store = ArtifactStore.from_settings(cfg)

    with get_db() as db:
        owner_a = UserRepository.create(
            db,
            username="alice",
            email="alice@example.com",
            hashed_password=hash_password("Pass1234!"),
            role="operator",
        )
        owner_b = UserRepository.create(
            db,
            username="bob",
            email="bob@example.com",
            hashed_password=hash_password("Pass1234!"),
            role="operator",
        )
        alice_id = owner_a.id
        bob_id = owner_b.id

    payload = b"diff --git a/click/core.py b/click/core.py\n+pass\n"
    expected_sha = hashlib.sha256(payload).hexdigest()

    with get_db() as db:
        art1 = store.store_bytes(
            db,
            data=payload,
            logical_name="reference.patch",
            artifact_type="reference_patch",
            owner_id=alice_id,
            media_type="text/x-diff",
        )
        art2 = store.store_bytes(
            db,
            data=payload,
            logical_name="duplicate.patch",
            artifact_type="reference_patch",
            owner_id=alice_id,
        )
        assert art1.sha256 == expected_sha
        assert art1.storage_key == f"sha256/{expected_sha[:2]}/{expected_sha[2:4]}/{expected_sha}"
        assert art2.storage_key == art1.storage_key
        art1_id, art2_id = art1.id, art2.id

    # Owner retrieves & verifies SHA-256
    with get_db() as db:
        rec, raw = store.retrieve_bytes(db, art1_id, actor_user_id=alice_id)
        assert raw == payload
        assert store.verify_artifact(db, art1_id, actor_user_id=alice_id) is True

    # Cross-user access denied
    with get_db() as db:
        with pytest.raises(ArtifactAccessDeniedError):
            store.retrieve_bytes(db, art1_id, actor_user_id=bob_id)

    # Deleting one duplicate keeps blob intact for second artifact
    blob_path = store.resolve_storage_path(
        f"sha256/{expected_sha[:2]}/{expected_sha[2:4]}/{expected_sha}"
    )
    with get_db() as db:
        assert store.delete_artifact(db, art2_id, actor_user_id=alice_id) is True
    assert blob_path.is_file()

    # Corrupting blob on disk triggers ArtifactIntegrityError
    blob_path.write_bytes(b"corrupted content!")
    with get_db() as db:
        with pytest.raises(ArtifactIntegrityError):
            store.retrieve_bytes(db, art1_id, actor_user_id=alice_id)

    # Max size limit enforcement
    small_store = ArtifactStore(
        path_manager=PathManager.from_settings(cfg), max_artifact_size_bytes=16
    )
    with get_db() as db:
        with pytest.raises(ArtifactSizeLimitError):
            small_store.store_bytes(
                db,
                data=b"x" * 32,
                logical_name="too_big.txt",
                artifact_type="other",
                owner_id=alice_id,
            )

    # Path traversal & symlink rejection
    with pytest.raises(ArtifactIntegrityError):
        store.resolve_storage_path("../../etc/passwd")
    with pytest.raises(PathSecurityError):
        with get_db() as db:
            store.store_bytes(
                db,
                data=b"ok",
                logical_name="../evil.txt",
                artifact_type="other",
                owner_id=alice_id,
            )

    # Interrupted write cleanup leaves no .tmp_ files
    with patch("core.artifacts.os.replace", side_effect=OSError("disk interrupted")):
        with get_db() as db:
            with pytest.raises(Exception):
                store.store_bytes(
                    db,
                    data=b"unique-interrupted-payload-123",
                    logical_name="interrupted.txt",
                    artifact_type="other",
                    owner_id=alice_id,
                )
    leftover_tmps = list(cfg.artifact_storage_root.rglob(".tmp_*"))
    assert leftover_tmps == []


def test_artifact_store_concurrent_writes(isolated_db):
    cfg, _eng, _tmp = isolated_db
    store = ArtifactStore.from_settings(cfg)
    with get_db() as db:
        user = UserRepository.create(
            db,
            username="concurrent_user",
            email="conc@example.com",
            hashed_password=hash_password("Pass1234!"),
        )
        uid = user.id

    def _write_worker(idx: int) -> str:
        with get_db() as db:
            art = store.store_text(
                db,
                text=f"concurrent-content-{idx % 2}",
                logical_name=f"file_{idx}.txt",
                artifact_type="other",
                owner_id=uid,
            )
            return art.id

    with ThreadPoolExecutor(max_workers=6) as pool:
        ids = list(pool.map(_write_worker, range(12)))
    assert len(ids) == 12
    with get_db() as db:
        for aid in ids:
            assert store.verify_artifact(db, aid, actor_user_id=uid) is True


# ── 5. Alembic Migration Up/Down & Legacy SQLite Data Migration ───────────────

def test_alembic_upgrade_downgrade_and_legacy_migration(tmp_path: Path):
    target_db = tmp_path / "alembic_target.db"
    target_url = f"sqlite:///{target_db.as_posix()}"
    alembic_cfg = _alembic_cfg(target_url)

    command.upgrade(alembic_cfg, "head")
    eng = create_engine(target_url)
    tables_up = set(inspect(eng).get_table_names())
    expected_tables = {
        "users",
        "repositories",
        "projects",
        "repository_snapshots",
        "baseline_verifications",
        "generation_jobs",
        "pipeline_stages",
        "feature_candidates",
        "feature_specifications",
        "reference_patches",
        "test_suites",
        "harbor_tasks",
        "validation_runs",
        "quality_reports",
        "artifacts",
        "audit_logs",
        "pipelines",
        "pipeline_logs",
        "research_sessions",
    }
    assert expected_tables.issubset(tables_up)

    # Downgrade to base drops all tables cleanly
    command.downgrade(alembic_cfg, "base")
    tables_down = set(inspect(eng).get_table_names())
    assert expected_tables.isdisjoint(tables_down)

    # Upgrade back to head
    command.upgrade(alembic_cfg, "head")
    tables_reup = set(inspect(eng).get_table_names())
    assert expected_tables.issubset(tables_reup)

    # Create a simulated legacy SQLite DB (pre-RepoTask schema) and migrate data
    legacy_db = tmp_path / "legacy_autodev.db"
    legacy_url = f"sqlite:///{legacy_db.as_posix()}"
    leg_eng = create_engine(legacy_url)
    with leg_eng.begin() as conn:
        conn.execute(text(
            "CREATE TABLE users (id VARCHAR(36) PRIMARY KEY, username VARCHAR(64) UNIQUE, "
            "email VARCHAR(255) UNIQUE, hashed_password VARCHAR(255), is_active BOOLEAN, "
            "created_at DATETIME, last_login DATETIME)"
        ))
        conn.execute(text(
            "CREATE TABLE pipelines (id VARCHAR(8) PRIMARY KEY, feature_request TEXT, "
            "gitlab_issue_id VARCHAR(64), status VARCHAR(32), stages_json TEXT, "
            "artifacts_json TEXT, owner_id VARCHAR(36), created_at DATETIME, updated_at DATETIME)"
        ))
        conn.execute(text(
            "CREATE TABLE pipeline_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, pipeline_id VARCHAR(8), "
            "timestamp DATETIME, agent VARCHAR(64), message TEXT, level VARCHAR(16))"
        ))
        conn.execute(text(
            "CREATE TABLE research_sessions (id VARCHAR(64) PRIMARY KEY, pipeline_id VARCHAR(8), "
            "status VARCHAR(32), baseline_ms FLOAT, best_ms FLOAT, best_iteration INTEGER, "
            "iterations_json TEXT, started_at DATETIME, completed_at DATETIME)"
        ))
        uid = str(uuid.uuid4())
        conn.execute(text(
            "INSERT INTO users VALUES (:id, 'admin', 'admin@legacy.local', 'hashed', 1, "
            "'2026-01-01T00:00:00+00:00', NULL)"
        ), {"id": uid})
        conn.execute(text(
            "INSERT INTO pipelines VALUES ('abc12345', 'Legacy feature', NULL, 'completed', "
            "'{\"feature_agent\":\"completed\"}', '{}', :oid, "
            "'2026-01-01T00:00:00+00:00', '2026-01-01T00:05:00+00:00')"
        ), {"oid": uid})
        conn.execute(text(
            "INSERT INTO pipeline_logs (pipeline_id, timestamp, agent, message, level) "
            "VALUES ('abc12345', '2026-01-01T00:01:00+00:00', 'Orchestrator', 'Started', 'info')"
        ))
        conn.execute(text(
            "INSERT INTO research_sessions VALUES ('research-abc12345', 'abc12345', 'completed', "
            "100.0, 20.0, 1, :iters, "
            "'2026-01-01T00:02:00+00:00', '2026-01-01T00:03:00+00:00')"
        ), {"iters": '[{"iteration":1,"execution_time_ms":20.0}]'})
    leg_eng.dispose()

    TargetSession = sessionmaker(bind=eng, autocommit=False, autoflush=False)
    with TargetSession() as sess:
        counts = migrate_legacy_sqlite_data(legacy_url, sess)
        sess.commit()
        assert counts == {
            "users": 1,
            "pipelines": 1,
            "pipeline_logs": 1,
            "research_sessions": 1,
        }
        migrated_user = sess.query(User).filter(User.username == "admin").first()
        assert migrated_user is not None
        assert migrated_user.role == "viewer"
        # Idempotent second run inserts 0 duplicate rows
        counts2 = migrate_legacy_sqlite_data(legacy_url, sess)
        assert counts2 == {
            "users": 0,
            "pipelines": 0,
            "pipeline_logs": 0,
            "research_sessions": 0,
        }
    eng.dispose()


# ── 6. Real PostgreSQL Integration & Migration Tests ──────────────────────────

def test_postgresql_real_migrations_and_crud(tmp_path: Path):
    pg_url = os.environ.get("RTF_TEST_POSTGRES_URL")
    if not pg_url:
        pytest.skip("RTF_TEST_POSTGRES_URL not set; skipping live PostgreSQL test")

    alembic_cfg = _alembic_cfg(pg_url)
    command.downgrade(alembic_cfg, "base")
    command.upgrade(alembic_cfg, "head")

    cfg = load_settings(
        overrides={
            "APP_ENV": "production",
            "JWT_SECRET_KEY": "a9f3b8c2d1e4f5061728394a5b6c7d8e9f0a1b2c3d4e5f60",
            "DATABASE_URL": pg_url,
            "DEMO_MODE": "false",
            "GITLAB_MOCK": "false",
            "ALLOWED_ORIGINS": "https://forge.example.com",
            "DATA_ROOT": str(tmp_path / "pg_data"),
        }
    )
    eng = configure_database(cfg)
    try:
        insp = inspect(eng)
        assert "generation_jobs" in insp.get_table_names()
        assert "harbor_tasks" in insp.get_table_names()
        assert "audit_logs" in insp.get_table_names()

        store = ArtifactStore.from_settings(cfg)
        with get_db() as db:
            u = UserRepository.create(
                db,
                username="pg_operator",
                email="pg_op@example.com",
                hashed_password=hash_password("PgStrongPass123!"),
                role="operator",
            )
            repo = RepositoryRegistry.upsert_allowlisted(
                db,
                slug="pallets/click",
                owner_name="pallets",
                repo_name="click",
                remote_url="https://github.com/pallets/click.git",
                language="python",
                package_manager="flit_core",
                test_runner="pytest",
                license_spdx="BSD-3-Clause",
            )
            proj = ProjectRepository.create(
                db,
                owner_id=u.id,
                repository_id=repo.id,
                name="pg-click-proj",
            )
            art = store.store_text(
                db,
                text="postgres artifact check",
                logical_name="pg_check.txt",
                artifact_type="other",
                owner_id=u.id,
                project_id=proj.id,
            )
            aid = art.id
            uid = u.id

        with get_db() as db:
            rec, content = store.retrieve_bytes(db, aid, actor_user_id=uid)
            assert content == b"postgres artifact check"
            assert rec.size_bytes == len(b"postgres artifact check")

        # Verify downgrade & re-upgrade on PostgreSQL cleanly
        eng.dispose()
        command.downgrade(alembic_cfg, "base")
        assert "users" not in set(inspect(create_engine(pg_url)).get_table_names())
        command.upgrade(alembic_cfg, "head")
    finally:
        eng.dispose()
        configure_database(get_settings())

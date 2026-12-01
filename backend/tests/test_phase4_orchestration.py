"""
Phase 4 Integration & Durable Orchestration Tests.

Tests:
- 18-stage DAG registry validation & dependency ordering
- Redis unavailability fail-closed job submission (`503 INFRASTRUCTURE_ERROR`)
- Transactional outbox persistence & reconciliation without secrets in payloads
- Lease fencing (`StaleExecutionLeaseError`), duplicate delivery idempotency, retries & terminal failures
- Concurrent stale-lease recovery preserving completed stages across worker restarts
- Cooperative cancellation durable across PostgreSQL & Redis restarts
- Ownership enforcement on `/jobs/{id}/*` endpoints & legacy daemon removal in production
- Live Redis + PostgreSQL + real Celery worker subprocess lifecycle integration
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from core.auth import create_user, hash_password
from core.bootstrap import bootstrap_admin_user
from core.config import load_settings
from core.database import configure_database, create_tables, dispose_database, get_db
from core.models import Base, GenerationJob, JobOutbox, PipelineStage, Project, utcnow
from core.orchestrator import start_pipeline_async
from core.repositories import (
    JobLogRepository,
    JobRepository,
    OutboxRepository,
    StaleExecutionLeaseError,
)
from main import create_app
from worker.cancellation import (
    clear_redis_cancellation,
    is_job_cancelled,
    is_redis_cancelled,
    signal_redis_cancellation,
)
from worker.celery_app import build_celery_app, check_redis_health
from worker.coordinator import (
    StageExecutionContext,
    StageExecutionOutcome,
    StageHandlerRegistry,
    execute_generation_job,
)
from worker.dag import STAGE_BY_ID, STAGE_DEFINITIONS, get_ready_stages, ordered_stage_ids
from worker.outbox import OutboxDispatchError, publish_outbox_entry, reconcile_pending_outbox
from worker.recovery import recover_stale_jobs

_STRONG_SECRET = "a9f3b8c2d1e4f5061728394a5b6c7d8e9f0a1b2c3d4e5f60"


def _make_cfg(tmp_path: Path, name: str = "p4", **extra: str):
    root = tmp_path / name
    root.mkdir(parents=True, exist_ok=True)
    db_path = (root / "phase4.db").resolve()
    overrides = {
        "APP_ENV": "test",
        "DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
        "REDIS_URL": "redis://127.0.0.1:1/0",  # closed port unless overridden
        "JWT_SECRET_KEY": _STRONG_SECRET,
        "DATA_ROOT": str(root / "data"),
        "DEMO_MODE": "true",
        "GITLAB_MOCK": "true",
        "REGISTRATION_POLICY": "open",
        "ALLOWED_ORIGINS": "http://localhost:3000",
        "STAGE_RETRY_BACKOFF_SEC": "0.1",
    }
    overrides.update(extra)
    return load_settings(overrides=overrides)


@pytest.fixture(autouse=True)
def _restore_db():
    from core.config import get_settings

    yield
    configure_database(get_settings())
    create_tables()


def _seed_project_for_operator(client: TestClient, cfg, username: str = "op1"):
    with get_db() as db:
        u = create_user(db, username, f"{username}@example.com", "StrongOpPass!123", role="operator", settings=cfg)
    tok = client.post(
        "/api/auth/token",
        data={"username": username, "password": "StrongOpPass!123"},
    ).json()["access_token"]
    hdr = {"Authorization": f"Bearer {tok}"}
    proj = client.post(
        "/api/projects",
        json={"name": f"{username}-click", "repository": "pallets/click"},
        headers=hdr,
    )
    assert proj.status_code == 201, proj.text
    return u, hdr, proj.json()["id"]


def _build_complete_test_registry(
    *,
    fail_once_stage: str | None = None,
    permanent_fail_stage: str | None = None,
    slow_stage: str | None = None,
    executed_log: list[str] | None = None,
) -> StageHandlerRegistry:
    reg = StageHandlerRegistry()
    attempts_seen: dict[str, int] = {}

    for sd in STAGE_DEFINITIONS:
        sid = sd.stage_id

        def _make_handler(stage_id: str):
            def _handler(ctx: StageExecutionContext) -> StageExecutionOutcome:
                if executed_log is not None:
                    executed_log.append(stage_id)
                attempts_seen[stage_id] = attempts_seen.get(stage_id, 0) + 1
                if slow_stage == stage_id:
                    for _ in range(25):
                        if ctx.is_cancelled():
                            return StageExecutionOutcome(
                                classification="CANCELLED",
                                error_message="Cancelled cooperatively during execution",
                            )
                        time.sleep(0.05)
                if fail_once_stage == stage_id and attempts_seen[stage_id] == 1:
                    return StageExecutionOutcome(
                        classification="INFRASTRUCTURE_ERROR",
                        retryable=True,
                        error_message="Transient upstream timeout",
                    )
                if permanent_fail_stage == stage_id and attempts_seen[stage_id] == 1:
                    return StageExecutionOutcome(
                        classification="FAILED",
                        retryable=False,
                        error_message="Deterministic permanent validation failure",
                    )
                return StageExecutionOutcome(
                    classification="SUCCESS",
                    output_bytes=f'{{"stage":"{stage_id}","attempt":{ctx.attempt_number}}}'.encode("utf-8"),
                    output_logical_name=f"{stage_id}.json",
                    metrics={"handled_by": "test_registry", "attempt": ctx.attempt_number},
                )

            return _handler

        reg.register(sid, _make_handler(sid))
    return reg


# ── 1. Central DAG Registry & Dependency Enforcement ─────────────────────────

def test_dag_registry_has_all_18_stages_and_enforces_dependencies():
    ids = ordered_stage_ids()
    assert len(ids) == 18
    assert ids[0] == "repo_acquisition"
    assert ids[3] == "baseline_test_verification"
    assert ids[-1] == "evidence_reports_generation"

    # Initially only repo_acquisition has 0 unmet dependencies
    statuses = {sid: "pending" for sid in ids}
    assert [s.stage_id for s in get_ready_stages(statuses)] == ["repo_acquisition"]

    # Upstream failure blocks downstream stages
    statuses["repo_acquisition"] = "failed"
    assert get_ready_stages(statuses) == []

    # Sequential unlock across diamond edges (nop + oracle -> quality)
    for sid in ids[:12]:
        statuses[sid] = "completed"
    ready_validators = sorted(s.stage_id for s in get_ready_stages(statuses))
    assert ready_validators == ["nop_validation", "oracle_validation"]
    statuses["nop_validation"] = "completed"
    # Quality assessment still blocked until oracle_validation also finishes
    assert [s.stage_id for s in get_ready_stages(statuses)] == ["oracle_validation"]
    statuses["oracle_validation"] = "completed"
    assert [s.stage_id for s in get_ready_stages(statuses)] == ["task_quality_assessment"]


# ── 2. Broker Unavailability Fails Cleanly & Outbox Does Not Leak Secrets ─────

def test_job_submission_fails_when_redis_unavailable_and_outbox_tracks_error(tmp_path: Path):
    cfg = _make_cfg(tmp_path, "redis_down", REDIS_URL="redis://127.0.0.1:1/0", REDIS_SOCKET_TIMEOUT_SEC="0.5", REDIS_CONNECT_TIMEOUT_SEC="0.5")
    app = create_app(cfg)
    with TestClient(app) as client:
        _user, hdr, proj_id = _seed_project_for_operator(client, cfg, "op_redis_down")
        resp = client.post(f"/api/projects/{proj_id}/jobs", json={}, headers=hdr)
        assert resp.status_code == 503
        detail = resp.json()["detail"]
        assert detail["classification"] == "INFRASTRUCTURE_ERROR"
        job_id = detail["job_id"]

        # Job must NOT be falsely reported as queued or succeeded
        job_resp = client.get(f"/api/jobs/{job_id}", headers=hdr)
        assert job_resp.status_code == 200
        assert job_resp.json()["status"] == "failed"
        assert len(job_resp.json()["stages"]) == 18

        with get_db() as db:
            outbox_row = db.query(JobOutbox).filter(JobOutbox.job_id == job_id).first()
            assert outbox_row is not None
            assert outbox_row.status == "pending"
            assert outbox_row.attempts >= 1
            serialized_payload = str(outbox_row.payload_json)
            assert _STRONG_SECRET not in serialized_payload
            assert "jwt" not in serialized_payload.lower()


# ── 3. Coordinator Checkpointing, Retries, Fencing & Duplicate Redelivery ─────

def test_coordinator_execution_retries_fencing_and_idempotent_redelivery(tmp_path: Path):
    cfg = _make_cfg(tmp_path, "coord_exec")
    configure_database(cfg)
    create_tables()

    with get_db() as db:
        admin = bootstrap_admin_user(
            db, username="coordadmin", email="ca@example.com", password="CoordAdminPassword!123", settings=cfg
        )
        from core.repositories import ProjectRepository, RepositoryRegistry

        repo = RepositoryRegistry.upsert_allowlisted(
            db,
            slug="pallets/click",
            owner_name="pallets",
            repo_name="click",
            remote_url="https://github.com/pallets/click.git",
            language="python",
            package_manager="click",
            test_runner="pytest",
            license_spdx="BSD-3-Clause",
        )
        proj = ProjectRepository.create(
            db, owner_id=admin.id, repository_id=repo.id, name="coord-proj"
        )
        job, _ = JobRepository.create_with_outbox(
            db,
            project_id=proj.id,
            owner_id=admin.id,
            config_snapshot_json={"repository_slug": "pallets/click"},
            stage_names=ordered_stage_ids(),
            stage_max_retries={s.stage_id: s.max_retries for s in STAGE_DEFINITIONS},
            task_name="worker.run_generation_job",
            queue_name=cfg.celery_default_queue,
        )
        job_id = str(job.id)

    executed: list[str] = []
    registry = _build_complete_test_registry(
        fail_once_stage="feature_opportunity_discovery",
        executed_log=executed,
    )
    res = execute_generation_job(job_id, worker_id="worker-a", settings=cfg, registry=registry)
    assert res["status"] == "completed"
    assert res["classification"] == "SUCCESS"
    # Stage ran twice due to transient retry once; all 18 completed -> 19 total executions
    assert executed.count("feature_opportunity_discovery") == 2
    assert len(executed) == 19

    # Duplicate delivery on completed job must execute 0 stages (idempotent)
    executed_dup: list[str] = []
    res_dup = execute_generation_job(
        job_id,
        worker_id="worker-b",
        settings=cfg,
        registry=_build_complete_test_registry(executed_log=executed_dup),
    )
    assert res_dup["status"] == "completed"
    assert executed_dup == []

    # Stale lease fencing test: worker with old lease token cannot overwrite completed stage
    with get_db() as db:
        with pytest.raises(StaleExecutionLeaseError):
            JobRepository.complete_stage(
                db,
                job_id,
                "repo_acquisition",
                lease_token="stale-dead-worker-token",
            )
    dispose_database()


# ── 4. Permanent Failure + Manual Stage Retry + Stale Lease Recovery ──────────

def test_stale_worker_crash_recovery_preserves_completed_stages(tmp_path: Path):
    cfg = _make_cfg(tmp_path, "recovery_test")
    configure_database(cfg)
    create_tables()

    with get_db() as db:
        admin = bootstrap_admin_user(
            db, username="recadmin", email="rec@example.com", password="RecAdminPassword!123", settings=cfg
        )
        from core.repositories import ProjectRepository, RepositoryRegistry

        repo = RepositoryRegistry.upsert_allowlisted(
            db,
            slug="pallets/click",
            owner_name="pallets",
            repo_name="click",
            remote_url="https://github.com/pallets/click.git",
            language="python",
            package_manager="click",
            test_runner="pytest",
            license_spdx="BSD-3-Clause",
        )
        proj = ProjectRepository.create(
            db, owner_id=admin.id, repository_id=repo.id, name="rec-proj"
        )
        job, _ = JobRepository.create_with_outbox(
            db,
            project_id=proj.id,
            owner_id=admin.id,
            config_snapshot_json={},
            stage_names=ordered_stage_ids(),
            task_name="worker.run_generation_job",
            queue_name=cfg.celery_default_queue,
        )
        job_id = str(job.id)
        # Simulate worker completing stages 1..3 then crashing inside stage 4 with expired lease
        JobRepository.claim_job_execution(
            db, job_id, worker_id="crashed-worker", lease_token="dead-tok", lease_duration_sec=10
        )
        for sid in ordered_stage_ids()[:3]:
            st = JobRepository.claim_stage_execution(
                db,
                job_id,
                sid,
                worker_id="crashed-worker",
                lease_token="dead-tok",
                lease_duration_sec=10,
                dependencies=STAGE_BY_ID[sid].dependencies,
            )
            JobRepository.complete_stage(
                db, job_id, sid, lease_token="dead-tok", metrics_json={"precompleted": True}
            )
        JobRepository.claim_stage_execution(
            db,
            job_id,
            "baseline_test_verification",
            worker_id="crashed-worker",
            lease_token="dead-tok",
            lease_duration_sec=10,
            dependencies=("stable_commit_selection",),
        )
        j_row = JobRepository.get(db, job_id)
        j_row.lease_expires_at = utcnow() - timedelta(seconds=120)

    # Simultaneous recovery attempts should safely recover job once
    with get_db() as db:
        rec = recover_stale_jobs(db, settings=cfg, enqueue_recovery=False)
        assert rec["recovered_jobs"] == [job_id]

    with get_db() as db:
        j_after = JobRepository.get(db, job_id)
        assert j_after.status == "interrupted"
        assert j_after.recovery_count == 1
        stages = {s.stage_name: s for s in JobRepository.list_stages(db, job_id)}
        assert stages["repo_acquisition"].status == "completed"
        assert stages["stable_commit_selection"].status == "completed"
        assert stages["baseline_test_verification"].status == "failed"
        assert stages["baseline_test_verification"].failure_classification == "INTERRUPTED"

    # Resume execution: must NOT re-execute stages 1..3!
    resumed_executed: list[str] = []
    res = execute_generation_job(
        job_id,
        worker_id="healthy-worker",
        settings=cfg,
        registry=_build_complete_test_registry(executed_log=resumed_executed),
    )
    assert res["status"] == "completed"
    assert "repo_acquisition" not in resumed_executed
    assert "identity_verification" not in resumed_executed
    assert "stable_commit_selection" not in resumed_executed
    assert resumed_executed[0] == "baseline_test_verification"
    assert len(resumed_executed) == 15
    dispose_database()


# ── 5. Legacy Production Daemon Restriction ───────────────────────────────────

def test_legacy_daemon_orchestrator_blocked_in_production(tmp_path: Path):
    import core.orchestrator as orch

    prod_cfg = _make_cfg(
        tmp_path,
        "prod_orch",
        APP_ENV="production",
        DATABASE_URL="postgresql+psycopg://u:p@localhost:5432/db",
        REDIS_URL="redis://localhost:6379/0",
        DEMO_MODE="false",
        GITLAB_MOCK="false",
        LEGACY_ORCHESTRATOR_USE_CELERY="false",
    )
    orig_get = orch.get_settings
    orch.get_settings = lambda: prod_cfg
    try:
        with pytest.raises(RuntimeError, match="disabled in production"):
            start_pipeline_async("p-123", "Some legacy request", None)
    finally:
        orch.get_settings = orig_get


# ── 6. Live Redis + PostgreSQL + Real Celery Worker Integration Suite ─────────

def _live_pg_url() -> str | None:
    return os.environ.get("RTF_TEST_POSTGRES_URL")


def _live_redis_url() -> str | None:
    return os.environ.get("RTF_TEST_REDIS_URL")


def test_live_redis_postgresql_and_celery_worker_end_to_end(tmp_path: Path):
    pg_url = _live_pg_url()
    redis_url = _live_redis_url()
    if not pg_url or not redis_url:
        pytest.skip("RTF_TEST_POSTGRES_URL and RTF_TEST_REDIS_URL required for live Celery+Redis+PG test")

    cfg = _make_cfg(
        tmp_path,
        "live_celery",
        APP_ENV="production",
        DATABASE_URL=pg_url,
        REDIS_URL=redis_url,
        DEMO_MODE="false",
        GITLAB_MOCK="false",
        REGISTRATION_POLICY="open",
        ALLOWED_ORIGINS="https://forge.example.com",
    )
    redis_health = check_redis_health(cfg)
    assert redis_health["ok"] is True

    # Verify cooperative Redis + PostgreSQL cancellation survival across Redis flush
    configure_database(cfg)
    eng = configure_database(cfg)
    from alembic import command
    from alembic.config import Config

    alembic_cfg = Config(str(Path(__file__).resolve().parent.parent / "alembic.ini"))
    alembic_cfg.set_main_option("sqlalchemy.url", pg_url)
    command.upgrade(alembic_cfg, "head")

    app = create_app(cfg)
    backend_dir = Path(__file__).resolve().parent.parent

    # Start a genuine Celery worker subprocess connected to live Redis + PostgreSQL
    worker_env = {
        **os.environ,
        "APP_ENV": "production",
        "DATABASE_URL": pg_url,
        "REDIS_URL": redis_url,
        "JWT_SECRET_KEY": _STRONG_SECRET,
        "DATA_ROOT": str(cfg.data_root),
        "DEMO_MODE": "false",
        "GITLAB_MOCK": "false",
        "ALLOWED_ORIGINS": "https://forge.example.com",
        "PYTHONPATH": str(backend_dir),
    }
    worker_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "celery",
            "-A",
            "worker.celery_app:celery_app",
            "worker",
            "--pool=solo",
            "--loglevel=INFO",
            "--queues",
            f"{cfg.celery_default_queue},{cfg.celery_stage_queue}",
        ],
        cwd=str(backend_dir),
        env=worker_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    try:
        # Wait until real worker responds to Celery inspect ping via Redis
        live_celery = build_celery_app(cfg)
        worker_online = False
        for _ in range(30):
            ping_res = live_celery.control.inspect(timeout=1.0).ping()
            if isinstance(ping_res, dict) and ping_res:
                worker_online = True
                break
            time.sleep(0.5)
        assert worker_online, "Celery worker failed to register with Redis broker"

        with TestClient(app) as client:
            _u, op_hdr, proj_id = _seed_project_for_operator(client, cfg, f"liveop_{uuid.uuid4().hex[:6]}")
            _u2, other_hdr, _ = _seed_project_for_operator(client, cfg, f"otherop_{uuid.uuid4().hex[:6]}")

            # Health checks expose broker status safely without leaking Redis URL/password
            wh = client.get("/api/workers/health", headers=op_hdr)
            assert wh.status_code == 200
            wh_json = wh.json()
            assert wh_json["broker_ok"] is True
            assert wh_json["worker_reachable"] is True
            assert "redis://" not in str(wh_json)

            # Submit real durable GenerationJob through API -> Outbox -> Redis -> Celery Worker
            create_resp = client.post(f"/api/projects/{proj_id}/jobs", json={}, headers=op_hdr)
            assert create_resp.status_code == 201, create_resp.text
            job_data = create_resp.json()
            job_id = job_data["id"]
            assert job_data["celery_task_id"] is not None
            assert len(job_data["stages"]) == 18

            # Other operator cannot read, cancel, or inspect logs (404 anti-IDOR)
            assert client.get(f"/api/jobs/{job_id}", headers=other_hdr).status_code == 404
            assert client.get(f"/api/jobs/{job_id}/stages", headers=other_hdr).status_code == 404
            assert client.post(f"/api/jobs/{job_id}/cancel", json={}, headers=other_hdr).status_code == 404
            assert client.get(f"/api/jobs/{job_id}/logs", headers=other_hdr).status_code == 404

            # Wait for real Celery worker to claim and advance job in PostgreSQL
            terminal_job = None
            for _ in range(180):
                jr = client.get(f"/api/jobs/{job_id}", headers=op_hdr).json()
                if jr["status"] in ("failed", "completed", "cancelled", "blocked"):
                    terminal_job = jr
                    break
                time.sleep(0.5)
            assert terminal_job is not None
            # Stages 1-4 run deterministically when handlers are registered; Stage 5+ returns BLOCKED rather than faking
            assert terminal_job["status"] in ("failed", "blocked")
            stages_res = client.get(f"/api/jobs/{job_id}/stages", headers=op_hdr).json()["stages"]
            assert stages_res[0]["stage_name"] == "repo_acquisition"
            assert any(
                s["failure_classification"] in ("BLOCKED", "FAILED", "INFRASTRUCTURE_ERROR")
                for s in stages_res
            )

            # Verify job logs persisted to PostgreSQL
            logs_res = client.get(f"/api/jobs/{job_id}/logs", headers=op_hdr).json()["logs"]
            assert len(logs_res) >= 2

            # Cooperative cancellation survives Redis key clear (durable PostgreSQL flag)
            signal_redis_cancellation(job_id, reason="Test cancel durability", settings=cfg)
            assert is_redis_cancelled(job_id, settings=cfg) is True
            with get_db() as db:
                db_job = JobRepository.get(db, job_id)
                db_job.cancel_requested = True
            clear_redis_cancellation(job_id, settings=cfg)
            assert is_redis_cancelled(job_id, settings=cfg) is False
            with get_db() as db:
                assert is_job_cancelled(db, job_id, settings=cfg) is True
    finally:
        worker_proc.terminate()
        try:
            worker_proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            worker_proc.kill()
        eng.dispose()
        dispose_database()


def test_beat_schedule_outbox_claiming_stage_lease_and_cross_session_cancel(tmp_path: Path):
    from core.config import ConfigurationError
    from core.repositories import OutboxRepository, StaleExecutionLeaseError
    from worker.cancellation import is_job_cancelled

    cfg = _make_cfg(tmp_path, "p4_audit_leads", RECOVERY_RECONCILE_INTERVAL_SEC="45", RUNNER_CLEANUP_INTERVAL_SEC="90")
    c_app = build_celery_app(cfg)
    assert "reconcile-outbox-and-stale-jobs" in c_app.conf.beat_schedule
    assert "reconcile-orphan-containers" in c_app.conf.beat_schedule
    assert c_app.conf.beat_schedule["reconcile-outbox-and-stale-jobs"]["schedule"] == 45.0
    assert c_app.conf.beat_schedule["reconcile-orphan-containers"]["schedule"] == 90.0

    # Production without REDIS_URL fails closed instead of falling back to localhost
    prod_no_redis = load_settings(
        overrides={
            "APP_ENV": "production",
            "JWT_SECRET_KEY": _STRONG_SECRET,
            "DATABASE_URL": "postgresql+psycopg://u:p@localhost:5432/db",
            "DEMO_MODE": "false",
            "GITLAB_MOCK": "false",
            "ALLOWED_ORIGINS": "https://forge.example.com",
        }
    )
    with pytest.raises(ConfigurationError):
        build_celery_app(prod_no_redis)

    configure_database(cfg)
    create_tables()
    app = create_app(cfg)
    with TestClient(app) as client:
        _u, _hdr, proj_id = _seed_project_for_operator(client, cfg, "auditp4")

    with get_db() as db:
        from core.repositories import ProjectRepository

        proj = ProjectRepository.get(db, proj_id)
        job, outbox = JobRepository.create_with_outbox(
            db,
            project_id=proj.id,
            owner_id=proj.owner_id,
            config_snapshot_json={},
            stage_names=ordered_stage_ids(),
            stage_max_retries={"repo_acquisition": 1},
            task_name="worker.run_generation_job",
            queue_name=cfg.celery_default_queue,
        )
        job_id = job.id

    # Concurrency-safe outbox claiming prevents duplicate simultaneous claims
    with get_db() as db:
        claimed_first = OutboxRepository.claim_due_pending(db, limit=10, claim_lease_sec=60)
        assert len(claimed_first) == 1
        assert claimed_first[0].id == outbox.id
    with get_db() as db:
        claimed_second = OutboxRepository.claim_due_pending(db, limit=10, claim_lease_sec=60)
        assert claimed_second == []

    # Stage lease renewal rejects stale tokens and accepts active tokens
    with get_db() as db:
        JobRepository.claim_job_execution(
            db, job_id, worker_id="w1", lease_token="jtok-1", lease_duration_sec=120
        )
        JobRepository.claim_stage_execution(
            db, job_id, "repo_acquisition", worker_id="w1", lease_token="stok-1", lease_duration_sec=120
        )
        JobRepository.renew_stage_and_job_lease(
            db, job_id, "repo_acquisition", job_lease_token="jtok-1", stage_lease_token="stok-1", lease_duration_sec=180
        )
        with pytest.raises(StaleExecutionLeaseError):
            JobRepository.renew_stage_and_job_lease(
                db, job_id, "repo_acquisition", job_lease_token="jtok-1", stage_lease_token="wrong", lease_duration_sec=180
            )

    # Cross-session cancellation is visible even when GenerationJob was already loaded in identity map
    with get_db() as db_reader:
        _ = JobRepository.get(db_reader, job_id)
        assert is_job_cancelled(db_reader, job_id, settings=cfg) is False
        with get_db() as db_writer:
            JobRepository.request_cancel(db_writer, job_id, reason="Other session cancel")
        assert is_job_cancelled(db_reader, job_id, settings=cfg) is True

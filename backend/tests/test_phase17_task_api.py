"""Tests for Phase 17 Harbor task validation trigger, mutation report & package download routes."""
from __future__ import annotations

import hashlib
import io
import sys
import tarfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.auth import create_access_token, create_user
from core.config import load_settings, reset_settings_cache
from core.database import configure_database, create_tables, dispose_database, get_db
from core.repositories import JobRepository, TaskRepository
from main import create_app
from tests.test_phase16_evidence_reporter import seed_complete_validated_job


def test_task_api_validation_dispatch_mutation_report_and_package_download(tmp_path: Path) -> None:
    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{(tmp_path / 'p17_task.db').as_posix()}",
            "data_root": (tmp_path / "data").as_posix(),
            "jwt_secret_key": "p17-task-jwt-secret-key-at-least-32chars!",
            "redis_url": "redis://127.0.0.1:63999/0",  # closed local port
        }
    )
    configure_database(cfg)
    create_tables()
    app = create_app(cfg)
    try:
        job_id = seed_complete_validated_job(cfg)
        with get_db() as db:
            job = JobRepository.get(db, job_id)
            assert job is not None
            owner_user = db.get(__import__("core.models", fromlist=["User"]).User, str(job.owner_id))
            assert owner_user is not None
            tasks = TaskRepository.list_harbor_tasks_for_job(db, job_id)
            task_id = str(tasks[0].id)
            other = create_user(
                db, "other_t17", "ot17@example.com", "Str0ngPassw0rd!2026", role="operator", settings=cfg
            )
            viewer = create_user(
                db, "viewer_t17", "vt17@example.com", "Str0ngPassw0rd!2026", role="viewer", settings=cfg
            )
            op_tok = create_access_token(str(owner_user.id), owner_user.username, owner_user.role, settings=cfg)
            other_tok = create_access_token(other["id"], other["username"], other["role"], settings=cfg)
            vw_tok = create_access_token(viewer["id"], viewer["username"], viewer["role"], settings=cfg)

        with TestClient(app) as client:
            # Cross-user IDOR returns 404
            assert (
                client.get(
                    f"/api/jobs/{job_id}/harbor-tasks/{task_id}/mutation-report",
                    headers={"Authorization": f"Bearer {other_tok}"},
                ).status_code
                == 404
            )
            # Viewer RBAC 403 on validate
            assert (
                client.post(
                    f"/api/jobs/{job_id}/harbor-tasks/{task_id}/validate",
                    json={"mode": "both"},
                    headers={"Authorization": f"Bearer {vw_tok}"},
                ).status_code
                == 403
            )

            # Fail closed 503 when Redis broker unreachable (never fake queued=True)
            r_503 = client.post(
                f"/api/jobs/{job_id}/harbor-tasks/{task_id}/validate",
                json={"mode": "both"},
                headers={"Authorization": f"Bearer {op_tok}"},
            )
            assert r_503.status_code == 503

            # Controlled dispatch verification when broker healthy
            fake_app = MagicMock()
            fake_app.send_task.return_value = MagicMock(id="celery-val-123")
            with (
                patch("api.task_routes.check_redis_health", return_value={"ok": True}),
                patch("api.task_routes.build_celery_app", return_value=fake_app),
            ):
                r_202 = client.post(
                    f"/api/jobs/{job_id}/harbor-tasks/{task_id}/validate",
                    json={"mode": "oracle"},
                    headers={"Authorization": f"Bearer {op_tok}"},
                )
            assert r_202.status_code == 202
            assert r_202.json()["queue"] == cfg.celery_validation_queue
            assert r_202.json()["celery_task_id"] == "celery-val-123"

            # Mutation report + package download
            r_mut = client.get(
                f"/api/jobs/{job_id}/harbor-tasks/{task_id}/mutation-report",
                headers={"Authorization": f"Bearer {op_tok}"},
            )
            assert r_mut.status_code == 200
            assert r_mut.json()["mutation_kill_rate"] == 0.8

            r_pkg = client.get(
                f"/api/jobs/{job_id}/harbor-tasks/{task_id}/package/download",
                headers={"Authorization": f"Bearer {op_tok}"},
            )
            assert r_pkg.status_code == 200
            assert hashlib.sha256(r_pkg.content).hexdigest() == r_pkg.headers["X-Package-SHA256"]
            with tarfile.open(fileobj=io.BytesIO(r_pkg.content), mode="r:gz") as tf:
                assert "instruction.md" in tf.getnames()
    finally:
        dispose_database()
        reset_settings_cache()

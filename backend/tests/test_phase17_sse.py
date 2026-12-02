"""Tests for Phase 17 Durable SSE events, Last-Event-ID replay, token safety & connection caps."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.auth import create_access_token, create_user
from core.config import load_settings, reset_settings_cache
from core.database import configure_database, create_tables, dispose_database, get_db
from core.repositories import JobRepository, ProjectRepository, RepositoryRegistry
from main import create_app
from services.event_bus import JobEventBus, SSE_CONNECTION_REGISTRY


def _parse_sse_events(raw_text: str) -> list[dict]:
    events: list[dict] = []
    cur: dict[str, str] = {}
    for line in raw_text.splitlines():
        if line == "":
            if cur:
                events.append(cur)
                cur = {}
        elif line.startswith(":"):
            continue
        elif ":" in line:
            k, v = line.split(":", 1)
            cur[k.strip()] = v.strip()
    if cur:
        events.append(cur)
    return events


def test_sse_rejects_query_token_replays_last_event_id_and_enforces_cap(tmp_path: Path) -> None:
    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{(tmp_path / 'p17_sse.db').as_posix()}",
            "data_root": (tmp_path / "data").as_posix(),
            "jwt_secret_key": "p17-sse-jwt-secret-key-at-least-32chars!",
            "redis_url": "redis://127.0.0.1:63998/0",  # unreachable Redis -> DB durability works
            "sse_max_concurrent_clients": 1,
        }
    )
    configure_database(cfg)
    create_tables()
    SSE_CONNECTION_REGISTRY.reset()
    app = create_app(cfg)
    try:
        with get_db() as db:
            op = create_user(db, "sse_op", "sseop@example.com", "Str0ngPassw0rd!2026", role="operator", settings=cfg)
            other = create_user(db, "sse_ot", "sseot@example.com", "Str0ngPassw0rd!2026", role="operator", settings=cfg)
            repo = RepositoryRegistry.upsert_allowlisted(
                db, slug="pallets/click", owner_name="pallets", repo_name="click",
                remote_url="https://github.com/pallets/click.git", language="python",
                package_manager="pip", test_runner="pytest", license_spdx="BSD-3-Clause",
            )
            proj = ProjectRepository.create(db, owner_id=op["id"], repository_id=str(repo.id), name="sse17")
            job = JobRepository.create(db, project_id=str(proj.id), owner_id=op["id"])
            ev1 = JobEventBus.emit(db, job_id=str(job.id), event_type="stage_started", stage_id="repo_acquisition", payload={"api_key": "sk-secret12345678901234"}, settings=cfg)
            ev2 = JobEventBus.emit(db, job_id=str(job.id), event_type="stage_completed", stage_id="repo_acquisition", payload={"ok": True}, settings=cfg)
            ev3 = JobEventBus.emit(db, job_id=str(job.id), event_type="job_completed", payload={"status": "completed"}, settings=cfg)
            JobRepository.transition_status(db, str(job.id), "running")
            JobRepository.transition_status(db, str(job.id), "completed")
            db.commit()
            job_id, eid1, eid2, eid3 = str(job.id), ev1.event_id, ev2.event_id, ev3.event_id

        op_tok = create_access_token(op["id"], op["username"], op["role"], settings=cfg)
        ot_tok = create_access_token(other["id"], other["username"], other["role"], settings=cfg)

        with TestClient(app) as client:
            # Query-string token MUST be rejected
            r_qs = client.get(
                f"/api/jobs/{job_id}/events?token={op_tok}",
                headers={"Authorization": f"Bearer {op_tok}"},
            )
            assert r_qs.status_code == 401

            # Cross-user IDOR MUST return 404
            assert (
                client.get(
                    f"/api/jobs/{job_id}/events?replay_only=true",
                    headers={"Authorization": f"Bearer {ot_tok}"},
                ).status_code
                == 404
            )

            # Full replay verifies redacted payload + 3 ordered events
            r_all = client.get(
                f"/api/jobs/{job_id}/events",
                headers={"Authorization": f"Bearer {op_tok}"},
            )
            assert r_all.status_code == 200
            parsed = _parse_sse_events(r_all.text)
            ids = [e.get("id") for e in parsed if e.get("event") != "job_snapshot"]
            assert ids == [eid1, eid2, eid3]
            assert "sk-secret12345678901234" not in r_all.text

            # Last-Event-ID replays ONLY subsequent events (eid2, eid3)
            r_resume = client.get(
                f"/api/jobs/{job_id}/events",
                headers={"Authorization": f"Bearer {op_tok}", "Last-Event-ID": eid1},
            )
            assert r_resume.status_code == 200
            parsed_res = _parse_sse_events(r_resume.text)
            resumed_ids = [e.get("id") for e in parsed_res if e.get("event") != "job_snapshot"]
            assert resumed_ids == [eid2, eid3]

            # Capacity limit enforced (simulate 1 held active slot -> next returns 429)
            SSE_CONNECTION_REGISTRY.acquire(1)
            try:
                r_cap = client.get(
                    f"/api/jobs/{job_id}/events?replay_only=true",
                    headers={"Authorization": f"Bearer {op_tok}"},
                )
                assert r_cap.status_code == 429
            finally:
                SSE_CONNECTION_REGISTRY.release()
    finally:
        SSE_CONNECTION_REGISTRY.reset()
        dispose_database()
        reset_settings_cache()

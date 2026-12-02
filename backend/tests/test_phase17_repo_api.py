"""Tests for Phase 17 repository acquisition and snapshot API endpoints."""
from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.auth import create_access_token, create_user
from core.config import load_settings, reset_settings_cache
from core.database import configure_database, create_tables, dispose_database, get_db
from core.repositories import RepositoryRegistry, SnapshotRepository
from main import create_app


def test_repo_api_allowlist_rbac_and_snapshot_pagination(tmp_path: Path) -> None:
    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{(tmp_path / 'p17_repo.db').as_posix()}",
            "data_root": (tmp_path / "data").as_posix(),
            "jwt_secret_key": "p17-repo-jwt-secret-key-at-least-32chars!",
            "api_max_page_limit": 10,
        }
    )
    configure_database(cfg)
    create_tables()
    app = create_app(cfg)
    try:
        with get_db() as db:
            op = create_user(db, "op17", "op17@example.com", "Str0ngPassw0rd!2026", role="operator", settings=cfg)
            vw = create_user(db, "vw17", "vw17@example.com", "Str0ngPassw0rd!2026", role="viewer", settings=cfg)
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
            SnapshotRepository.create(
                db,
                repository_id=str(repo.id),
                git_ref="8.5.1",
                commit_sha="cf19179e8e2fd54c601378cec9e0d21bb12b6fb1",
                package_version="8.5.1",
                license_spdx="BSD-3-Clause",
                is_clean=True,
            )
            db.commit()

        op_tok = create_access_token(op["id"], op["username"], op["role"], settings=cfg)
        vw_tok = create_access_token(vw["id"], vw["username"], vw["role"], settings=cfg)

        with TestClient(app) as client:
            # Unauthenticated rejected
            assert client.get("/api/repositories/pallets/click/snapshots").status_code == 401

            # Viewer can list snapshots cleanly (with capped limit)
            r_list = client.get(
                "/api/repositories/pallets/click/snapshots?limit=500",
                headers={"Authorization": f"Bearer {vw_tok}"},
            )
            assert r_list.status_code == 200
            body = r_list.json()
            assert body["limit"] == 10
            assert len(body["snapshots"]) == 1
            assert body["snapshots"][0]["commit_sha"] == "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1"

            # Viewer forbidden from triggering repo acquire
            assert (
                client.post(
                    "/api/repositories/pallets/click/acquire",
                    json={},
                    headers={"Authorization": f"Bearer {vw_tok}"},
                ).status_code
                == 403
            )

            # Extra fixture keys rejected by strict schema
            assert (
                client.post(
                    "/api/repositories/pallets/click/acquire",
                    json={"local_mirror_override": "/tmp/evil"},
                    headers={"Authorization": f"Bearer {op_tok}"},
                ).status_code
                == 422
            )

            # Non-allowlisted slug rejected
            assert (
                client.post(
                    "/api/repositories/evil/repo/acquire",
                    json={},
                    headers={"Authorization": f"Bearer {op_tok}"},
                ).status_code
                == 422
            )
    finally:
        dispose_database()
        reset_settings_cache()

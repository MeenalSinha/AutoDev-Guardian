"""Unit tests for Phase 14 HarborContainerCleanup ownership verification & reconciliation."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.config import load_settings, reset_settings_cache
from core.database import configure_database, create_tables, dispose_database, get_db
from core.repositories import (
    JobRepository,
    ProjectRepository,
    RepositoryRegistry,
    TaskRepository,
    UserRepository,
)
from services.harbor_container_cleanup import (
    CLEANUP_ALREADY_REMOVED,
    CLEANUP_CLEANED,
    CLEANUP_OWNERSHIP_UNVERIFIED,
    CLEANUP_PENDING,
    CLEANUP_REMOVE_FAILED,
    CLEANUP_STOP_FAILED,
    HarborContainerCleanup,
    sanitize_compose_project_name,
)


class _FakeContainer:
    def __init__(
        self,
        cid: str,
        name: str,
        labels: dict[str, str],
        *,
        status: str = "running",
        stop_exc: Exception | None = None,
        remove_exc: Exception | None = None,
    ) -> None:
        self.id = cid
        self.name = name
        self.labels = labels
        self.status = status
        self._stop_exc = stop_exc
        self._remove_exc = remove_exc
        self.stopped = False
        self.removed = False

    def stop(self, timeout: int = 10) -> None:
        if self._stop_exc:
            raise self._stop_exc
        self.stopped = True
        self.status = "exited"

    def remove(self, force: bool = True, v: bool = True) -> None:
        if self._remove_exc:
            raise self._remove_exc
        self.removed = True


class _FakeDockerClient:
    def __init__(self, containers: list[_FakeContainer]) -> None:
        self._containers = containers
        self.containers = self

    def list(self, all: bool = True) -> list[_FakeContainer]:
        return [c for c in self._containers if not c.removed]

    def close(self) -> None:
        return None


def test_cleanup_removes_owned_compose_containers_and_never_touches_unrelated() -> None:
    trial_name = "click-slug__AbC123"
    owned_env_project = sanitize_compose_project_name(f"{trial_name}__env")
    owned = _FakeContainer(
        "owned11111111",
        f"{owned_env_project}-main-1",
        {"com.docker.compose.project": owned_env_project},
    )
    unrelated = _FakeContainer(
        "unrel99999999",
        "postgres-prod-1",
        {"com.docker.compose.project": "postgres-prod"},
    )
    client = _FakeDockerClient([owned, unrelated])
    cleanup = HarborContainerCleanup(client_factory=lambda: client)

    report = cleanup.cleanup_trial_containers(trial_name=trial_name)
    assert report.status == CLEANUP_CLEANED
    assert report.clean is True
    assert owned.stopped is True
    assert owned.removed is True
    assert unrelated.stopped is False
    assert unrelated.removed is False
    assert report.identified_container_ids == ["owned11111111"]


def test_cleanup_refuses_unverified_explicit_id_and_handles_missing() -> None:
    unrelated = _FakeContainer(
        "unrel22222222",
        "redis-prod-1",
        {"com.docker.compose.project": "redis-prod"},
    )
    client = _FakeDockerClient([unrelated])
    cleanup = HarborContainerCleanup(client_factory=lambda: client)

    unverified = cleanup.cleanup_trial_containers(
        trial_name="click-slug__trialA",
        explicit_container_ids=["unrel22222222"],
    )
    assert unverified.status == CLEANUP_OWNERSHIP_UNVERIFIED
    assert unrelated.removed is False

    already = cleanup.cleanup_trial_containers(trial_name="nonexistent__trial")
    assert already.status == CLEANUP_ALREADY_REMOVED
    assert already.clean is True


def test_cleanup_classifies_stop_and_remove_failures() -> None:
    trial_name = "click-fail__X1"
    proj = sanitize_compose_project_name(f"{trial_name}__env")

    stop_fail = _FakeContainer(
        "sf1111",
        f"{proj}-main-1",
        {"com.docker.compose.project": proj},
        stop_exc=RuntimeError("daemon stop error"),
        remove_exc=RuntimeError("cannot remove while running"),
    )
    rep_stop = HarborContainerCleanup(
        client_factory=lambda: _FakeDockerClient([stop_fail])
    ).cleanup_trial_containers(trial_name=trial_name)
    assert rep_stop.status == CLEANUP_STOP_FAILED
    assert rep_stop.clean is False

    rem_fail = _FakeContainer(
        "rf1111",
        f"{proj}-main-1",
        {"com.docker.compose.project": proj},
        status="exited",
        remove_exc=RuntimeError("remove permission denied"),
    )
    rep_rem = HarborContainerCleanup(
        client_factory=lambda: _FakeDockerClient([rem_fail])
    ).cleanup_trial_containers(trial_name=trial_name)
    assert rep_rem.status == CLEANUP_REMOVE_FAILED
    assert rep_rem.clean is False


def test_reconcile_orphaned_containers_recovers_pending_runs(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'cleanup.db').as_posix()}")
    monkeypatch.setenv("DATA_ROOT", (tmp_path / "data").as_posix())
    monkeypatch.setenv("ARTIFACT_STORAGE_ROOT", (tmp_path / "artifacts").as_posix())
    reset_settings_cache()
    cfg = load_settings()
    configure_database(cfg)
    create_tables()

    try:
        with get_db() as db:
            user = UserRepository.create(
                db, email="cu@example.com", username="cu", hashed_password="x", role="operator"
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
                db, owner_id=str(user.id), repository_id=str(repo.id), name="cleanup-proj"
            )
            job = JobRepository.create(db, project_id=str(proj.id), owner_id=str(user.id))
            ht = TaskRepository.create_harbor_task(
                db,
                job_id=str(job.id),
                task_slug="click-cleanup",
                base_commit="a" * 40,
            )
            trial_name = "click-cleanup__crash1"
            prefix = sanitize_compose_project_name(f"{trial_name}__env")
            vrun = TaskRepository.record_validation_run(
                db,
                harbor_task_id=str(ht.id),
                job_id=str(job.id),
                mode="nop",
                harbor_version="0.25.0",
                harbor_run_id="run_crashed",
                harbor_trial_id="t_crash",
                cli_command="harbor run ...",
                status="crashed",
                cleanup_status=CLEANUP_PENDING,
                validation_metadata_json={
                    "trial_name": trial_name,
                    "compose_project_prefixes": [prefix],
                },
            )
            job_id = str(job.id)
            vrun_id = str(vrun.id)
            db.commit()

        orphan = _FakeContainer(
            "orphan12345",
            f"{prefix}-main-1",
            {"com.docker.compose.project": prefix},
        )
        cleanup = HarborContainerCleanup(
            settings=cfg, client_factory=lambda: _FakeDockerClient([orphan])
        )
        with get_db() as db:
            reconciled = cleanup.reconcile_orphaned_containers(db, job_id=job_id)
            db.commit()
            refreshed = TaskRepository.get_validation_run(db, vrun_id)
            assert refreshed is not None
            assert refreshed.cleanup_status == CLEANUP_CLEANED
            assert orphan.removed is True
            assert len(reconciled) == 1
    finally:
        dispose_database()
        reset_settings_cache()

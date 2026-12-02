"""Safe, ownership-verified Docker container cleanup for Harbor 0.25.x trials (Phase 14)."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

import docker
from docker.errors import APIError, DockerException, NotFound
from sqlalchemy.orm import Session

from core.config import Settings, get_settings
from core.repositories import TaskRepository

CLEANUP_CLEANED = "CLEANED"
CLEANUP_ALREADY_REMOVED = "ALREADY_REMOVED"
CLEANUP_STOP_FAILED = "STOP_FAILED"
CLEANUP_REMOVE_FAILED = "REMOVE_FAILED"
CLEANUP_OWNERSHIP_UNVERIFIED = "OWNERSHIP_UNVERIFIED"
CLEANUP_PENDING = "CLEANUP_PENDING"


def sanitize_compose_project_name(raw_name: str) -> str:
    """Mirror Harbor 0.25.0 `DockerEnvironment._sanitize_docker_compose_project_name`."""
    name = (raw_name or "").lower()
    if not re.match(r"^[a-z0-9]", name):
        name = "0" + name
    return re.sub(r"[^a-z0-9_-]", "-", name)


@dataclass
class ContainerCleanupReport:
    status: str
    trial_name: Optional[str] = None
    expected_project_prefixes: list[str] = field(default_factory=list)
    identified_container_ids: list[str] = field(default_factory=list)
    stopped_container_ids: list[str] = field(default_factory=list)
    removed_container_ids: list[str] = field(default_factory=list)
    remaining_container_ids: list[str] = field(default_factory=list)
    skipped_unowned_ids: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return self.status in (CLEANUP_CLEANED, CLEANUP_ALREADY_REMOVED) and not self.remaining_container_ids

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "clean": self.clean,
            "trial_name": self.trial_name,
            "expected_project_prefixes": list(self.expected_project_prefixes),
            "identified_container_ids": list(self.identified_container_ids),
            "stopped_container_ids": list(self.stopped_container_ids),
            "removed_container_ids": list(self.removed_container_ids),
            "remaining_container_ids": list(self.remaining_container_ids),
            "skipped_unowned_ids": list(self.skipped_unowned_ids),
            "errors": list(self.errors),
        }


class HarborContainerCleanup:
    """Discovers and removes only Docker containers proven to belong to a completed/abandoned Harbor trial."""

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        client_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._client_factory = client_factory

    def _get_client(self) -> Any:
        if self._client_factory is not None:
            return self._client_factory()
        if self.settings.docker_endpoint:
            return docker.DockerClient(base_url=self.settings.docker_endpoint)
        return docker.from_env()

    @staticmethod
    def expected_compose_projects_for_trial(trial_name: str) -> list[str]:
        clean_trial = (trial_name or "").strip()
        if not clean_trial:
            return []
        return [
            sanitize_compose_project_name(f"{clean_trial}__env"),
            sanitize_compose_project_name(f"{clean_trial}__verifier__"),
        ]

    @staticmethod
    def container_belongs_to_trial(
        container: Any,
        *,
        trial_name: Optional[str],
        explicit_container_ids: Iterable[str] = (),
        allowed_project_prefixes: Iterable[str] = (),
    ) -> bool:
        cid = str(getattr(container, "id", "") or "")
        explicit_set = {str(x).strip() for x in explicit_container_ids if str(x).strip()}
        labels = dict(getattr(container, "labels", None) or {})
        project_label = str(labels.get("com.docker.compose.project") or "").strip().lower()
        name = str(getattr(container, "name", "") or "").strip().lower()

        prefixes: list[str] = [p.lower() for p in allowed_project_prefixes if p]
        if trial_name:
            env_proj = sanitize_compose_project_name(f"{trial_name}__env").lower()
            ver_prefix = sanitize_compose_project_name(f"{trial_name}__verifier__").lower()
            prefixes.extend([env_proj, ver_prefix])

        # Verify compose project ownership or name match — NEVER match empty identifiers
        for pref in prefixes:
            if not pref:
                continue
            if project_label == pref or project_label.startswith(pref):
                return True
            if name.startswith(pref):
                return True

        # If caller explicitly recorded container IDs for this trial, verify label isn't another compose project
        if cid and cid in explicit_set:
            if project_label and prefixes:
                return False
            return True
        return False

    def cleanup_trial_containers(
        self,
        *,
        trial_name: Optional[str],
        explicit_container_ids: Iterable[str] = (),
        allowed_project_prefixes: Iterable[str] = (),
    ) -> ContainerCleanupReport:
        if not self.settings.harbor_cleanup_enabled:
            return ContainerCleanupReport(
                status=CLEANUP_PENDING,
                trial_name=trial_name,
                expected_project_prefixes=list(allowed_project_prefixes),
            )

        clean_trial = (trial_name or "").strip()
        prefixes = list(dict.fromkeys(
            [*(self.expected_compose_projects_for_trial(clean_trial) if clean_trial else []), *allowed_project_prefixes]
        ))
        explicit_ids = [str(x).strip() for x in explicit_container_ids if str(x).strip()]

        if not clean_trial and not prefixes and not explicit_ids:
            return ContainerCleanupReport(
                status=CLEANUP_OWNERSHIP_UNVERIFIED,
                trial_name=trial_name,
                errors=["No trial_name, compose project prefix, or verified container IDs supplied."],
            )

        client = None
        try:
            client = self._get_client()
            all_containers = list(client.containers.list(all=True))
        except (DockerException, Exception) as exc:
            return ContainerCleanupReport(
                status=CLEANUP_REMOVE_FAILED,
                trial_name=trial_name,
                expected_project_prefixes=prefixes,
                errors=[f"Docker daemon error while listing containers: {exc}"],
            )

        owned: list[Any] = []
        skipped: list[str] = []
        for cont in all_containers:
            cid = str(getattr(cont, "id", "") or "")
            if self.container_belongs_to_trial(
                cont,
                trial_name=clean_trial or None,
                explicit_container_ids=explicit_ids,
                allowed_project_prefixes=prefixes,
            ):
                owned.append(cont)
            else:
                if cid in explicit_ids:
                    skipped.append(cid)

        if skipped and not owned:
            return ContainerCleanupReport(
                status=CLEANUP_OWNERSHIP_UNVERIFIED,
                trial_name=trial_name,
                expected_project_prefixes=prefixes,
                skipped_unowned_ids=skipped,
                errors=["Candidate container IDs failed trial ownership verification."],
            )

        if not owned:
            return ContainerCleanupReport(
                status=CLEANUP_ALREADY_REMOVED,
                trial_name=trial_name,
                expected_project_prefixes=prefixes,
                skipped_unowned_ids=skipped,
            )

        identified_ids = [str(getattr(c, "id", "")) for c in owned]
        stopped_ids: list[str] = []
        removed_ids: list[str] = []
        errors: list[str] = []
        stop_failed = False
        remove_failed = False

        max_attempts = 1 + max(0, int(self.settings.harbor_cleanup_retry_limit))
        grace_sec = int(self.settings.harbor_cleanup_graceful_timeout_sec)

        for cont in owned:
            cid = str(getattr(cont, "id", ""))
            cont_status = str(getattr(cont, "status", "") or "").lower()
            if cont_status in ("running", "paused", "restarting"):
                try:
                    cont.stop(timeout=grace_sec)
                    stopped_ids.append(cid)
                except NotFound:
                    continue
                except (APIError, DockerException, Exception) as exc:
                    stop_failed = True
                    errors.append(f"Failed stopping owned container '{cid[:12]}': {exc}")

            removed_this = False
            for attempt in range(max_attempts):
                try:
                    cont.remove(force=True, v=True)
                    removed_ids.append(cid)
                    removed_this = True
                    break
                except NotFound:
                    removed_ids.append(cid)
                    removed_this = True
                    break
                except (APIError, DockerException, Exception) as exc:
                    if attempt + 1 >= max_attempts:
                        remove_failed = True
                        errors.append(f"Failed removing owned container '{cid[:12]}': {exc}")
                    else:
                        time.sleep(0.5)
            if not removed_this and cid not in removed_ids:
                remove_failed = True

        # Post-cleanup verification scan
        remaining_ids: list[str] = []
        try:
            refreshed = list(client.containers.list(all=True))
            for cont in refreshed:
                cid = str(getattr(cont, "id", "") or "")
                if self.container_belongs_to_trial(
                    cont,
                    trial_name=clean_trial or None,
                    explicit_container_ids=identified_ids,
                    allowed_project_prefixes=prefixes,
                ):
                    remaining_ids.append(cid)
        except Exception as exc:
            errors.append(f"Post-cleanup verification scan failed: {exc}")
            remaining_ids = [cid for cid in identified_ids if cid not in removed_ids]

        if stop_failed and remaining_ids:
            final_status = CLEANUP_STOP_FAILED
        elif remove_failed or remaining_ids:
            final_status = CLEANUP_REMOVE_FAILED
        else:
            final_status = CLEANUP_CLEANED

        if client is not None:
            try:
                client.close()
            except Exception:
                pass

        return ContainerCleanupReport(
            status=final_status,
            trial_name=trial_name,
            expected_project_prefixes=prefixes,
            identified_container_ids=identified_ids,
            stopped_container_ids=stopped_ids,
            removed_container_ids=removed_ids,
            remaining_container_ids=remaining_ids,
            skipped_unowned_ids=skipped,
            errors=errors,
        )

    def reconcile_orphaned_containers(
        self,
        db: Session,
        *,
        job_id: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Idempotently clean up leftover owned containers for incomplete/interrupted validation runs."""
        if job_id:
            runs = TaskRepository.list_validation_runs_for_job(db, job_id)
        else:
            from sqlalchemy import select
            from core.models import ValidationRun

            runs = list(
                db.scalars(
                    select(ValidationRun).where(
                        ValidationRun.cleanup_status.in_(
                            [CLEANUP_PENDING, CLEANUP_STOP_FAILED, CLEANUP_REMOVE_FAILED]
                        )
                    )
                ).all()
            )
        reconciled: list[dict[str, Any]] = []
        for run in runs:
            if run.cleanup_status in (CLEANUP_CLEANED, CLEANUP_ALREADY_REMOVED):
                continue
            meta = dict(run.validation_metadata_json or {})
            trial_name = str(meta.get("trial_name") or run.harbor_trial_id or "").strip()
            prefixes = list(meta.get("compose_project_prefixes") or [])
            if not trial_name and not prefixes and not run.container_ids_json:
                continue
            report = self.cleanup_trial_containers(
                trial_name=trial_name or None,
                explicit_container_ids=run.container_ids_json or [],
                allowed_project_prefixes=prefixes,
            )
            TaskRepository.update_validation_run_cleanup(
                db,
                str(run.id),
                cleanup_status=report.status,
                container_ids_json=report.identified_container_ids or list(run.container_ids_json or []),
                cleanup_report=report.to_dict(),
            )
            reconciled.append({"validation_run_id": str(run.id), **report.to_dict()})
        return reconciled

"""
Repository / data-access layer for RepoTask Forge core entities.
Separates ORM queries, state-transition enforcement, and transaction boundaries
from FastAPI endpoint handlers and services.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.models import (
    AUDIT_OUTCOMES,
    BASELINE_STATUSES,
    CLEANUP_STATUSES,
    EVIDENCE_BUNDLE_STATUSES,
    EXECUTION_RUN_STATUSES,
    JOB_OUTBOX_STATUSES,
    JOB_STATUSES,
    LLM_CALL_STATUSES,
    LLM_COST_STATUSES,
    LLM_TOKEN_SOURCES,
    NOVELTY_STATUSES,
    QUALITY_SELECTION_STATUSES,
    REPO_INDEX_STATUSES,
    SPEC_LINT_STATUSES,
    STAGE_STATUSES,
    USER_ROLES,
    Artifact,
    AuditLog,
    BaselineVerification,
    EvidenceBundle,
    ExecutionRun,
    FeatureCandidate,
    FeatureSpecification,
    GenerationJob,
    HarborTask,
    JobEvent,
    JobLog,
    JobOutbox,
    LLMCallLog,
    PipelineStage,
    Project,
    QualityReport,
    ReferencePatch,
    Repository,
    RepositoryIndex,
    RepositorySnapshot,
    TestSuite,
    User,
    ValidationRun,
    utcnow,
)
from core.redaction import redact_mapping, redact_string


class InvalidStateTransitionError(ValueError):
    """Raised when a job or stage attempts an illegal status transition."""


class StaleExecutionLeaseError(RuntimeError):
    """Raised when a worker attempts to mutate a job/stage whose lease was superseded."""


class StageAlreadyClaimedError(RuntimeError):
    """Raised when another active worker currently holds a valid lease on a stage."""


class DependencyNotSatisfiedError(RuntimeError):
    """Raised when attempting to execute a stage before its DAG dependencies complete."""


_JOB_TRANSITIONS: dict[str, frozenset[str]] = {
    "queued": frozenset({"running", "cancelled", "failed"}),
    "running": frozenset({"completed", "failed", "cancelled", "interrupted"}),
    "interrupted": frozenset({"queued", "running", "cancelled", "failed"}),
    "completed": frozenset(),
    "failed": frozenset({"queued", "running"}),
    "cancelled": frozenset(),
}

_STAGE_TRANSITIONS: dict[str, frozenset[str]] = {
    "pending": frozenset({"running", "skipped", "cancelled", "failed"}),
    "running": frozenset({"completed", "failed", "cancelled"}),
    "failed": frozenset({"running", "skipped", "cancelled"}),
    "completed": frozenset(),
    "skipped": frozenset(),
    "cancelled": frozenset(),
}


class UserRepository:
    @staticmethod
    def get_by_id(db: Session, user_id: str) -> Optional[User]:
        return db.get(User, user_id)

    @staticmethod
    def get_by_username(db: Session, username: str) -> Optional[User]:
        return db.scalar(select(User).where(User.username == username))

    @staticmethod
    def get_by_email(db: Session, email: str) -> Optional[User]:
        return db.scalar(select(User).where(User.email == email))

    @staticmethod
    def count_all(db: Session) -> int:
        return len(db.scalars(select(User.id)).all())

    @staticmethod
    def count_admins(db: Session) -> int:
        return len(db.scalars(select(User.id).where(User.role == "admin")).all())

    @staticmethod
    def create(
        db: Session,
        *,
        username: str,
        email: str,
        hashed_password: str,
        role: str = "viewer",
        is_active: bool = True,
    ) -> User:
        if role not in USER_ROLES:
            raise ValueError(f"Invalid role '{role}'. Must be one of {USER_ROLES}.")
        user = User(
            username=username,
            email=email,
            hashed_password=hashed_password,
            role=role,
            is_active=is_active,
        )
        db.add(user)
        db.flush()
        return user

    @staticmethod
    def list_all(db: Session) -> list[User]:
        return list(db.scalars(select(User).order_by(User.created_at.asc())).all())


class RepositoryRegistry:
    @staticmethod
    def get_by_slug(db: Session, slug: str) -> Optional[Repository]:
        return db.scalar(select(Repository).where(Repository.slug == slug))

    @staticmethod
    def upsert_allowlisted(
        db: Session,
        *,
        slug: str,
        owner_name: str,
        repo_name: str,
        remote_url: str,
        language: str,
        package_manager: str,
        test_runner: str,
        license_spdx: str,
        is_allowlisted: bool = True,
    ) -> Repository:
        existing = RepositoryRegistry.get_by_slug(db, slug)
        if existing:
            existing.remote_url = remote_url
            existing.language = language
            existing.package_manager = package_manager
            existing.test_runner = test_runner
            existing.license_spdx = license_spdx
            existing.is_allowlisted = is_allowlisted
            db.flush()
            return existing
        repo = Repository(
            slug=slug,
            owner_name=owner_name,
            repo_name=repo_name,
            remote_url=remote_url,
            language=language,
            package_manager=package_manager,
            test_runner=test_runner,
            license_spdx=license_spdx,
            is_allowlisted=is_allowlisted,
        )
        db.add(repo)
        db.flush()
        return repo

    @staticmethod
    def list_all(db: Session) -> list[Repository]:
        return list(db.scalars(select(Repository).order_by(Repository.slug.asc())).all())


class ProjectRepository:
    @staticmethod
    def create(
        db: Session,
        *,
        owner_id: str,
        repository_id: str,
        name: str,
        description: str = "",
        target_task_count: int = 5,
        config_overrides_json: Optional[dict[str, Any]] = None,
    ) -> Project:
        project = Project(
            owner_id=owner_id,
            repository_id=repository_id,
            name=name,
            description=description,
            target_task_count=target_task_count,
            config_overrides_json=config_overrides_json or {},
        )
        db.add(project)
        db.flush()
        return project

    @staticmethod
    def get(db: Session, project_id: str) -> Optional[Project]:
        return db.get(Project, project_id)

    @staticmethod
    def get_owned(db: Session, project_id: str, owner_id: str) -> Optional[Project]:
        return db.scalar(
            select(Project).where(Project.id == project_id, Project.owner_id == owner_id)
        )

    @staticmethod
    def list_for_owner(db: Session, owner_id: str) -> list[Project]:
        return list(
            db.scalars(
                select(Project)
                .where(Project.owner_id == owner_id)
                .order_by(Project.created_at.desc())
            ).all()
        )

    @staticmethod
    def list_all(db: Session) -> list[Project]:
        return list(db.scalars(select(Project).order_by(Project.created_at.desc())).all())


class SnapshotRepository:
    @staticmethod
    def create(
        db: Session,
        *,
        repository_id: str,
        git_ref: str,
        commit_sha: str,
        is_clean: bool = True,
        repo_size_bytes: int = 0,
        mirror_artifact_id: Optional[str] = None,
        tag_object_sha: Optional[str] = None,
        commit_timestamp: Optional[datetime] = None,
        package_version: Optional[str] = None,
        license_spdx: Optional[str] = None,
        verification_json: Optional[dict[str, Any]] = None,
    ) -> RepositorySnapshot:
        if len(commit_sha) != 40:
            raise ValueError("commit_sha must be a full 40-character SHA.")
        snap = RepositorySnapshot(
            repository_id=repository_id,
            git_ref=git_ref,
            commit_sha=commit_sha,
            is_clean=is_clean,
            repo_size_bytes=repo_size_bytes,
            mirror_artifact_id=mirror_artifact_id,
            tag_object_sha=tag_object_sha,
            commit_timestamp=commit_timestamp,
            package_version=package_version,
            license_spdx=license_spdx,
            verification_json=verification_json or {},
        )
        db.add(snap)
        db.flush()
        return snap

    @staticmethod
    def get(db: Session, snapshot_id: str) -> Optional[RepositorySnapshot]:
        return db.get(RepositorySnapshot, snapshot_id)

    @staticmethod
    def get_by_repo_and_sha(
        db: Session, repository_id: str, commit_sha: str
    ) -> Optional[RepositorySnapshot]:
        return db.scalar(
            select(RepositorySnapshot).where(
                RepositorySnapshot.repository_id == repository_id,
                RepositorySnapshot.commit_sha == commit_sha,
            )
        )


class BaselineRepository:
    @staticmethod
    def record(
        db: Session,
        *,
        snapshot_id: str,
        status: str,
        install_cmd: str,
        test_cmd: str,
        total_collected: int = 0,
        passed: int = 0,
        failed: int = 0,
        skipped: int = 0,
        xfailed: int = 0,
        deselected: int = 0,
        duration_sec: float = 0.0,
        nodeids_artifact_id: Optional[str] = None,
        report_artifact_id: Optional[str] = None,
        failure_classification: Optional[str] = None,
        failure_details: Optional[str] = None,
        environment_json: Optional[dict[str, Any]] = None,
    ) -> BaselineVerification:
        if status not in BASELINE_STATUSES:
            raise ValueError(f"Invalid baseline status '{status}'.")
        row = BaselineVerification(
            snapshot_id=snapshot_id,
            status=status,
            install_cmd=install_cmd,
            test_cmd=test_cmd,
            total_collected=total_collected,
            passed=passed,
            failed=failed,
            skipped=skipped,
            xfailed=xfailed,
            deselected=deselected,
            duration_sec=duration_sec,
            nodeids_artifact_id=nodeids_artifact_id,
            report_artifact_id=report_artifact_id,
            failure_classification=failure_classification,
            failure_details=failure_details,
            environment_json=environment_json or {},
        )
        db.add(row)
        db.flush()
        return row

    @staticmethod
    def list_for_snapshot(db: Session, snapshot_id: str) -> list[BaselineVerification]:
        return list(
            db.scalars(
                select(BaselineVerification)
                .where(BaselineVerification.snapshot_id == snapshot_id)
                .order_by(BaselineVerification.verified_at.desc())
            ).all()
        )


class JobRepository:
    @staticmethod
    def create(
        db: Session,
        *,
        project_id: str,
        owner_id: str,
        snapshot_id: Optional[str] = None,
        config_snapshot_json: Optional[dict[str, Any]] = None,
        stage_names: Optional[list[str]] = None,
        stage_max_retries: Optional[dict[str, int]] = None,
    ) -> GenerationJob:
        job = GenerationJob(
            project_id=project_id,
            snapshot_id=snapshot_id,
            owner_id=owner_id,
            status="queued",
            config_snapshot_json=config_snapshot_json or {},
        )
        db.add(job)
        db.flush()

        retries_map = stage_max_retries or {}
        for order, name in enumerate(stage_names or [], start=1):
            db.add(
                PipelineStage(
                    job_id=job.id,
                    stage_name=name,
                    stage_order=order,
                    status="pending",
                    max_retries=retries_map.get(name, 2),
                )
            )
        db.flush()
        return job

    @staticmethod
    def create_with_outbox(
        db: Session,
        *,
        project_id: str,
        owner_id: str,
        snapshot_id: Optional[str] = None,
        config_snapshot_json: Optional[dict[str, Any]] = None,
        stage_names: list[str],
        stage_max_retries: Optional[dict[str, int]] = None,
        task_name: str,
        queue_name: str,
    ) -> tuple[GenerationJob, JobOutbox]:
        """Atomically create GenerationJob, all PipelineStage rows, and initial JobOutbox."""
        job = JobRepository.create(
            db,
            project_id=project_id,
            owner_id=owner_id,
            snapshot_id=snapshot_id,
            config_snapshot_json=config_snapshot_json,
            stage_names=stage_names,
            stage_max_retries=stage_max_retries,
        )
        outbox = JobOutbox(
            job_id=job.id,
            task_name=task_name,
            queue_name=queue_name,
            idempotency_key=f"job:{job.id}:dispatch:1",
            payload_json={"job_id": str(job.id), "project_id": str(project_id)},
            status="pending",
            attempts=0,
            next_attempt_at=utcnow(),
        )
        db.add(outbox)
        db.flush()
        return job, outbox

    @staticmethod
    def get(db: Session, job_id: str) -> Optional[GenerationJob]:
        return db.get(GenerationJob, job_id)

    @staticmethod
    def list_stages(db: Session, job_id: str) -> list[PipelineStage]:
        return list(
            db.scalars(
                select(PipelineStage)
                .where(PipelineStage.job_id == job_id)
                .order_by(PipelineStage.stage_order.asc())
            ).all()
        )

    @staticmethod
    def get_stage(
        db: Session, job_id: str, stage_name: str
    ) -> Optional[PipelineStage]:
        return db.scalar(
            select(PipelineStage).where(
                PipelineStage.job_id == job_id, PipelineStage.stage_name == stage_name
            )
        )

    @staticmethod
    def get_owned(db: Session, job_id: str, owner_id: str) -> Optional[GenerationJob]:
        return db.scalar(
            select(GenerationJob).where(
                GenerationJob.id == job_id, GenerationJob.owner_id == owner_id
            )
        )

    @staticmethod
    def list_for_owner(db: Session, owner_id: str) -> list[GenerationJob]:
        return list(
            db.scalars(
                select(GenerationJob)
                .where(GenerationJob.owner_id == owner_id)
                .order_by(GenerationJob.created_at.desc())
            ).all()
        )

    @staticmethod
    def claim_job_execution(
        db: Session,
        job_id: str,
        *,
        worker_id: str,
        lease_token: str,
        lease_duration_sec: int,
    ) -> GenerationJob:
        """Atomically claim or renew a GenerationJob execution lease with row locking."""
        job = db.scalar(
            select(GenerationJob).where(GenerationJob.id == job_id).with_for_update()
        )
        if not job:
            raise LookupError(f"GenerationJob '{job_id}' not found.")
        if job.status in ("completed", "failed", "cancelled"):
            raise InvalidStateTransitionError(
                f"GenerationJob '{job_id}' is already terminal ({job.status})."
            )
        now = utcnow()
        if job.cancel_requested:
            raise InvalidStateTransitionError(
                f"GenerationJob '{job_id}' has pending cancellation request."
            )
        if job.status == "running" and job.lease_expires_at is not None:
            exp = job.lease_expires_at
            if exp.tzinfo is None:
                from datetime import timezone as _tz
                exp = exp.replace(tzinfo=_tz.utc)
            if exp > now and job.worker_id and job.worker_id != worker_id and job.lease_token != lease_token:
                raise StageAlreadyClaimedError(
                    f"GenerationJob '{job_id}' holds active lease by worker '{job.worker_id}'."
                )

        job.status = "running"
        if job.started_at is None:
            job.started_at = now
        job.worker_id = worker_id
        job.lease_token = lease_token
        job.lease_expires_at = now + timedelta(seconds=lease_duration_sec)
        db.flush()
        return job

    @staticmethod
    def renew_job_lease(
        db: Session,
        job_id: str,
        *,
        lease_token: str,
        lease_duration_sec: int,
    ) -> GenerationJob:
        job = db.scalar(
            select(GenerationJob).where(GenerationJob.id == job_id).with_for_update()
        )
        if not job:
            raise LookupError(f"GenerationJob '{job_id}' not found.")
        if job.lease_token != lease_token:
            raise StaleExecutionLeaseError(
                f"Stale lease token on GenerationJob '{job_id}'."
            )
        job.lease_expires_at = utcnow() + timedelta(seconds=lease_duration_sec)
        db.flush()
        return job

    @staticmethod
    def renew_stage_and_job_lease(
        db: Session,
        job_id: str,
        stage_name: str,
        *,
        job_lease_token: str,
        stage_lease_token: str,
        lease_duration_sec: int,
    ) -> tuple[GenerationJob, PipelineStage]:
        """Atomically renew both parent job and running stage leases with fencing validation."""
        job = db.scalar(
            select(GenerationJob).where(GenerationJob.id == job_id).with_for_update()
        )
        if not job:
            raise LookupError(f"GenerationJob '{job_id}' not found.")
        if job.lease_token != job_lease_token:
            raise StaleExecutionLeaseError(
                f"Stale lease token on GenerationJob '{job_id}'."
            )
        stage = db.scalar(
            select(PipelineStage)
            .where(
                PipelineStage.job_id == job_id,
                PipelineStage.stage_name == stage_name,
            )
            .with_for_update()
        )
        if not stage:
            raise LookupError(f"Stage '{stage_name}' not found for job '{job_id}'.")
        if stage.lease_token != stage_lease_token:
            raise StaleExecutionLeaseError(
                f"Stale lease token on stage '{stage_name}' of job '{job_id}'."
            )
        expiry = utcnow() + timedelta(seconds=lease_duration_sec)
        job.lease_expires_at = expiry
        stage.lease_expires_at = expiry
        db.flush()
        return job, stage

    @staticmethod
    def claim_stage_execution(
        db: Session,
        job_id: str,
        stage_name: str,
        *,
        worker_id: str,
        lease_token: str,
        lease_duration_sec: int,
        dependencies: tuple[str, ...] = (),
    ) -> PipelineStage:
        """Atomically claim a pending/retryable stage after verifying DAG dependencies."""
        stages = {
            s.stage_name: s
            for s in db.scalars(
                select(PipelineStage)
                .where(PipelineStage.job_id == job_id)
                .with_for_update()
            ).all()
        }
        stage = stages.get(stage_name)
        if not stage:
            raise LookupError(f"PipelineStage '{stage_name}' for job '{job_id}' not found.")
        if stage.status == "completed":
            raise InvalidStateTransitionError(
                f"PipelineStage '{stage_name}' is already completed."
            )
        if stage.status in ("skipped", "cancelled"):
            raise InvalidStateTransitionError(
                f"PipelineStage '{stage_name}' is terminal ({stage.status})."
            )
        for dep in dependencies:
            dep_stage = stages.get(dep)
            if not dep_stage or dep_stage.status not in ("completed", "skipped"):
                raise DependencyNotSatisfiedError(
                    f"Dependency '{dep}' for stage '{stage_name}' is '{dep_stage.status if dep_stage else 'missing'}'."
                )

        now = utcnow()
        if stage.status == "running" and stage.lease_expires_at is not None:
            exp = stage.lease_expires_at
            if exp.tzinfo is None:
                from datetime import timezone as _tz
                exp = exp.replace(tzinfo=_tz.utc)
            if exp > now:
                raise StageAlreadyClaimedError(
                    f"PipelineStage '{stage_name}' is actively leased by '{stage.worker_id}'."
                )

        stage.status = "running"
        stage.attempt_count += 1
        stage.worker_id = worker_id
        stage.lease_token = lease_token
        stage.lease_expires_at = now + timedelta(seconds=lease_duration_sec)
        stage.started_at = now
        stage.error_message = None
        stage.failure_classification = None
        db.flush()
        return stage

    @staticmethod
    def complete_stage(
        db: Session,
        job_id: str,
        stage_name: str,
        *,
        lease_token: str,
        metrics_json: Optional[dict[str, Any]] = None,
        output_artifact_id: Optional[str] = None,
    ) -> PipelineStage:
        stage = db.scalar(
            select(PipelineStage)
            .where(PipelineStage.job_id == job_id, PipelineStage.stage_name == stage_name)
            .with_for_update()
        )
        if not stage:
            raise LookupError(f"PipelineStage '{stage_name}' not found.")
        if stage.lease_token != lease_token:
            raise StaleExecutionLeaseError(
                f"Stale worker attempted to complete stage '{stage_name}'."
            )
        if stage.status != "running":
            raise InvalidStateTransitionError(
                f"Cannot complete stage '{stage_name}' from status '{stage.status}'."
            )
        stage.status = "completed"
        stage.failure_classification = "SUCCESS"
        stage.finished_at = utcnow()
        stage.lease_expires_at = None
        if metrics_json is not None:
            stage.metrics_json = metrics_json
        if output_artifact_id is not None:
            stage.output_artifact_id = output_artifact_id
        db.flush()
        return stage

    @staticmethod
    def fail_stage(
        db: Session,
        job_id: str,
        stage_name: str,
        *,
        lease_token: str,
        error_message: str,
        failure_classification: str = "FAILED",
        metrics_json: Optional[dict[str, Any]] = None,
        final_status: str = "failed",
    ) -> PipelineStage:
        if final_status not in ("failed", "cancelled"):
            raise ValueError(f"Invalid failure status '{final_status}'.")
        stage = db.scalar(
            select(PipelineStage)
            .where(PipelineStage.job_id == job_id, PipelineStage.stage_name == stage_name)
            .with_for_update()
        )
        if not stage:
            raise LookupError(f"PipelineStage '{stage_name}' not found.")
        if stage.lease_token != lease_token:
            raise StaleExecutionLeaseError(
                f"Stale worker attempted to fail stage '{stage_name}'."
            )
        stage.status = final_status
        stage.error_message = redact_string(error_message)
        stage.failure_classification = failure_classification
        stage.finished_at = utcnow()
        stage.lease_expires_at = None
        if metrics_json is not None:
            stage.metrics_json = metrics_json
        db.flush()
        return stage

    @staticmethod
    def request_cancel(
        db: Session, job_id: str, *, reason: Optional[str] = None
    ) -> GenerationJob:
        job = db.scalar(
            select(GenerationJob).where(GenerationJob.id == job_id).with_for_update()
        )
        if not job:
            raise LookupError(f"GenerationJob '{job_id}' not found.")
        job.cancel_requested = True
        if reason:
            job.cancel_reason = redact_string(reason)
        if job.status in ("queued", "interrupted"):
            JobRepository._cancel_job_and_pending_stages(db, job, reason=reason)
        db.flush()
        return job

    @staticmethod
    def _cancel_job_and_pending_stages(
        db: Session, job: GenerationJob, *, reason: Optional[str] = None
    ) -> None:
        now = utcnow()
        job.status = "cancelled"
        job.finished_at = now
        job.lease_expires_at = None
        if reason:
            job.cancel_reason = redact_string(reason)
        stages = db.scalars(
            select(PipelineStage)
            .where(PipelineStage.job_id == job.id)
            .with_for_update()
        ).all()
        for stage in stages:
            if stage.status in ("pending", "running", "failed"):
                stage.status = "cancelled"
                stage.failure_classification = "CANCELLED"
                stage.finished_at = now
                stage.lease_expires_at = None

    @staticmethod
    def mark_job_cancelled(
        db: Session, job_id: str, *, reason: Optional[str] = None
    ) -> GenerationJob:
        job = db.scalar(
            select(GenerationJob).where(GenerationJob.id == job_id).with_for_update()
        )
        if not job:
            raise LookupError(f"GenerationJob '{job_id}' not found.")
        if job.status == "cancelled":
            return job
        if job.status not in ("queued", "running", "interrupted"):
            raise InvalidStateTransitionError(
                f"Cannot cancel job '{job_id}' in status '{job.status}'."
            )
        job.cancel_requested = True
        JobRepository._cancel_job_and_pending_stages(db, job, reason=reason)
        db.flush()
        return job

    @staticmethod
    def list_stale_running_jobs(
        db: Session, *, now: Optional[datetime] = None
    ) -> list[GenerationJob]:
        cutoff = now or utcnow()
        return list(
            db.scalars(
                select(GenerationJob).where(
                    GenerationJob.status == "running",
                    GenerationJob.lease_expires_at.is_not(None),
                    GenerationJob.lease_expires_at < cutoff,
                )
            ).all()
        )

    @staticmethod
    def transition_status(
        db: Session, job_id: str, new_status: str, *, error_message: Optional[str] = None
    ) -> GenerationJob:
        if new_status not in JOB_STATUSES:
            raise ValueError(f"Unknown job status '{new_status}'.")
        job = db.scalar(
            select(GenerationJob).where(GenerationJob.id == job_id).with_for_update()
        )
        if not job:
            raise LookupError(f"GenerationJob '{job_id}' not found.")
        if job.status != new_status and new_status not in _JOB_TRANSITIONS.get(job.status, frozenset()):
            raise InvalidStateTransitionError(
                f"Cannot transition GenerationJob '{job_id}' from '{job.status}' to '{new_status}'."
            )
        now = utcnow()
        job.status = new_status
        if new_status == "running" and job.started_at is None:
            job.started_at = now
        if new_status in ("completed", "failed", "cancelled", "interrupted"):
            job.finished_at = now
            job.lease_expires_at = None
        if error_message is not None:
            job.error_message = redact_string(error_message)
        db.flush()
        return job

    @staticmethod
    def transition_stage(
        db: Session,
        job_id: str,
        stage_name: str,
        new_status: str,
        *,
        error_message: Optional[str] = None,
        metrics_json: Optional[dict[str, Any]] = None,
        output_artifact_id: Optional[str] = None,
    ) -> PipelineStage:
        if new_status not in STAGE_STATUSES:
            raise ValueError(f"Unknown stage status '{new_status}'.")
        stage = db.scalar(
            select(PipelineStage)
            .where(PipelineStage.job_id == job_id, PipelineStage.stage_name == stage_name)
            .with_for_update()
        )
        if not stage:
            raise LookupError(f"PipelineStage '{stage_name}' for job '{job_id}' not found.")
        if stage.status != new_status and new_status not in _STAGE_TRANSITIONS.get(stage.status, frozenset()):
            raise InvalidStateTransitionError(
                f"Cannot transition PipelineStage '{stage_name}' from '{stage.status}' to '{new_status}'."
            )
        now = utcnow()
        stage.status = new_status
        if new_status == "running":
            stage.attempt_count += 1
            stage.started_at = now
        if new_status in ("completed", "failed", "skipped", "cancelled"):
            stage.finished_at = now
            stage.lease_expires_at = None
        if error_message is not None:
            stage.error_message = redact_string(error_message)
        if metrics_json is not None:
            stage.metrics_json = metrics_json
        if output_artifact_id is not None:
            stage.output_artifact_id = output_artifact_id
        db.flush()
        return stage


class TaskRepository:
    @staticmethod
    def create_candidate(
        db: Session,
        *,
        job_id: str,
        title: str,
        target_subsystem: str,
        proposal_summary: str,
        target_files_json: Optional[list[str]] = None,
        task_type: str = "feature",
        snapshot_id: Optional[str] = None,
        candidate_key: Optional[str] = None,
        rationale: str = "",
        acceptance_criteria_outline_json: Optional[list[str]] = None,
        novelty_status: str = "pending",
        novelty_evidence_json: Optional[dict[str, Any]] = None,
        verification_checks_json: Optional[dict[str, Any]] = None,
        score_breakdown_json: Optional[dict[str, Any]] = None,
        rank_score: float = 0.0,
        selected_for_generation: bool = False,
    ) -> FeatureCandidate:
        if novelty_status not in NOVELTY_STATUSES:
            raise ValueError(f"Invalid novelty_status '{novelty_status}'.")
        candidate = FeatureCandidate(
            job_id=job_id,
            snapshot_id=snapshot_id,
            candidate_key=candidate_key,
            title=title,
            target_subsystem=target_subsystem,
            target_files_json=target_files_json or [],
            proposal_summary=proposal_summary,
            rationale=rationale,
            acceptance_criteria_outline_json=acceptance_criteria_outline_json or [],
            task_type=task_type,
            novelty_status=novelty_status,
            novelty_evidence_json=novelty_evidence_json or {},
            verification_checks_json=verification_checks_json or {},
            score_breakdown_json=score_breakdown_json or {},
            rank_score=rank_score,
            selected_for_generation=selected_for_generation,
        )
        db.add(candidate)
        db.flush()
        return candidate

    @staticmethod
    def list_candidates_for_job(db: Session, job_id: str) -> list[FeatureCandidate]:
        return list(
            db.scalars(
                select(FeatureCandidate)
                .where(FeatureCandidate.job_id == job_id)
                .order_by(FeatureCandidate.rank_score.desc(), FeatureCandidate.created_at.asc())
            ).all()
        )

    @staticmethod
    def update_candidate_novelty(
        db: Session,
        candidate_id: str,
        *,
        novelty_status: str,
        novelty_evidence_json: Optional[dict[str, Any]] = None,
        verification_checks_json: Optional[dict[str, Any]] = None,
        selected_for_generation: Optional[bool] = None,
        rank_score: Optional[float] = None,
        score_breakdown_json: Optional[dict[str, Any]] = None,
    ) -> FeatureCandidate:
        if novelty_status not in NOVELTY_STATUSES:
            raise ValueError(f"Invalid novelty_status '{novelty_status}'.")
        row = db.get(FeatureCandidate, candidate_id)
        if not row:
            raise LookupError(f"FeatureCandidate '{candidate_id}' not found.")
        row.novelty_status = novelty_status
        if novelty_evidence_json is not None:
            row.novelty_evidence_json = novelty_evidence_json
        if verification_checks_json is not None:
            row.verification_checks_json = verification_checks_json
        if selected_for_generation is not None:
            row.selected_for_generation = selected_for_generation
        if rank_score is not None:
            row.rank_score = rank_score
        if score_breakdown_json is not None:
            row.score_breakdown_json = score_breakdown_json
        db.flush()
        return row

    @staticmethod
    def create_specification(
        db: Session,
        *,
        candidate_id: str,
        version: int = 1,
        instruction_md_artifact_id: Optional[str] = None,
        spec_json_artifact_id: Optional[str] = None,
        leakage_check_passed: bool = False,
        lint_status: str = "pending",
        lint_findings_json: Optional[list[dict[str, Any]]] = None,
        clarity_score: Optional[float] = None,
        clarity_breakdown_json: Optional[dict[str, Any]] = None,
        repair_attempts: int = 0,
        immutable_locked: bool = False,
        content_sha256: Optional[str] = None,
    ) -> FeatureSpecification:
        if lint_status not in SPEC_LINT_STATUSES:
            raise ValueError(f"Invalid lint_status '{lint_status}'.")
        spec = FeatureSpecification(
            candidate_id=candidate_id,
            version=version,
            instruction_md_artifact_id=instruction_md_artifact_id,
            spec_json_artifact_id=spec_json_artifact_id,
            leakage_check_passed=leakage_check_passed,
            lint_status=lint_status,
            lint_findings_json=lint_findings_json or [],
            clarity_score=clarity_score,
            clarity_breakdown_json=clarity_breakdown_json or {},
            repair_attempts=repair_attempts,
            immutable_locked=immutable_locked,
            content_sha256=content_sha256,
        )
        db.add(spec)
        db.flush()
        return spec

    @staticmethod
    def list_specifications_for_job(db: Session, job_id: str) -> list[FeatureSpecification]:
        return list(
            db.scalars(
                select(FeatureSpecification)
                .join(FeatureCandidate, FeatureSpecification.candidate_id == FeatureCandidate.id)
                .where(FeatureCandidate.job_id == job_id)
                .order_by(FeatureCandidate.rank_score.desc(), FeatureSpecification.version.desc())
            ).all()
        )

    @staticmethod
    def create_reference_patch(
        db: Session,
        *,
        spec_id: str,
        snapshot_id: Optional[str] = None,
        version: int = 1,
        base_commit: Optional[str] = None,
        plan_artifact_id: Optional[str] = None,
        patch_artifact_id: Optional[str] = None,
        solve_sh_artifact_id: Optional[str] = None,
        patch_sha256: Optional[str] = None,
        files_changed_json: Optional[list[str]] = None,
        lines_added: int = 0,
        lines_removed: int = 0,
        git_apply_clean: bool = False,
        sast_passed: bool = False,
        verification_status: str = "pending",
        verification_report_json: Optional[dict[str, Any]] = None,
        repair_attempts: int = 0,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        llm_cost_usd: Optional[float] = None,
    ) -> ReferencePatch:
        patch = ReferencePatch(
            spec_id=spec_id,
            snapshot_id=snapshot_id,
            version=version,
            base_commit=base_commit,
            plan_artifact_id=plan_artifact_id,
            patch_artifact_id=patch_artifact_id,
            solve_sh_artifact_id=solve_sh_artifact_id,
            patch_sha256=patch_sha256,
            files_changed_json=files_changed_json or [],
            lines_added=lines_added,
            lines_removed=lines_removed,
            git_apply_clean=git_apply_clean,
            sast_passed=sast_passed,
            verification_status=verification_status,
            verification_report_json=verification_report_json or {},
            repair_attempts=repair_attempts,
            provider=provider,
            model=model,
            llm_cost_usd=llm_cost_usd,
        )
        db.add(patch)
        db.flush()
        return patch

    @staticmethod
    def list_patches_for_job(db: Session, job_id: str) -> list[ReferencePatch]:
        return list(
            db.scalars(
                select(ReferencePatch)
                .join(FeatureSpecification, ReferencePatch.spec_id == FeatureSpecification.id)
                .join(FeatureCandidate, FeatureSpecification.candidate_id == FeatureCandidate.id)
                .where(FeatureCandidate.job_id == job_id)
                .order_by(FeatureCandidate.rank_score.desc(), ReferencePatch.version.desc())
            ).all()
        )

    @staticmethod
    def create_test_suite(
        db: Session,
        *,
        patch_id: str,
        version: int = 1,
        fail_to_pass_json: Optional[list[str]] = None,
        pass_to_pass_json: Optional[list[str]] = None,
        test_files_artifact_id: Optional[str] = None,
        test_sh_artifact_id: Optional[str] = None,
        test_suite_sha256: Optional[str] = None,
        offline_policy_passed: bool = False,
        differential_status: str = "pending",
        criteria_mapping_json: Optional[dict[str, Any]] = None,
        baseline_execution_json: Optional[dict[str, Any]] = None,
        patched_execution_json: Optional[dict[str, Any]] = None,
        selection_report_json: Optional[dict[str, Any]] = None,
        provider: Optional[str] = None,
        model: Optional[str] = None,
    ) -> TestSuite:
        suite = TestSuite(
            patch_id=patch_id,
            version=version,
            fail_to_pass_json=fail_to_pass_json or [],
            pass_to_pass_json=pass_to_pass_json or [],
            test_files_artifact_id=test_files_artifact_id,
            test_sh_artifact_id=test_sh_artifact_id,
            test_suite_sha256=test_suite_sha256,
            offline_policy_passed=offline_policy_passed,
            differential_status=differential_status,
            criteria_mapping_json=criteria_mapping_json or {},
            baseline_execution_json=baseline_execution_json or {},
            patched_execution_json=patched_execution_json or {},
            selection_report_json=selection_report_json or {},
            provider=provider,
            model=model,
        )
        db.add(suite)
        db.flush()
        return suite

    @staticmethod
    def list_test_suites_for_job(db: Session, job_id: str) -> list[TestSuite]:
        return list(
            db.scalars(
                select(TestSuite)
                .join(ReferencePatch, TestSuite.patch_id == ReferencePatch.id)
                .join(FeatureSpecification, ReferencePatch.spec_id == FeatureSpecification.id)
                .join(FeatureCandidate, FeatureSpecification.candidate_id == FeatureCandidate.id)
                .where(FeatureCandidate.job_id == job_id)
                .order_by(FeatureCandidate.rank_score.desc(), TestSuite.version.desc())
            ).all()
        )

    @staticmethod
    def create_harbor_task(
        db: Session,
        *,
        job_id: str,
        task_slug: str,
        base_commit: str,
        candidate_id: Optional[str] = None,
        test_suite_id: Optional[str] = None,
        task_version: int = 1,
        harbor_schema_version: str = "1.4",
        harbor_version: Optional[str] = None,
        package_dir: Optional[str] = None,
        status: str = "pending",
        lint_passed: bool = False,
        lint_report_json: Optional[dict[str, Any]] = None,
        manifest_json: Optional[dict[str, Any]] = None,
        package_checksum_sha256: Optional[str] = None,
        package_artifact_id: Optional[str] = None,
    ) -> HarborTask:
        if len(base_commit) != 40:
            raise ValueError("base_commit must be a 40-character SHA.")
        task = HarborTask(
            job_id=job_id,
            candidate_id=candidate_id,
            test_suite_id=test_suite_id,
            task_slug=task_slug,
            task_version=task_version,
            base_commit=base_commit,
            harbor_schema_version=harbor_schema_version,
            harbor_version=harbor_version,
            package_dir=package_dir,
            status=status,
            lint_passed=lint_passed,
            lint_report_json=lint_report_json or {},
            manifest_json=manifest_json or {},
            package_checksum_sha256=package_checksum_sha256,
            package_artifact_id=package_artifact_id,
        )
        db.add(task)
        db.flush()
        return task

    @staticmethod
    def list_harbor_tasks_for_job(db: Session, job_id: str) -> list[HarborTask]:
        return list(
            db.scalars(
                select(HarborTask)
                .where(HarborTask.job_id == job_id)
                .order_by(HarborTask.task_slug.asc(), HarborTask.task_version.desc())
            ).all()
        )

    @staticmethod
    def record_validation_run(
        db: Session,
        *,
        harbor_task_id: str,
        mode: str,
        harbor_version: str,
        cli_command: str,
        status: str,
        reward: Optional[float] = None,
        exception_type: Optional[str] = None,
        duration_sec: float = 0.0,
        result_json_artifact_id: Optional[str] = None,
        stdout_artifact_id: Optional[str] = None,
        job_id: Optional[str] = None,
        harbor_run_id: Optional[str] = None,
        harbor_trial_id: Optional[str] = None,
        attempt_number: int = 1,
        exit_code: Optional[int] = None,
        cleanup_status: str = "CLEANUP_PENDING",
        container_ids_json: Optional[list[str]] = None,
        output_dir: Optional[str] = None,
        stderr_artifact_id: Optional[str] = None,
        test_stdout_artifact_id: Optional[str] = None,
        validation_metadata_json: Optional[dict[str, Any]] = None,
    ) -> ValidationRun:
        run = ValidationRun(
            harbor_task_id=harbor_task_id,
            job_id=job_id,
            mode=mode,
            harbor_version=harbor_version,
            harbor_run_id=harbor_run_id,
            harbor_trial_id=harbor_trial_id,
            attempt_number=attempt_number,
            cli_command=cli_command,
            exit_code=exit_code,
            status=status,
            reward=reward,
            exception_type=exception_type,
            cleanup_status=cleanup_status,
            container_ids_json=list(container_ids_json or []),
            output_dir=output_dir,
            duration_sec=duration_sec,
            result_json_artifact_id=result_json_artifact_id,
            stdout_artifact_id=stdout_artifact_id,
            stderr_artifact_id=stderr_artifact_id,
            test_stdout_artifact_id=test_stdout_artifact_id,
            validation_metadata_json=dict(validation_metadata_json or {}),
        )
        db.add(run)
        db.flush()
        return run

    @staticmethod
    def list_validation_runs_for_task(db: Session, harbor_task_id: str) -> list[ValidationRun]:
        return list(
            db.scalars(
                select(ValidationRun)
                .where(ValidationRun.harbor_task_id == harbor_task_id)
                .order_by(ValidationRun.executed_at.asc(), ValidationRun.attempt_number.asc())
            ).all()
        )

    @staticmethod
    def list_validation_runs_for_job(db: Session, job_id: str) -> list[ValidationRun]:
        return list(
            db.scalars(
                select(ValidationRun)
                .join(HarborTask, ValidationRun.harbor_task_id == HarborTask.id)
                .where(HarborTask.job_id == job_id)
                .order_by(ValidationRun.executed_at.asc(), ValidationRun.attempt_number.asc())
            ).all()
        )

    @staticmethod
    def get_validation_run(db: Session, validation_id: str) -> Optional[ValidationRun]:
        return db.get(ValidationRun, validation_id)

    @staticmethod
    def update_validation_run_cleanup(
        db: Session,
        validation_id: str,
        *,
        cleanup_status: str,
        container_ids_json: Optional[list[str]] = None,
        cleanup_report: Optional[dict[str, Any]] = None,
    ) -> Optional[ValidationRun]:
        run = db.get(ValidationRun, validation_id)
        if run is None:
            return None
        run.cleanup_status = cleanup_status
        if container_ids_json is not None:
            run.container_ids_json = list(container_ids_json)
        if cleanup_report is not None:
            meta = dict(run.validation_metadata_json or {})
            meta["cleanup"] = cleanup_report
            run.validation_metadata_json = meta
        db.flush()
        return run

    @staticmethod
    def record_quality_report(
        db: Session,
        *,
        harbor_task_id: str,
        mutation_total: int,
        mutation_killed: int,
        mutation_kill_rate: Optional[float],
        verdict: str,
        rationale: str = "",
        rubric_scores_json: Optional[dict[str, Any]] = None,
        diversity_cluster_id: Optional[str] = None,
        similarity_max: Optional[float] = None,
        job_id: Optional[str] = None,
        rubric_version: str = "project-rubric-v1",
        mutation_threshold_version: str = "project-calibrated-v1",
        mutation_threshold: float = 0.60,
        mutation_valid: int = 0,
        mutation_survived: int = 0,
        mutation_invalid: int = 0,
        mutation_equivalent: int = 0,
        mutation_timed_out: int = 0,
        mutation_infra_error: int = 0,
        mutation_unresolved: int = 0,
        overall_score: float = 0.0,
        selection_status: str = "pending",
        mutation_report_artifact_id: Optional[str] = None,
        diversity_report_artifact_id: Optional[str] = None,
        evidence_refs_json: Optional[dict[str, Any]] = None,
    ) -> QualityReport:
        if selection_status not in QUALITY_SELECTION_STATUSES:
            raise ValueError(f"Unsupported quality selection_status '{selection_status}'.")
        existing = db.scalar(
            select(QualityReport).where(QualityReport.harbor_task_id == harbor_task_id)
        )
        if existing is not None:
            existing.job_id = job_id or existing.job_id
            existing.rubric_version = rubric_version
            existing.mutation_threshold_version = mutation_threshold_version
            existing.mutation_threshold = mutation_threshold
            existing.mutation_total = mutation_total
            existing.mutation_valid = mutation_valid
            existing.mutation_killed = mutation_killed
            existing.mutation_survived = mutation_survived
            existing.mutation_invalid = mutation_invalid
            existing.mutation_equivalent = mutation_equivalent
            existing.mutation_timed_out = mutation_timed_out
            existing.mutation_infra_error = mutation_infra_error
            existing.mutation_unresolved = mutation_unresolved
            existing.mutation_kill_rate = mutation_kill_rate
            existing.overall_score = overall_score
            existing.rubric_scores_json = rubric_scores_json or {}
            if diversity_cluster_id is not None:
                existing.diversity_cluster_id = diversity_cluster_id
            if similarity_max is not None:
                existing.similarity_max = similarity_max
            existing.selection_status = selection_status
            existing.mutation_report_artifact_id = mutation_report_artifact_id
            if diversity_report_artifact_id is not None:
                existing.diversity_report_artifact_id = diversity_report_artifact_id
            existing.evidence_refs_json = evidence_refs_json or {}
            existing.verdict = verdict
            existing.rationale = rationale
            db.flush()
            return existing

        report = QualityReport(
            harbor_task_id=harbor_task_id,
            job_id=job_id,
            rubric_version=rubric_version,
            mutation_threshold_version=mutation_threshold_version,
            mutation_threshold=mutation_threshold,
            mutation_total=mutation_total,
            mutation_valid=mutation_valid,
            mutation_killed=mutation_killed,
            mutation_survived=mutation_survived,
            mutation_invalid=mutation_invalid,
            mutation_equivalent=mutation_equivalent,
            mutation_timed_out=mutation_timed_out,
            mutation_infra_error=mutation_infra_error,
            mutation_unresolved=mutation_unresolved,
            mutation_kill_rate=mutation_kill_rate,
            overall_score=overall_score,
            rubric_scores_json=rubric_scores_json or {},
            diversity_cluster_id=diversity_cluster_id,
            similarity_max=similarity_max,
            selection_status=selection_status,
            mutation_report_artifact_id=mutation_report_artifact_id,
            diversity_report_artifact_id=diversity_report_artifact_id,
            evidence_refs_json=evidence_refs_json or {},
            verdict=verdict,
            rationale=rationale,
        )
        db.add(report)
        db.flush()
        return report

    @staticmethod
    def list_quality_reports_for_job(db: Session, job_id: str) -> list[QualityReport]:
        return list(
            db.scalars(
                select(QualityReport)
                .join(HarborTask, QualityReport.harbor_task_id == HarborTask.id)
                .where(HarborTask.job_id == job_id)
                .order_by(HarborTask.task_slug.asc(), HarborTask.task_version.desc())
            ).all()
        )

    @staticmethod
    def update_quality_selection(
        db: Session,
        harbor_task_id: str,
        *,
        selection_status: str,
        similarity_max: Optional[float] = None,
        diversity_cluster_id: Optional[str] = None,
        diversity_report_artifact_id: Optional[str] = None,
        is_final_selected: Optional[bool] = None,
    ) -> Optional[QualityReport]:
        if selection_status not in QUALITY_SELECTION_STATUSES:
            raise ValueError(f"Unsupported quality selection_status '{selection_status}'.")
        rep = db.scalar(
            select(QualityReport).where(QualityReport.harbor_task_id == harbor_task_id)
        )
        if rep is None:
            return None
        rep.selection_status = selection_status
        if similarity_max is not None:
            rep.similarity_max = similarity_max
        if diversity_cluster_id is not None:
            rep.diversity_cluster_id = diversity_cluster_id
        if diversity_report_artifact_id is not None:
            rep.diversity_report_artifact_id = diversity_report_artifact_id
        if is_final_selected is not None:
            ht = db.get(HarborTask, harbor_task_id)
            if ht is not None:
                ht.is_final_selected = bool(is_final_selected)
        db.flush()
        return rep


class ArtifactRepository:
    @staticmethod
    def create(
        db: Session,
        *,
        owner_id: str,
        artifact_type: str,
        logical_name: str,
        storage_key: str,
        sha256: str,
        size_bytes: int,
        media_type: str = "application/octet-stream",
        project_id: Optional[str] = None,
        job_id: Optional[str] = None,
        parent_artifact_id: Optional[str] = None,
        retention_policy: str = "retain",
        expires_at: Optional[datetime] = None,
    ) -> Artifact:
        row = Artifact(
            owner_id=owner_id,
            project_id=project_id,
            job_id=job_id,
            parent_artifact_id=parent_artifact_id,
            artifact_type=artifact_type,
            logical_name=logical_name,
            storage_key=storage_key,
            sha256=sha256,
            size_bytes=size_bytes,
            media_type=media_type,
            retention_policy=retention_policy,
            expires_at=expires_at,
        )
        db.add(row)
        db.flush()
        return row

    @staticmethod
    def get(db: Session, artifact_id: str) -> Optional[Artifact]:
        return db.get(Artifact, artifact_id)

    @staticmethod
    def count_by_sha256(db: Session, sha256: str) -> int:
        return len(db.scalars(select(Artifact.id).where(Artifact.sha256 == sha256)).all())

    @staticmethod
    def list_for_owner(db: Session, owner_id: str) -> list[Artifact]:
        return list(
            db.scalars(
                select(Artifact)
                .where(Artifact.owner_id == owner_id)
                .order_by(Artifact.created_at.desc())
            ).all()
        )


class AuditLogRepository:
    @staticmethod
    def append(
        db: Session,
        *,
        action: str,
        resource_type: str,
        resource_id: Optional[str] = None,
        actor_user_id: Optional[str] = None,
        outcome: str = "success",
        request_id: Optional[str] = None,
        ip_address: Optional[str] = None,
        details_json: Optional[dict[str, Any]] = None,
    ) -> AuditLog:
        if outcome not in AUDIT_OUTCOMES:
            raise ValueError(f"Invalid audit outcome '{outcome}'.")
        entry = AuditLog(
            actor_user_id=actor_user_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            outcome=outcome,
            request_id=request_id,
            ip_address=ip_address,
            details_json=details_json or {},
        )
        db.add(entry)
        db.flush()
        return entry

    @staticmethod
    def list_recent(db: Session, limit: int = 100) -> list[AuditLog]:
        return list(
            db.scalars(
                select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
            ).all()
        )


class OutboxRepository:
    @staticmethod
    def enqueue_message(
        db: Session,
        *,
        job_id: str,
        task_name: str,
        queue_name: str,
        idempotency_key: str,
        payload_json: dict[str, Any],
    ) -> JobOutbox:
        existing = db.scalar(
            select(JobOutbox).where(JobOutbox.idempotency_key == idempotency_key)
        )
        if existing is not None:
            return existing
        row = JobOutbox(
            job_id=job_id,
            task_name=task_name,
            queue_name=queue_name,
            idempotency_key=idempotency_key,
            payload_json=payload_json,
            status="pending",
            attempts=0,
            next_attempt_at=utcnow(),
        )
        db.add(row)
        db.flush()
        return row

    @staticmethod
    def list_due_pending(db: Session, *, limit: int = 50) -> list[JobOutbox]:
        now = utcnow()
        return list(
            db.scalars(
                select(JobOutbox)
                .where(
                    JobOutbox.status == "pending",
                    JobOutbox.next_attempt_at <= now,
                )
                .order_by(JobOutbox.created_at.asc())
                .limit(limit)
            ).all()
        )

    @staticmethod
    def claim_due_pending(
        db: Session,
        *,
        limit: int = 50,
        claim_lease_sec: int = 60,
    ) -> list[JobOutbox]:
        """
        Atomically claim due pending outbox entries using `FOR UPDATE SKIP LOCKED`
        and extend `next_attempt_at` as a short claim lease so concurrent dispatchers
        cannot select and double-publish the same rows simultaneously.
        """
        now = utcnow()
        stmt = (
            select(JobOutbox)
            .where(
                JobOutbox.status == "pending",
                JobOutbox.next_attempt_at <= now,
            )
            .order_by(JobOutbox.created_at.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        rows = list(db.scalars(stmt).all())
        claim_until = now + timedelta(seconds=claim_lease_sec)
        for row in rows:
            row.next_attempt_at = claim_until
        db.flush()
        return rows

    @staticmethod
    def mark_published(
        db: Session, outbox_id: str, *, celery_task_id: str
    ) -> Optional[JobOutbox]:
        row = db.scalar(
            select(JobOutbox).where(JobOutbox.id == outbox_id).with_for_update()
        )
        if not row:
            return None
        row.status = "published"
        row.attempts += 1
        row.celery_task_id = celery_task_id
        row.published_at = utcnow()
        row.last_error = None
        db.flush()
        return row

    @staticmethod
    def record_failure(
        db: Session,
        outbox_id: str,
        *,
        error: str,
        max_attempts: int = 5,
        backoff_sec: int = 5,
    ) -> Optional[JobOutbox]:
        row = db.scalar(
            select(JobOutbox).where(JobOutbox.id == outbox_id).with_for_update()
        )
        if not row:
            return None
        row.attempts += 1
        row.last_error = redact_string(error)
        if row.attempts >= max_attempts:
            row.status = "failed"
        else:
            row.next_attempt_at = utcnow() + timedelta(
                seconds=backoff_sec * row.attempts
            )
        db.flush()
        return row


class JobLogRepository:
    @staticmethod
    def append(
        db: Session,
        *,
        job_id: str,
        message: str,
        stage_name: Optional[str] = None,
        level: str = "INFO",
        source: str = "coordinator",
        details_json: Optional[dict[str, Any]] = None,
    ) -> JobLog:
        row = JobLog(
            job_id=job_id,
            stage_name=stage_name,
            level=level.upper(),
            source=source,
            message=redact_string(message),
            details_json=redact_mapping(details_json or {}),
        )
        db.add(row)
        db.flush()
        return row

    @staticmethod
    def list_for_job(
        db: Session, job_id: str, *, since_id: int = 0, limit: int = 200
    ) -> list[JobLog]:
        return list(
            db.scalars(
                select(JobLog)
                .where(JobLog.job_id == job_id, JobLog.id > since_id)
                .order_by(JobLog.id.asc())
                .limit(limit)
            ).all()
        )


class ExecutionRunRepository:
    @staticmethod
    def create(
        db: Session,
        *,
        image_ref: str,
        profile_name: str,
        command_json: list[str],
        job_id: Optional[str] = None,
        snapshot_id: Optional[str] = None,
        owner_id: Optional[str] = None,
        resource_profile_json: Optional[dict[str, Any]] = None,
        environment_metadata_json: Optional[dict[str, Any]] = None,
    ) -> ExecutionRun:
        row = ExecutionRun(
            job_id=job_id,
            snapshot_id=snapshot_id,
            owner_id=owner_id,
            image_ref=image_ref,
            profile_name=profile_name,
            command_json=command_json,
            status="running",
            cleanup_status="pending",
            resource_profile_json=resource_profile_json or {},
            environment_metadata_json=environment_metadata_json or {},
            started_at=utcnow(),
        )
        db.add(row)
        db.flush()
        return row

    @staticmethod
    def update_result(
        db: Session,
        run_id: str,
        *,
        status: str,
        container_id: Optional[str] = None,
        exit_code: Optional[int] = None,
        timed_out: bool = False,
        failure_classification: Optional[str] = None,
        cleanup_status: str = "cleaned",
        resource_profile_json: Optional[dict[str, Any]] = None,
        environment_metadata_json: Optional[dict[str, Any]] = None,
        stdout_artifact_id: Optional[str] = None,
        stderr_artifact_id: Optional[str] = None,
        duration_sec: float = 0.0,
    ) -> Optional[ExecutionRun]:
        if status not in EXECUTION_RUN_STATUSES:
            raise ValueError(f"Invalid ExecutionRun status '{status}'.")
        if cleanup_status not in CLEANUP_STATUSES:
            raise ValueError(f"Invalid cleanup_status '{cleanup_status}'.")
        row = db.get(ExecutionRun, run_id)
        if not row:
            return None
        row.status = status
        row.container_id = container_id
        row.exit_code = exit_code
        row.timed_out = timed_out
        row.failure_classification = failure_classification
        row.cleanup_status = cleanup_status
        if resource_profile_json is not None:
            row.resource_profile_json = resource_profile_json
        if environment_metadata_json is not None:
            row.environment_metadata_json = environment_metadata_json
        row.stdout_artifact_id = stdout_artifact_id
        row.stderr_artifact_id = stderr_artifact_id
        row.finished_at = utcnow()
        row.duration_sec = duration_sec
        db.flush()
        return row

    @staticmethod
    def get(db: Session, run_id: str) -> Optional[ExecutionRun]:
        return db.get(ExecutionRun, run_id)


class RepositoryIndexRepository:
    @staticmethod
    def get_by_snapshot_and_versions(
        db: Session,
        snapshot_id: str,
        *,
        parser_version: str,
        chunking_version: str,
    ) -> Optional[RepositoryIndex]:
        return db.scalar(
            select(RepositoryIndex).where(
                RepositoryIndex.snapshot_id == snapshot_id,
                RepositoryIndex.parser_version == parser_version,
                RepositoryIndex.chunking_version == chunking_version,
            )
        )

    @staticmethod
    def get_latest_for_snapshot(db: Session, snapshot_id: str) -> Optional[RepositoryIndex]:
        return db.scalar(
            select(RepositoryIndex)
            .where(RepositoryIndex.snapshot_id == snapshot_id)
            .order_by(RepositoryIndex.created_at.desc())
        )

    @staticmethod
    def upsert(
        db: Session,
        *,
        snapshot_id: str,
        parser_version: str,
        chunking_version: str,
        status: str,
        embedding_provider: Optional[str] = None,
        embedding_model: Optional[str] = None,
        embedding_dimensions: Optional[int] = None,
        embedding_complete: bool = False,
        file_count: int = 0,
        symbol_count: int = 0,
        doc_count: int = 0,
        chunk_count: int = 0,
        test_mapping_count: int = 0,
        supported_languages_json: Optional[list[str]] = None,
        unsupported_files_json: Optional[list[dict[str, Any]]] = None,
        subsystems_json: Optional[list[dict[str, Any]]] = None,
        index_artifact_id: Optional[str] = None,
        checksum_sha256: Optional[str] = None,
    ) -> RepositoryIndex:
        if status not in REPO_INDEX_STATUSES:
            raise ValueError(f"Invalid RepositoryIndex status '{status}'.")
        row = RepositoryIndexRepository.get_by_snapshot_and_versions(
            db,
            snapshot_id,
            parser_version=parser_version,
            chunking_version=chunking_version,
        )
        if row is None:
            row = RepositoryIndex(
                snapshot_id=snapshot_id,
                parser_version=parser_version,
                chunking_version=chunking_version,
            )
            db.add(row)
        row.status = status
        row.embedding_provider = embedding_provider
        row.embedding_model = embedding_model
        row.embedding_dimensions = embedding_dimensions
        row.embedding_complete = embedding_complete
        row.file_count = file_count
        row.symbol_count = symbol_count
        row.doc_count = doc_count
        row.chunk_count = chunk_count
        row.test_mapping_count = test_mapping_count
        row.supported_languages_json = supported_languages_json or []
        row.unsupported_files_json = unsupported_files_json or []
        row.subsystems_json = subsystems_json or []
        row.index_artifact_id = index_artifact_id
        row.checksum_sha256 = checksum_sha256
        db.flush()
        return row


class LLMCallLogRepository:
    @staticmethod
    def record_call(
        db: Session,
        *,
        provider: str,
        model: str,
        operation: str,
        status: str,
        token_source: str,
        cost_status: str,
        latency_ms: float,
        job_id: Optional[str] = None,
        project_id: Optional[str] = None,
        stage_name: Optional[str] = None,
        prompt_id: Optional[str] = None,
        prompt_version: Optional[str] = None,
        tokens_in: Optional[int] = None,
        tokens_out: Optional[int] = None,
        estimated_cost_usd: Optional[float] = None,
        repair_attempts: int = 0,
        error_classification: Optional[str] = None,
        raw_payload_artifact_id: Optional[str] = None,
    ) -> LLMCallLog:
        if status not in LLM_CALL_STATUSES:
            raise ValueError(f"Invalid LLM call status '{status}'.")
        if token_source not in LLM_TOKEN_SOURCES:
            raise ValueError(f"Invalid LLM token_source '{token_source}'.")
        if cost_status not in LLM_COST_STATUSES:
            raise ValueError(f"Invalid LLM cost_status '{cost_status}'.")
        row = LLMCallLog(
            job_id=job_id,
            project_id=project_id,
            stage_name=stage_name,
            provider=provider,
            model=model,
            operation=operation,
            prompt_id=prompt_id,
            prompt_version=prompt_version,
            status=status,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            token_source=token_source,
            estimated_cost_usd=estimated_cost_usd,
            cost_status=cost_status,
            latency_ms=latency_ms,
            repair_attempts=repair_attempts,
            error_classification=error_classification,
            raw_payload_artifact_id=raw_payload_artifact_id,
        )
        db.add(row)
        if job_id:
            job = db.scalar(
                select(GenerationJob).where(GenerationJob.id == job_id).with_for_update()
            )
            if job is not None:
                if tokens_in:
                    job.llm_tokens_in = int(job.llm_tokens_in or 0) + int(tokens_in)
                if tokens_out:
                    job.llm_tokens_out = int(job.llm_tokens_out or 0) + int(tokens_out)
                if estimated_cost_usd:
                    job.llm_cost_usd = round(float(job.llm_cost_usd or 0.0) + float(estimated_cost_usd), 8)
        db.flush()
        return row

    @staticmethod
    def get_job_usage_summary(db: Session, job_id: str) -> dict[str, Any]:
        rows = list(
            db.scalars(
                select(LLMCallLog)
                .where(LLMCallLog.job_id == job_id)
                .order_by(LLMCallLog.created_at.asc())
            ).all()
        )
        total_in = sum(int(r.tokens_in or 0) for r in rows)
        total_out = sum(int(r.tokens_out or 0) for r in rows)
        total_cost = round(sum(float(r.estimated_cost_usd or 0.0) for r in rows), 8)
        return {
            "job_id": job_id,
            "call_count": len(rows),
            "tokens_in": total_in,
            "tokens_out": total_out,
            "estimated_cost_usd": total_cost,
            "has_unavailable_tokens": any(r.token_source == "unavailable" for r in rows),
            "has_unavailable_costs": any(r.cost_status == "unavailable" for r in rows),
            "calls": [
                {
                    "id": str(r.id),
                    "stage_name": r.stage_name,
                    "provider": r.provider,
                    "model": r.model,
                    "operation": r.operation,
                    "prompt_id": r.prompt_id,
                    "prompt_version": r.prompt_version,
                    "status": r.status,
                    "tokens_in": r.tokens_in,
                    "tokens_out": r.tokens_out,
                    "token_source": r.token_source,
                    "estimated_cost_usd": r.estimated_cost_usd,
                    "cost_status": r.cost_status,
                    "latency_ms": r.latency_ms,
                    "repair_attempts": r.repair_attempts,
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                }
                for r in rows
            ],
        }


class JobEventRepository:
    """Durable, ordered SSE event repository."""

    @staticmethod
    def append(
        db: Session,
        *,
        event_id: str,
        job_id: str,
        event_type: str,
        stage_id: Optional[str] = None,
        payload_json: Optional[dict[str, Any]] = None,
    ) -> JobEvent:
        existing = db.scalar(select(JobEvent).where(JobEvent.event_id == event_id))
        if existing is not None:
            return existing
        ev = JobEvent(
            event_id=event_id,
            job_id=job_id,
            event_type=event_type,
            stage_id=stage_id,
            payload_json=dict(payload_json or {}),
        )
        db.add(ev)
        db.flush()
        return ev

    @staticmethod
    def list_for_job(
        db: Session,
        job_id: str,
        *,
        after_event_id: Optional[str] = None,
        limit: int = 200,
    ) -> list[JobEvent]:
        stmt = select(JobEvent).where(JobEvent.job_id == job_id)
        if after_event_id:
            marker = db.scalar(
                select(JobEvent).where(
                    JobEvent.job_id == job_id, JobEvent.event_id == after_event_id
                )
            )
            if marker is not None:
                stmt = stmt.where(JobEvent.id > marker.id)
        return list(
            db.scalars(stmt.order_by(JobEvent.id.asc()).limit(max(1, limit))).all()
        )


class EvidenceBundleRepository:
    """Immutable versioned evidence export persistence repository."""

    @staticmethod
    def next_version_for_job(db: Session, job_id: str) -> int:
        max_ver = db.scalar(
            select(func.max(EvidenceBundle.version)).where(EvidenceBundle.job_id == job_id)
        )
        return int(max_ver or 0) + 1

    @staticmethod
    def create(
        db: Session,
        *,
        job_id: str,
        export_profile: str,
        status: str,
        schema_version: str,
        exporter_version: str,
        base_commit: str,
        selected_task_ids_json: list[str],
        bundle_artifact_id: Optional[str] = None,
        job_evidence_artifact_id: Optional[str] = None,
        validation_report_artifact_id: Optional[str] = None,
        manifest_artifact_id: Optional[str] = None,
        secret_scan_report_json: Optional[dict[str, Any]] = None,
        archive_sha256: Optional[str] = None,
        archive_size_bytes: int = 0,
        version: Optional[int] = None,
    ) -> EvidenceBundle:
        if status not in EVIDENCE_BUNDLE_STATUSES:
            raise ValueError(f"Unsupported evidence bundle status '{status}'.")
        ver = version or EvidenceBundleRepository.next_version_for_job(db, job_id)
        bundle = EvidenceBundle(
            job_id=job_id,
            version=ver,
            export_profile=export_profile,
            status=status,
            schema_version=schema_version,
            exporter_version=exporter_version,
            base_commit=base_commit,
            selected_task_ids_json=list(selected_task_ids_json),
            bundle_artifact_id=bundle_artifact_id,
            job_evidence_artifact_id=job_evidence_artifact_id,
            validation_report_artifact_id=validation_report_artifact_id,
            manifest_artifact_id=manifest_artifact_id,
            secret_scan_report_json=dict(secret_scan_report_json or {}),
            archive_sha256=archive_sha256,
            archive_size_bytes=archive_size_bytes,
        )
        db.add(bundle)
        db.flush()
        return bundle

    @staticmethod
    def list_for_job(db: Session, job_id: str) -> list[EvidenceBundle]:
        return list(
            db.scalars(
                select(EvidenceBundle)
                .where(EvidenceBundle.job_id == job_id)
                .order_by(EvidenceBundle.version.desc())
            ).all()
        )

    @staticmethod
    def get(db: Session, bundle_id: str) -> Optional[EvidenceBundle]:
        return db.get(EvidenceBundle, bundle_id)

"""
Repository / data-access layer for RepoTask Forge core entities.
Separates ORM queries, state-transition enforcement, and transaction boundaries
from FastAPI endpoint handlers and services.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.models import (
    AUDIT_OUTCOMES,
    BASELINE_STATUSES,
    JOB_STATUSES,
    STAGE_STATUSES,
    USER_ROLES,
    Artifact,
    AuditLog,
    BaselineVerification,
    FeatureCandidate,
    FeatureSpecification,
    GenerationJob,
    HarborTask,
    PipelineStage,
    Project,
    QualityReport,
    ReferencePatch,
    Repository,
    RepositorySnapshot,
    TestSuite,
    User,
    ValidationRun,
    utcnow,
)


class InvalidStateTransitionError(ValueError):
    """Raised when a job or stage attempts an illegal status transition."""


_JOB_TRANSITIONS: dict[str, frozenset[str]] = {
    "queued": frozenset({"running", "cancelled", "failed"}),
    "running": frozenset({"completed", "failed", "cancelled", "interrupted"}),
    "interrupted": frozenset({"running", "cancelled", "failed"}),
    "completed": frozenset(),
    "failed": frozenset(),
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
        )
        db.add(snap)
        db.flush()
        return snap

    @staticmethod
    def get(db: Session, snapshot_id: str) -> Optional[RepositorySnapshot]:
        return db.get(RepositorySnapshot, snapshot_id)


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
        duration_sec: float = 0.0,
        nodeids_artifact_id: Optional[str] = None,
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
            duration_sec=duration_sec,
            nodeids_artifact_id=nodeids_artifact_id,
            environment_json=environment_json or {},
        )
        db.add(row)
        db.flush()
        return row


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

        for order, name in enumerate(stage_names or [], start=1):
            db.add(
                PipelineStage(
                    job_id=job.id,
                    stage_name=name,
                    stage_order=order,
                    status="pending",
                )
            )
        db.flush()
        return job

    @staticmethod
    def get(db: Session, job_id: str) -> Optional[GenerationJob]:
        return db.get(GenerationJob, job_id)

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
        if error_message is not None:
            job.error_message = error_message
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
        if error_message is not None:
            stage.error_message = error_message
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
    ) -> FeatureCandidate:
        candidate = FeatureCandidate(
            job_id=job_id,
            title=title,
            target_subsystem=target_subsystem,
            target_files_json=target_files_json or [],
            proposal_summary=proposal_summary,
            task_type=task_type,
        )
        db.add(candidate)
        db.flush()
        return candidate

    @staticmethod
    def create_specification(
        db: Session,
        *,
        candidate_id: str,
        version: int = 1,
        instruction_md_artifact_id: Optional[str] = None,
        leakage_check_passed: bool = False,
        clarity_score: Optional[float] = None,
    ) -> FeatureSpecification:
        spec = FeatureSpecification(
            candidate_id=candidate_id,
            version=version,
            instruction_md_artifact_id=instruction_md_artifact_id,
            leakage_check_passed=leakage_check_passed,
            clarity_score=clarity_score,
        )
        db.add(spec)
        db.flush()
        return spec

    @staticmethod
    def create_reference_patch(
        db: Session,
        *,
        spec_id: str,
        version: int = 1,
        patch_artifact_id: Optional[str] = None,
        files_changed_json: Optional[list[str]] = None,
        lines_added: int = 0,
        lines_removed: int = 0,
        git_apply_clean: bool = False,
        sast_passed: bool = False,
    ) -> ReferencePatch:
        patch = ReferencePatch(
            spec_id=spec_id,
            version=version,
            patch_artifact_id=patch_artifact_id,
            files_changed_json=files_changed_json or [],
            lines_added=lines_added,
            lines_removed=lines_removed,
            git_apply_clean=git_apply_clean,
            sast_passed=sast_passed,
        )
        db.add(patch)
        db.flush()
        return patch

    @staticmethod
    def create_test_suite(
        db: Session,
        *,
        patch_id: str,
        version: int = 1,
        fail_to_pass_json: Optional[list[str]] = None,
        pass_to_pass_json: Optional[list[str]] = None,
        test_files_artifact_id: Optional[str] = None,
        offline_policy_passed: bool = False,
    ) -> TestSuite:
        suite = TestSuite(
            patch_id=patch_id,
            version=version,
            fail_to_pass_json=fail_to_pass_json or [],
            pass_to_pass_json=pass_to_pass_json or [],
            test_files_artifact_id=test_files_artifact_id,
            offline_policy_passed=offline_policy_passed,
        )
        db.add(suite)
        db.flush()
        return suite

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
        lint_passed: bool = False,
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
            lint_passed=lint_passed,
            package_checksum_sha256=package_checksum_sha256,
            package_artifact_id=package_artifact_id,
        )
        db.add(task)
        db.flush()
        return task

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
    ) -> ValidationRun:
        run = ValidationRun(
            harbor_task_id=harbor_task_id,
            mode=mode,
            harbor_version=harbor_version,
            cli_command=cli_command,
            status=status,
            reward=reward,
            exception_type=exception_type,
            duration_sec=duration_sec,
            result_json_artifact_id=result_json_artifact_id,
            stdout_artifact_id=stdout_artifact_id,
        )
        db.add(run)
        db.flush()
        return run

    @staticmethod
    def record_quality_report(
        db: Session,
        *,
        harbor_task_id: str,
        mutation_total: int,
        mutation_killed: int,
        mutation_kill_rate: float,
        verdict: str,
        rationale: str = "",
        rubric_scores_json: Optional[dict[str, Any]] = None,
        diversity_cluster_id: Optional[str] = None,
        similarity_max: Optional[float] = None,
    ) -> QualityReport:
        report = QualityReport(
            harbor_task_id=harbor_task_id,
            mutation_total=mutation_total,
            mutation_killed=mutation_killed,
            mutation_kill_rate=mutation_kill_rate,
            rubric_scores_json=rubric_scores_json or {},
            diversity_cluster_id=diversity_cluster_id,
            similarity_max=similarity_max,
            verdict=verdict,
            rationale=rationale,
        )
        db.add(report)
        db.flush()
        return report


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

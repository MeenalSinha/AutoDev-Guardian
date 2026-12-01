# Database Architecture — RepoTask Forge

## 1. Overview

RepoTask Forge uses **SQLAlchemy 2.0** (`DeclarativeBase`, typed `Mapped` columns) with **PostgreSQL** as the production database and **Alembic** for schema lifecycle management. Automatic `Base.metadata.create_all()` (`create_tables()`) is strictly disabled in `production`.

---

## 2. Engine, Pool, and Transaction Lifecycle

Implemented in [database.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/core/database.py):

- **Engine Configuration (`build_engine`):**
  - PostgreSQL: `pool_size`, `max_overflow`, `pool_timeout`, `pool_recycle`, `pool_pre_ping=True`, `echo` sourced from `Settings`.
  - SQLite (dev/test only): `check_same_thread=False`, `PRAGMA journal_mode=WAL`, `PRAGMA foreign_keys=ON`, `PRAGMA busy_timeout=5000`.
- **Session & Transaction Boundaries:**
  - `get_db()` context manager and `get_db_session()` FastAPI dependency open a `SessionLocal` session (`expire_on_commit=False`), commit on clean exit, roll back on any exception, and always close the session.
  - Concurrency-sensitive updates (`JobRepository.transition_status`, `JobRepository.transition_stage`, `PipelineRepository.update_stage`, `ResearchRepository.add_iteration`) use `SELECT ... FOR UPDATE` (`with_for_update()`) row locking on PostgreSQL.
- **Health & Shutdown:**
  - `check_database_health()` executes `SELECT 1` without exposing DSN credentials.
  - `dispose_database()` runs during FastAPI lifespan shutdown to close pool connections cleanly.

---

## 3. Data Model (16 Core Entities + Legacy Compatibility)

Defined in [entities.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/core/models/entities.py) and [legacy.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/core/models/legacy.py):

| Entity | Table | Primary Key | Key Constraints & Relationships |
|---|---|---|---|
| `User` | `users` | UUID | Unique `username`, `email`; `role IN ('admin','operator','viewer')` |
| `Repository` | `repositories` | UUID | Unique `slug`, `remote_url`; allowlist metadata |
| `Project` | `projects` | UUID | FK `owner_id -> users.id`, `repository_id -> repositories.id`; unique `(owner_id, name)` |
| `RepositorySnapshot` | `repository_snapshots` | UUID | FK `repository_id`, `mirror_artifact_id`; unique `(repository_id, commit_sha)` (`String(40)`) |
| `BaselineVerification` | `baseline_verifications` | UUID | FK `snapshot_id`, `nodeids_artifact_id`; `status IN ('passed','failed','errored')` |
| `GenerationJob` | `generation_jobs` | UUID | FK `project_id`, `snapshot_id`, `owner_id`; validated status state machine |
| `PipelineStage` | `pipeline_stages` | UUID | FK `job_id`, `output_artifact_id`; unique `(job_id, stage_name)` |
| `FeatureCandidate` | `feature_candidates` | UUID | FK `job_id`; `task_type` and `novelty_status` check constraints |
| `FeatureSpecification` | `feature_specifications` | UUID | FK `candidate_id`, `instruction_md_artifact_id`; unique `(candidate_id, version)` |
| `ReferencePatch` | `reference_patches` | UUID | FK `spec_id`, `patch_artifact_id`; unique `(spec_id, version)` |
| `TestSuite` | `test_suites` | UUID | FK `patch_id`, `test_files_artifact_id`; unique `(patch_id, version)` |
| `HarborTask` | `harbor_tasks` | UUID | FK `job_id`, `candidate_id`, `test_suite_id`, `package_artifact_id`; `base_commit` `String(40)` |
| `ValidationRun` | `validation_runs` | UUID | FK `harbor_task_id`, `result_json_artifact_id`, `stdout_artifact_id`; `mode IN ('nop','oracle','mutation')` |
| `QualityReport` | `quality_reports` | UUID | Unique FK `harbor_task_id`; `verdict IN ('accepted','rejected')` |
| `Artifact` | `artifacts` | UUID | FK `owner_id`, `project_id`, `job_id` (`use_alter=True`), `parent_artifact_id`; indexed `sha256` |
| `AuditLog` | `audit_logs` | BigInt (auto) | FK `actor_user_id (ON DELETE SET NULL)`; append-only outcome/action/request_id |

Legacy compatibility tables (`pipelines`, `pipeline_logs`, `research_sessions`) remain migration-managed with `String(36)` UUID-compatible primary keys, `cancel_requested`, `running_agent`, and `owner_id` FK -> `users.id`.

---

## 4. Separation of Responsibilities

- **ORM Models:** `backend/core/models/`
- **Data Access Repositories:** `backend/core/repositories/` (`UserRepository`, `ProjectRepository`, `JobRepository`, `TaskRepository`, `ArtifactRepository`, `AuditLogRepository`, `PipelineRepository`, `ResearchRepository`)
- **Database-Backed Pipeline State:** `backend/core/state.py` (no in-memory cache)
- **Content-Addressed Binary/Text Storage:** `backend/core/artifacts.py`

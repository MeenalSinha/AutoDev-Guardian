# Data Model & Artifact Lifecycle Design

## 1. Entity-Relationship Overview

```mermaid
erDiagram
    User ||--o{ Project : owns
    User ||--o{ GenerationJob : triggers
    User ||--o{ AuditLog : actor
    Project ||--|| Repository : targets
    Repository ||--o{ RepositorySnapshot : captures
    RepositorySnapshot ||--o{ BaselineVerification : verifies
    RepositorySnapshot ||--o{ GenerationJob : inputs
    GenerationJob ||--o{ PipelineStage : tracks
    GenerationJob ||--o{ FeatureCandidate : discovers
    FeatureCandidate ||--o| FeatureSpecification : specifies
    FeatureSpecification ||--o{ ReferencePatch : implements
    ReferencePatch ||--o{ TestSuite : tests
    TestSuite ||--o{ HarborTask : packages
    HarborTask ||--o{ ValidationRun : validates
    HarborTask ||--o| QualityReport : scores
    GenerationJob ||--o{ Artifact : produces
    HarborTask ||--o{ Artifact : stores
```

---

## 2. Core Entities

| Entity | Purpose | Key Attributes | Relationships | Ownership & Retention |
|---|---|---|---|---|
| **User** | Authenticated operator or admin | `id (UUID)`, `username`, `email`, `hashed_password`, `role (admin\|operator\|viewer)`, `is_active`, `created_at`, `last_login` | Owns Projects, Jobs, AuditLogs | System-managed; retain indefinitely (soft-disable via `is_active`). |
| **Project** | Logical benchmark workspace | `id (UUID)`, `owner_id (FK User)`, `name`, `description`, `target_task_count (default 5)`, `config_overrides_json`, `created_at` | Belongs to User; links Repository & GenerationJobs | User-owned; cascade-archives Jobs/Artifacts on project deletion. |
| **Repository** | Allowlisted upstream Git target | `id (UUID)`, `slug (e.g. pallets/click)`, `remote_url`, `language`, `package_manager`, `test_runner`, `license_spdx`, `is_allowlisted` | Linked by Projects; has RepositorySnapshots | Global/admin-managed registry (validated against competition allowlist). |
| **RepositorySnapshot** | Verified checkout at an immutable commit | `id (UUID)`, `repository_id (FK)`, `git_ref (e.g. 8.5.1)`, `commit_sha (CHAR 40)`, `is_clean (bool)`, `repo_size_bytes`, `mirror_artifact_id`, `verified_at` | Belongs to Repository; has BaselineVerifications & Jobs | Immutable once `commit_sha` verified; cached mirror retained with LRU GC. |
| **BaselineVerification** | Proof that unmodified commit builds & passes tests | `id (UUID)`, `snapshot_id (FK)`, `status (passed\|failed\|errored)`, `install_cmd`, `test_cmd`, `total_collected`, `passed`, `failed`, `skipped`, `xfailed`, `duration_sec`, `nodeids_artifact_id`, `environment_json`, `verified_at` | Belongs to RepositorySnapshot | Immutable evidence record; never overwritten (new run creates new record). |
| **GenerationJob** | Single end-to-end execution of the 18-stage factory | `id (UUID)`, `project_id (FK)`, `snapshot_id (FK)`, `owner_id (FK)`, `status (queued\|running\|completed\|failed\|cancelled\|interrupted)`, `celery_task_id`, `config_snapshot_json`, `llm_tokens_in`, `llm_tokens_out`, `llm_cost_usd`, `started_at`, `finished_at` | Belongs to Project/Snapshot/User; owns PipelineStages, FeatureCandidates, HarborTasks | User-owned; retained for auditability & reproducibility. |
| **PipelineStage** | Durable checkpoint for each DAG stage | `id (UUID)`, `job_id (FK)`, `stage_name`, `stage_order`, `status (pending\|running\|completed\|failed\|skipped\|cancelled)`, `attempt_count`, `error_message`, `metrics_json`, `started_at`, `finished_at` | Belongs to GenerationJob | Retained with Job; enables resume/retry visibility. |
| **FeatureCandidate** | Proposed new feature + novelty verdict | `id (UUID)`, `job_id (FK)`, `title`, `target_subsystem`, `target_files_json`, `proposal_summary`, `task_type (feature\|behavior_change)`, `novelty_status (pending\|novel\|duplicate\|rejected_bugfix)`, `novelty_evidence_json`, `rank_score`, `selected_for_generation` | Belongs to GenerationJob; 0..1 FeatureSpecification | Retained even if rejected (evidence of filtering). |
| **FeatureSpecification** | Agent-facing `instruction.md` spec + lint status | `id (UUID)`, `candidate_id (FK)`, `version`, `instruction_md_artifact_id`, `leakage_check_passed`, `clarity_score`, `created_at` | Belongs to FeatureCandidate; 1..N ReferencePatches | Versioned on repair retries. |
| **ReferencePatch** | Unified diff patch (`solution/`) + apply/SAST checks | `id (UUID)`, `spec_id (FK)`, `version`, `patch_artifact_id`, `files_changed_json`, `lines_added`, `lines_removed`, `git_apply_clean`, `sast_passed`, `created_at` | Belongs to FeatureSpecification; 1..N TestSuites | Versioned across repair iterations. |
| **TestSuite** | Generated feature tests + selected regression tests | `id (UUID)`, `patch_id (FK)`, `version`, `fail_to_pass_json`, `pass_to_pass_json`, `test_files_artifact_id`, `offline_policy_passed`, `created_at` | Belongs to ReferencePatch; 1..N HarborTasks | Versioned across test-repair iterations. |
| **HarborTask** | Versioned Harbor `0.25.x` task package | `id (UUID)`, `job_id (FK)`, `candidate_id (FK)`, `test_suite_id (FK)`, `task_slug`, `task_version`, `base_commit (CHAR 40)`, `harbor_schema_version`, `lint_passed`, `package_checksum_sha256`, `package_artifact_id`, `is_final_selected`, `created_at` | Belongs to Job/Candidate/TestSuite; has ValidationRuns & QualityReport | Immutable per `(task_slug, task_version)` once packaged. |
| **ValidationRun** | Actual `harbor run` execution (`nop` or `oracle` or `mutation`) | `id (UUID)`, `harbor_task_id (FK)`, `mode (nop\|oracle\|mutation)`, `harbor_version`, `cli_command`, `status (passed\|failed\|crashed)`, `reward (Float nullable)`, `exception_type`, `duration_sec`, `result_json_artifact_id`, `stdout_artifact_id`, `executed_at` | Belongs to HarborTask | Append-only empirical record; `reward` never manually edited. |
| **QualityReport** | Task quality, mutation kill rate, & diversity linkage | `id (UUID)`, `harbor_task_id (FK)`, `mutation_total`, `mutation_killed`, `mutation_kill_rate`, `rubric_scores_json`, `diversity_cluster_id`, `similarity_max`, `verdict (accepted\|rejected)`, `rationale`, `created_at` | Belongs to HarborTask | Immutable per task evaluation. |
| **Artifact** | Content-addressed file/bundle metadata | `id (UUID)`, `job_id (FK nullable)`, `owner_id (FK)`, `artifact_type (patch\|instruction\|test_file\|harbor_dir\|trial_log\|report\|bundle_zip)`, `storage_rel_path`, `sha256`, `size_bytes`, `mime_type`, `created_at` | Referenced by Snapshots, Specs, Patches, Tasks, Runs | Files stored on artifact volume keyed by `<job_id>/<type>/<sha256_prefix>_<name>`; verified by SHA-256 on read. |
| **AuditLog** | Security & operational audit trail | `id (BigInt)`, `actor_user_id (FK nullable)`, `action`, `resource_type`, `resource_id`, `ip_address`, `details_json`, `created_at` | Linked to User | Append-only; secret-redacted; retained for compliance. |

---

## 3. Artifact Lifecycle

1. **Creation & Content Addressing:** Workers write raw files into a staging dir, compute `sha256` and `size_bytes`, move atomically into `ARTIFACT_STORAGE_DIR/<job_id>/<artifact_type>/`, and commit the `Artifact` row in PostgreSQL.
2. **Integrity Verification:** Downstream stages (Packager, HarborValidator, Exporter) verify `sha256` against the DB record before reading or bundling.
3. **Immutability:** Failed validation runs, old patch versions, and mutation test logs are **never deleted or overwritten**—they remain linked to the job as negative/diagnostic evidence (satisfying competition deliverable "failure cases and validation evidence").
4. **Retention & Cleanup:** Temporary Docker build contexts and working clones outside `ARTIFACT_STORAGE_DIR` are cleaned up immediately in `finally` blocks; validated Harbor packages and evidence bundles persist until explicit project deletion or configured archival TTL.

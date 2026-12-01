# Ownership Enforcement & Anti-IDOR Policy — RepoTask Forge

Implemented in [dependencies.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/api/dependencies.py).

---

## 1. Service/Query-Layer Enforcement

Ownership is enforced at the database query/authorization layer before returning or mutating any resource—never solely via frontend visibility.

### Direct and Inherited Ownership Chains
- **Projects (`Project.owner_id`):** Checked via `authorize_project()`.
- **Generation Jobs (`GenerationJob.owner_id` / `project.owner_id`):** Checked via `authorize_job()`.
- **Harbor Tasks (`HarborTask -> GenerationJob -> owner_id`):** Checked via `authorize_harbor_task()` verifying both job ownership and `task.job_id == job.id`.
- **Artifacts (`Artifact.owner_id` / `project.owner_id`):** Checked in both `authorize_artifact()` and `ArtifactStore.retrieve_bytes()` / `delete_artifact()`.
- **Legacy Pipelines (`PipelineModel.owner_id`) & Research Sessions (`ResearchSessionModel -> PipelineModel.owner_id`):** Checked via `authorize_pipeline()` and `authorize_research_session()`. List/stats/metrics queries filter by `owner_id` for non-admin callers.

---

## 2. Consistent Cross-User Response Policy

- **Missing OR Cross-User Private Resource (`operator`/`viewer`):** Returns **HTTP `404 Not Found`** with a generic message (`"Project not found"`, `"Artifact not found"`, etc.) to prevent IDOR existence probing, while persisting an `access.denied` record in `audit_logs`.
- **Insufficient Role (`viewer` calling mutation endpoint, non-admin calling `/api/admin/*`):** Returns **HTTP `403 Forbidden`** (`"Insufficient permissions"`) and records `rbac.denied` in `audit_logs`.
- **Admin Override:** Admins may inspect/manage cross-user resources through `_check_ownership`, which records `admin.override_access` with `target_owner_id` in `audit_logs`.

# Harbor Container Cleanup & Ownership Verification

Implemented in [harbor_container_cleanup.py](../../backend/services/harbor_container_cleanup.py).

## Ownership Verification Rules

- Harbor `0.25.0` names Docker Compose projects after sanitized session IDs:
  - `sanitize_compose_project_name(f"{trial_name}__env")`
  - `sanitize_compose_project_name(f"{trial_name}__verifier__")`
- `HarborContainerCleanup.container_belongs_to_trial()` only matches containers whose `com.docker.compose.project` label or container name carries an expected trial-specific prefix.
- Unrelated containers are skipped (`CLEANUP_OWNERSHIP_UNVERIFIED` when explicit IDs fail verification). Global commands such as `docker system prune` are strictly prohibited.

## Cleanup Lifecycle & Statuses

- Runs **after** `cli_stdout`, `cli_stderr`, `result.json`, and `test-stdout.txt` are durably persisted to `ArtifactStore` and `ValidationRun`.
- Initial status: `CLEANUP_PENDING` -> post-cleanup statuses:
  - `CLEANED` — identified owned containers stopped, removed with volumes (`remove(force=True, v=True)`), and verified absent.
  - `ALREADY_REMOVED` — zero owned containers remained.
  - `STOP_FAILED` / `REMOVE_FAILED` — partial or failed Docker stop/remove, surfaced in metrics and API summary.
  - `OWNERSHIP_UNVERIFIED` — explicit container IDs did not match trial ownership.
- `reconcile_orphaned_containers()` recovers any `CLEANUP_PENDING`, `STOP_FAILED`, or `REMOVE_FAILED` validation runs at worker stage boot and via Celery Beat (`worker.reconcile_harbor_orphan_containers`).

# Harbor Validation Operations Guide

## Queue & Worker Isolation

- `docker-compose.yml` provisions:
  - `harbor-docker-proxy` on the internal `harbor_control` network (`ports` never published to host).
  - `harbor-worker` consuming `--queues=${CELERY_VALIDATION_QUEUE:-repotask.validation}` with `RTF_DOCKER_ENDPOINT=tcp://harbor-docker-proxy:2375`.
  - Periodic Beat task `worker.reconcile_harbor_orphan_containers` routed to `repotask.validation` in [celery_app.py](../../backend/worker/celery_app.py) and implemented in [pipeline_tasks.py](../../backend/worker/pipeline_tasks.py).

## CLI Execution Contract

Every Harbor execution invokes real Harbor `0.25.x` with `shell=False`:

```text
harbor run -p <task_dir> -a <nop|oracle> -k 1 -o <out_base_dir> --job-name <run_name> --no-delete -y
```

- `--no-delete` preserves trial containers until `ArtifactStore` persists `cli_stdout.log`, `cli_stderr.log`, `result.json`, and `verifier/test-stdout.txt`, after which `HarborContainerCleanup` removes strictly trial-owned containers.
- Unique per-attempt output directories (`<harbor_validation_output_root>/<job_id>/<slug>_v<ver>/<mode>_attempt_<n>_<uuid8>`) guarantee stale run outputs can never leak across attempts.

## Database Persistence & Migrations

- Alembic revision `0005_phase14_validation_runs` ([0005_phase14_validation_runs.py](../../backend/alembic/versions/0005_phase14_validation_runs.py)) extends `validation_runs` with `job_id`, `harbor_run_id`, `harbor_trial_id`, `attempt_number`, `exit_code`, `cleanup_status`, `container_ids_json`, `output_dir`, `stderr_artifact_id`, `test_stdout_artifact_id`, and `validation_metadata_json`.
- API endpoints under `/api/jobs/{job_id}/...` require active JWT authentication plus strict owner/admin checks via `authorize_job` and `authorize_harbor_task`.

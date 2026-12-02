# Phase 14 Architecture — Automated Harbor NOP & ORACLE Validation Engine

## Overview

Phase 14 connects packaged Harbor `0.25.0` benchmark tasks (Stage 12 `harbor_task_packaging`) to real containerized Harbor validation across DAG Stages 13 (`nop_validation`) and 14 (`oracle_validation`), leaving Stage 15 (`task_quality_assessment`) cleanly `BLOCKED` until Phase 15.

## Components

1. **Stage Handlers ([stage_handlers_phase14.py](../../backend/worker/stage_handlers_phase14.py))**
   - `handle_nop_validation` (Stage 13): Verifies upstream repository identity, baseline commit SHA, and >= `target_task_count` lint-passed packaged `HarborTask`s; reconciles any orphaned containers; checks Harbor CLI/SDK `0.25.x` + Docker daemon compatibility; runs `harbor run -a nop -k 1 --no-delete -y` on every task.
   - `handle_oracle_validation` (Stage 14): Depends strictly on `("harbor_task_packaging", "nop_validation")` in [dag.py](../../backend/worker/dag.py) and confirms each task holds a persisted passing NOP `ValidationRun` (`reward == 0.0`, `exception_type is None`) before running `harbor run -a oracle -k 1 --no-delete -y`. Invokes `HarborValidationRepairService` strictly for eligible non-crash feature failures.

2. **Harbor Validation Service ([harbor_validator.py](../../backend/services/harbor_validator.py))**
   - `HarborVersionChecker`: Validates installed `harbor` dist/SDK/CLI matches `harbor_expected_cli_version_prefix` (`0.25`) and Docker daemon reachability.
   - `HarborCommandBuilder`: Builds argv arrays with `shell=False`, allowlisted environment variables (excluding `JWT_SECRET_KEY`, `AI_API_KEY`, `DATABASE_URL`, `REDIS_URL`), and strict path/run-name checks.
   - `HarborTrialExecutor`: Spawns process-group isolated Harbor subprocesses with bounded file logging, cooperative cancellation polling, heartbeat callbacks, and configurable timeouts.
   - `HarborResultParser` & `HarborRewardValidator`: Parses `<out_base>/<run_name>/<trial_dir>/result.json` + `verifier/test-stdout.txt` + `verifier/verifier_details.json`.

3. **Ownership-Verified Cleanup ([harbor_container_cleanup.py](../../backend/services/harbor_container_cleanup.py))**
   - Discovers containers matching Harbor's compose project naming (`<trial_name>__env` / `<trial_name>__verifier__`) AFTER trial evidence artifacts are stored in PostgreSQL and ArtifactStore.
   - Never removes unverified containers (`CLEANUP_OWNERSHIP_UNVERIFIED`) and never uses `docker system prune`.

4. **Bounded Reference-Patch Repair ([harbor_repair.py](../../backend/services/harbor_repair.py))**
   - Regenerates only the reference patch + immutable `HarborTask` `v2+` on eligible ORACLE feature failures, re-running Differential Validation, Harbor NOP (`0.0`), and Harbor ORACLE (`1.0`).

5. **Deployment & API Isolation**
   - [docker-compose.yml](../../docker-compose.yml) adds internal `harbor-docker-proxy` (`tecnativa/docker-socket-proxy` with `SWARM/AUTH/SECRETS/NODES/SERVICES/TASKS=0`) and dedicated `harbor-worker` (`--queues=repotask.validation`), leaving `backend` without Docker socket access.
   - [forge_routes.py](../../backend/api/forge_routes.py) exposes ownership-enforced `/api/jobs/{job_id}/harbor-tasks/{task_id}/validations`, `/validations/{validation_id}`, and `/validation-summary`.

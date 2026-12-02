# Hardcoding & Static Safety Audit — Phase 14

## Audit Scope

Inspected all newly created and modified Phase 14 modules:
- [backend/services/harbor_validator.py](../../backend/services/harbor_validator.py)
- [backend/services/harbor_container_cleanup.py](../../backend/services/harbor_container_cleanup.py)
- [backend/services/harbor_repair.py](../../backend/services/harbor_repair.py)
- [backend/worker/stage_handlers_phase14.py](../../backend/worker/stage_handlers_phase14.py)
- [backend/worker/coordinator.py](../../backend/worker/coordinator.py)
- [backend/worker/celery_app.py](../../backend/worker/celery_app.py)
- [backend/worker/pipeline_tasks.py](../../backend/worker/pipeline_tasks.py)
- [backend/alembic/versions/0005_phase14_validation_runs.py](../../backend/alembic/versions/0005_phase14_validation_runs.py)
- [backend/api/forge_routes.py](../../backend/api/forge_routes.py)
- [backend/core/config.py](../../backend/core/config.py)
- [docker-compose.yml](../../docker-compose.yml)

## Findings

1. **No hardcoded secrets, API keys, JWT secrets, or DB credentials:** Confirmed `0` matches on secret/placeholder scan (`TODO|FIXME|NotImplementedError|placeholder|sk-|ghp_|AIza`).
2. **Externalized configuration:** All 14 Phase 14 operational parameters (`harbor_validation_enabled`, `harbor_validation_output_root`, `harbor_nop_timeout_sec`, `harbor_oracle_timeout_sec`, `harbor_validation_max_concurrency`, `harbor_validation_retry_limit`, `harbor_oracle_max_repair_attempts`, `harbor_cleanup_enabled`, `harbor_cleanup_graceful_timeout_sec`, `harbor_cleanup_force_timeout_sec`, `harbor_cleanup_retry_limit`, `harbor_max_log_bytes`, `harbor_max_result_json_bytes`, `celery_validation_queue`) resolve from centralized Pydantic `Settings` in [config.py](../../backend/core/config.py).
3. **Subprocess & Container Environment Hygiene:** `HarborCommandBuilder.build_allowlisted_env()` explicitly copies only allowlisted OS/Docker variables (`_SAFE_ENV_KEYS` + `DOCKER_HOST` from `Settings.docker_endpoint`) with `shell=False`.
4. **No simulated/mocked production shortcuts:** Stage 13 (`nop_validation`) and Stage 14 (`oracle_validation`) fail fast if `harbor_validation_enabled=false` or if Harbor CLI/Docker daemon is unavailable. `null` rewards and Harbor exceptions remain `status="crashed", reward=None`.

**Audit Verdict:** **PASS** (0 Critical / 0 High / 0 Medium).

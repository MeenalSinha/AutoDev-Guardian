# Hardcoding Audit Report — Phases 4, 5 & 6

**Date:** 2026-12-01  
**Scope:** `backend/api/`, `backend/core/`, `backend/worker/`, `backend/services/`, `runner/`, `.github/workflows/ci.yml`, `docker-compose.yml`

## 1. Automated Scan Summary

Scanned all Python source files across `api`, `core`, `worker`, and `services` for:
- Hardcoded benchmark baseline commit SHA (`cf19179e...`) or tag object SHA (`57292a9...`)
- Hardcoded credentials or test DB/Redis passwords
- Unsafe `shell=True` subprocess invocations
- Hardcoded repository URLs bypassing `config/repositories.yaml`
- Hardcoded container runtime images, limits, or UID overrides

**Result:** **0 hardcoding violations** in `backend/api/`, `backend/core/`, `backend/worker/`, `backend/services/`.

## 2. Verification by Component

| Concern | Verification Result | Source of Truth |
| :--- | :--- | :--- |
| Benchmark repository URL & commands | Dynamically loaded & schema-validated | [config/repositories.yaml](../../config/repositories.yaml), [repo_allowlist.py](../../backend/core/repo_allowlist.py) |
| Click `8.5.1` commit SHA & tag SHA | Dynamically resolved via `git rev-parse refs/tags/<tag>^{commit}` at Stage 3; never stored as operational default | [repo_service.py](../../backend/services/repo_service.py) |
| Baseline pass/fail/skip/deselect counts | Parsed deterministically from isolated container `pytest --collect-only` and `defusedxml` JUnit XML outputs | [baseline_service.py](../../backend/services/baseline_service.py) |
| Redis / Celery broker / lease / retry tuning | Centralized in Pydantic v2 `Settings`; `require_redis_url()` fails closed if unavailable | [config.py](../../backend/core/config.py), [celery_app.py](../../backend/worker/celery_app.py) |
| Git executable, paths, timeouts & size quotas | Controlled via `GIT_EXECUTABLE`, `REPO_STORAGE_ROOT`, `GIT_COMMAND_TIMEOUT_SEC`, `MAX_REPO_SIZE_MB` | [config.py](../../backend/core/config.py), [path_manager.py](../../backend/core/path_manager.py) |
| Runner image ref, UID/GID, CPU, memory, PID, timeout | Configured in `Settings` (`RUNNER_*`); validated before container creation | [config.py](../../backend/core/config.py), [execution_runner.py](../../backend/services/execution_runner.py) |
| Docker Compose & CI credentials | Isolated strictly to ephemeral test/Compose env templates, never inside Python modules | [docker-compose.yml](../../docker-compose.yml), [backend/.env.example](../../backend/.env.example) |

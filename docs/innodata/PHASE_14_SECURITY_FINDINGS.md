# Phase 14 Security Findings & Hardening Controls

## Controls Verified

1. **Docker Socket Isolation (`docker-compose.yml`)**
   - `backend` service has **no** Docker socket mount.
   - `harbor-docker-proxy` (`tecnativa/docker-socket-proxy`) runs exclusively on an internal `harbor_control` Docker network (no host ports published) with `SWARM=0`, `AUTH=0`, `SECRETS=0`, `NODES=0`, `SERVICES=0`, `TASKS=0`.
   - Dedicated `harbor-worker` (`--queues=repotask.validation`) communicates with `harbor-docker-proxy` via `RTF_DOCKER_ENDPOINT=tcp://harbor-docker-proxy:2375`.

2. **Secret Scrubbing & Allowlisted Subprocess Env**
   - `HarborCommandBuilder` invokes `harbor run` via `subprocess.Popen(..., shell=False)` with `_SAFE_ENV_KEYS` allowlist, stripping `JWT_SECRET_KEY`, `AI_API_KEY`, `DATABASE_URL`, and `REDIS_URL` (verified by `test_phase14_harbor_commands.py`).
   - API log previews pass through `redact_string()` and enforce an 8 KiB bounded preview (`_read_bounded_artifact_preview`) while hiding `host_env`.

3. **Ownership-Verified Container Cleanup & Anti-IDOR API**
   - `HarborContainerCleanup` refuses to delete containers lacking verified Harbor trial compose prefixes (`CLEANUP_OWNERSHIP_UNVERIFIED`) and never invokes `docker system prune`.
   - `/api/jobs/{job_id}/harbor-tasks/{task_id}/validations*` and `/api/jobs/{job_id}/validation-summary` enforce `require_active_user`, `authorize_job`, and `authorize_harbor_task`, returning `404` on cross-user access.

4. **Static Analysis (Bandit SAST)**
   - `python -m bandit -r backend/api backend/core backend/worker backend/services -ll` reported `0` Medium/High issues across `24,700` scanned lines of code.

**Security Gate Status:** **PASS**.

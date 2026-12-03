# Phase 14–17 Security Audit Findings

**Audit Branch:** `repotask-forge-phases-14-17-audit`

## 1. Static Application Security Testing (SAST)
- Command: `python -m bandit -q -r backend/api backend/core backend/worker backend/services -ll`
- Result: **Exited 0 — Zero Medium or High severity findings.**

## 2. Security Controls Verified
1. **Docker Socket Isolation (`docker-compose.yml`, `health_routes.py`):**
   - `backend` has zero Docker socket mount and never imports Docker SDK.
   - `harbor-worker` uses `harbor_control` internal network and `harbor-docker-proxy` (`tecnativa/docker-socket-proxy:0.3.0`) with `SWARM=0`, `AUTH=0`, `SECRETS=0`, `NODES=0`, `SERVICES=0`, `TASKS=0`.
2. **Subprocess & Container Safety (`harbor_validator.py`, `harbor_container_cleanup.py`):**
   - `HarborTrialExecutor.execute` runs `subprocess.run(..., shell=False)` with `_SAFE_ENV_KEYS` allowlist.
   - `HarborContainerCleanup.container_belongs_to_trial` verifies trial ownership before container removal.
3. **Copy-Only Secret Scanning & Path Traversal Defense (`secret_scanner.py`, `bundle_exporter.py`):**
   - `SecretScanner.scan_and_redact_directory` operates strictly on staged export copies; internal DB/artifact records remain untouched.
   - `BundleExporter._validate_arcname` rejects `\x00`, `\`, `/`-prefixed, drive-prefixed, `..` traversal, path length > `evidence_max_path_length`, and nesting depth > `evidence_max_nesting_depth`.
   - Symlinks/special tar entries (`issym`, `islnk`, `isdev`) and ZIP symlinks (`0o120000`) are rejected.
4. **API RBAC, IDOR, SSE & Rate Limiting (`api/*_routes.py`, `event_routes.py`, `core/rate_limit.py`):**
   - Query-string auth tokens rejected with `401`.
   - `Last-Event-ID` scoped strictly to `(JobEvent.job_id == job_id, JobEvent.event_id == after_event_id)`.
   - `test_phase17_security.py` passed (`RBAC`, `IDOR`, `X-Request-ID`, `rate_limit`).

## 3. Open Security Findings
- **Zero Critical or High open security findings.**

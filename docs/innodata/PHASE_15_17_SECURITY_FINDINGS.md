# Phases 15–17 Security Findings & Controls Verification

## Threat Controls Verified

| Control ID | Surface | Verification Method & Outcome |
| --- | --- | --- |
| **THR-02 / SEC-02** | Per-mutant Docker execution (`mutation_runner.py`) | `--network=none`, `--cap-drop=ALL`, `no-new-privileges`, read-only rootfs, non-root `USER 10001`. Live Docker test passed (`task-4081`). |
| **THR-03** | Export archive & extraction paths (`bundle_exporter.py`) | Strict `_validate_arcname` rejecting `..`, `\`, drive prefixes, absolute paths, Zip-Slip symlinks & excessive depth/length (`test_phase16_bundle_exporter.py`). |
| **THR-06** | Pre-export secret scan & redaction (`secret_scanner.py`) | Copy-only redaction preserves original internal artifacts while scrubbing credentials/keys from bundles and blocking `.pem`/`.env`/private keys (`test_phase16_secret_scanner.py`). |
| **SEC-01 / SEC-06** | Phase 17 REST & SSE APIs | Mandatory JWT auth, role checks (`403` viewer on mutations/infra), owner isolation (`404` IDOR), query-string JWT rejection (`401`), SlowAPI rate caps (`429`), concurrent SSE client caps (`429`). |
| **Docker Isolation** | FastAPI API surface | AST import inspection in `test_phase17_health.py` verifies `backend/api/` never imports `docker` SDK directly. |
| **SAST** | Python codebase (`30,534` LOC) | `python -m bandit -r backend/api backend/core backend/worker backend/services -ll`: **0 Medium, 0 High** issues. |

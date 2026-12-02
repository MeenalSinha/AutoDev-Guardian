# Hardcoding & Static Configuration Audit (Phases 15–17)

Verified across all Phase 15–17 modules (`backend/services/quality/*.py`, `secret_scanner.py`, `evidence_reporter.py`, `bundle_exporter.py`, `event_bus.py`, `metrics.py`, `api/repo_routes.py`, `job_routes.py`, `task_routes.py`, `event_routes.py`, `health_routes.py`, `metrics_routes.py`, `worker/stage_handlers_phase15.py`, `stage_handlers_phase16.py`):

- **Threshold & Rubric Externalization:** Mutation (`mutation_*`), quality (`quality_*`), diversity (`diversity_*`), export (`evidence_*`), pagination (`api_*`), SSE (`sse_*`), health timeout (`health_*`), rate limit (`rate_limit_*`), and Prometheus (`metrics_*`) controls are all defined in `Settings` (`backend/core/config.py`) with `RTF_*` / unprefixed aliases and Pydantic bounds.
- **No Unapproved Defaults or Localhost Shortcuts:** Pattern scan for hardcoded `127.0.0.1`, `localhost`, credentials, `cf19179e`, and `docker.from_env` found **0** operational violations (only `sk-ant-` regex literal inside `secret_scanner.py`).
- **Official vs Calibrated Threshold Disclosure:** `MUTATION_MIN_KILL_RATE` (`0.60`), `QUALITY_MIN_ACCEPTANCE_SCORE` (`0.70`), and `DIVERSITY_SIMILARITY_MAX` (`0.55`) are explicitly labeled `project_calibrated_non_official` in reports and schemas.

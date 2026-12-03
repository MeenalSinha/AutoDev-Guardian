# Hardcoding Audit — Phases 14–17

**Audit Branch:** `repotask-forge-phases-14-17-audit`  
**Scan Command:** `Select-String -Path backend\services\harbor_*.py,backend\services\quality\*.py,backend\services\evidence_reporter.py,backend\services\bundle_exporter.py,backend\services\secret_scanner.py,backend\services\event_bus.py,backend\services\metrics.py,backend\api\*_routes.py,backend\worker\stage_handlers_phase1*.py -Pattern "sk-ant-|ghp_|AKIA|password\s*=|secret\s*=|0\.70|0\.55|cf19179e|pallets/click"`

## Classification Summary
| Finding | Location | Category | Rationale |
|---|---|---|---|
| `AKIA[0-9A-Z]{16}`, `ASIA[0-9A-Z]{16}`, `sk-ant-[A-Za-z0-9_-]{12,}` | `backend/services/secret_scanner.py:34-35` | `ACCEPTABLE DOMAIN CONSTANT` | Secret-detection regex patterns used by `SecretScanner` to detect and redact leaked credentials before bundle export. |
| ZIP fixed timestamp `(1980, 1, 1, 0, 0, 0)` & permissions `0o644` | `backend/services/bundle_exporter.py:322-323` | `ACCEPTABLE DOMAIN CONSTANT` | Standard deterministic ZIP normalization epoch. |
| Rubric/diversity defaults (`0.70`, `0.55`, weights) | `backend/core/config.py` / `services/quality/` | `ACCEPTABLE DOMAIN CONSTANT` | Explicitly versioned (`project-rubric-v1`, `project_calibrated_non_official`) and configurable via `Settings`. |
| Hardcoded competition SHAs / repo slugs in production modules | None found | `CLEAN` | Zero occurrences of `cf19179e` or `pallets/click` in Phase 14–17 production code. |
| Hardcoded credentials / API keys | None found | `CLEAN` | Zero `SECURITY RISK` findings. |

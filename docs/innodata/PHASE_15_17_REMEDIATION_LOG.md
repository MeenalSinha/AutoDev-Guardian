# Phases 15–17 Remediation Log

| # | Severity | Component | Defect | Remediation Applied | Re-Test Evidence |
| --- | --- | --- | --- | --- | --- |
| 1 | High | `mutation_runner.py`, `mutation_classifier.py` | Install failure subshell allowed `pytest` to misclassify `ModuleNotFoundError` as `KILLED` | Early shell brace exit + `__RTF_MUTANT_INSTALL_FAILED__=1` -> `INVALID` | `test_phase15_mutation_tester.py` (`task-4081`) |
| 2 | High | `mutation_tester.py`, `mutation_runner.py` | Called nonexistent `PathManager.create_temp_dir` / `safe_rmtree` / `resolve_in_root` | Switched to `get_temp_dir`, `cleanup_temp_dir`, `resolve_within` | `test_phase15_mutation_tester.py` (`task-4081`) |
| 3 | Critical | `0006_phases_15_17_quality_evidence.py` | 34-char revision ID overflowed PostgreSQL `alembic_version.version_num VARCHAR(32)` | Shortened revision ID to `0006_phases_15_17_evidence` | `alembic upgrade head && alembic check` on PG 16 (`task-4373`) |
| 4 | High | `bundle_exporter.py` | `_validate_arcname` used `.lstrip("./")`, masking `../etc/passwd` | Explicit prefix & `PurePosixPath` traversal guard prior to `normpath` | `test_phase16_bundle_exporter.py` (`task-4458`) |
| 5 | Medium | `evidence_reporter.py`, `stage_handlers_phase16.py` | Passed ORM object to `verify_artifact`, read nonexistent `PipelineStage.duration_sec`, passed wrong `metrics_json` kwarg | Updated calls to `verify_artifact(db, str(art.id), allow_system_access=True)`, delta timestamps, `metrics=` | `test_phase16_*.py` (`task-4458`) |
| 6 | High | `rate_limit.py`, Phase 17 routers, `metrics.py` | SlowAPI callable limits raised `TypeError(request)` and ignored per-instance `load_settings()` overrides | Zero-arg dynamic callables backed by `ACTIVE_RATE_LIMIT_SETTINGS` `ContextVar` bound in ASGI middleware | `test_phase17_*.py` (`task-4329`) |
| 7 | Medium | `secret_scanner.py`, `bundle_exporter.py` | Broad `_BEARER_RE` blocked upstream Click `CHANGES.md` prose (`"basic support"`) and `url` mask `***` triggered post-redaction re-scan | Added `_STRICT_AUTH_SCHEME_RE`, `scan_high_confidence_secrets`, and `***` exemption | `test_phase16_secret_scanner.py` (`task-4458`) |

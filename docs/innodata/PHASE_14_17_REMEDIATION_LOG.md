# Phase 14–17 Remediation Log

**Audit Branch:** `repotask-forge-phases-14-17-audit`

## Remediation Entry 1 — Deterministic Evidence Bundle Exports (`AUD-14-17-01`)
- **Severity:** `MEDIUM`
- **File Modified:** `backend/services/evidence_reporter.py`
- **Root Cause:** `EvidenceReporter.build_and_persist` populated `JobEvidenceDocument.generated_at` using `datetime.now(timezone.utc).isoformat()`, causing every export call to produce different `JOB_EVIDENCE.json`, `VALIDATION_REPORT.md`, `SHA256SUMS.json`, and `archive_sha256` values even when underlying DB state was immutable.
- **Fix:** Derived `generated_at` deterministically from `job.finished_at or job.updated_at or job.created_at` (normalized to UTC ISO-8601), falling back to `datetime.now(timezone.utc).isoformat()` only when all job timestamps are `None`.
- **Regression Test Added:** `test_bundle_exporter_deterministic_identical_archives` in `backend/tests/test_phase16_bundle_exporter.py`.
- **Verification:** `python -m pytest backend/tests/test_phase16_evidence_reporter.py backend/tests/test_phase16_bundle_exporter.py -v --tb=short` -> `4 passed in 21.98s`.

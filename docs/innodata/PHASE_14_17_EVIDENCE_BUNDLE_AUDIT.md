# Phase 14–17 Evidence Integrity & Bundle Export Audit

**Audit Branch:** `repotask-forge-phases-14-17-audit`

## 1. Causal Chain & Profile Isolation
- **`backend/services/evidence_reporter.py`:** `EvidenceReporter.build_and_persist` verifies artifact SHA-256 integrity, NOP/ORACLE `ValidationRun` states, cleanup status (`_SAFE_CLEANUP_STATES`), `QualityReport` verdicts, and `DiversityVerification` results, raising `EvidenceCompletenessError` on broken lineage unless `allow_incomplete_diagnostic=True`.
- **Export Profiles (`public`, `reviewer`, `internal`):**
  - `public`: omits `evidence/validation/`, omits `evidence/diversity/DIVERSITY_REPORT.json`, sets `rejected_candidates=[]`, and sets `llm_usage.calls=[]`.
  - `reviewer`: includes validation/diversity/rejected candidates while omitting raw `llm_usage.calls`.
  - `internal`: includes full `llm_usage.calls` telemetry.
- **Copy-Only Secret Scanning (`backend/services/secret_scanner.py`):** `SecretScanner.scan_and_redact_directory` redacts or blocks secrets on staged export copies only, preserving internal DB/artifact records untouched.

## 2. Remediation: Non-Deterministic `generated_at` in `EvidenceReporter` (`MEDIUM`)
- **Finding:** `EvidenceReporter.build_and_persist` previously set `generated_at=datetime.now(timezone.utc).isoformat()` on every call, embedding wall-clock timestamps into both `JOB_EVIDENCE.json` and `VALIDATION_REPORT.md`. Consequently, two consecutive `BundleExporter.export_job_bundle()` calls on identical immutable job state produced different `archive_sha256` hashes.
- **Fix Applied:** Updated `backend/services/evidence_reporter.py` to derive `generated_at` deterministically from `job.finished_at or job.updated_at or job.created_at` (normalized to UTC ISO-8601), falling back to `datetime.now(timezone.utc)` only if all persisted job timestamps are `None`.
- **Regression Test Added:** `test_bundle_exporter_deterministic_identical_archives` in `backend/tests/test_phase16_bundle_exporter.py` verifies two consecutive `export_job_bundle(..., export_profile="reviewer")` calls yield identical `archive_sha256`, `archive_size_bytes`, and ZIP bytes.

## 3. Executed Verification
| Suite | Scope | Result |
|---|---|---|
| `test_phase16_secret_scanner.py` | Copy-only redaction & blocking | **1 passed in 0.40s** |
| `test_phase16_evidence_reporter.py` | Causal chain & fail-closed corruption | **1 passed** (re-run with exporter: 4 passed in 21.98s) |
| `test_phase16_bundle_exporter.py` | Profiles, traversal/limits, determinism regression | **3 passed** (re-run with reporter: 4 passed in 21.98s) |
| `test_phase16_e2e_export.py` | Coordinator Stages 17–18 full job export | **1 passed in 40.93s** |

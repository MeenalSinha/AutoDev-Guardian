# Bundle Export Format & Profiles (Phase 16)

Implemented in [bundle_exporter.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/services/bundle_exporter.py).

## Directory Layout inside Exported ZIP

```text
JOB_EVIDENCE.json
VALIDATION_REPORT.md
BUNDLE_MANIFEST.json
SHA256SUMS.json
README.md
harbor_tasks/<task_slug>/
  instruction.md
  task.toml
  environment/Dockerfile
  solution/solve.sh
  solution/reference.patch
  tests/...
  package.tar.gz          # Exact checksummed Harbor package archive
evidence/mutation/<task_slug>_MUTATION_REPORT.json
evidence/diversity/DIVERSITY_REPORT.json              (reviewer, internal)
evidence/validation/<task_slug>_<mode>_a<n>_result.json (reviewer, internal)
```

## Export Profiles (`settings.evidence_export_profile`)

- `reviewer` (default): Selected Harbor packages, mutation/diversity/validation summaries, `JOB_EVIDENCE.json`, `VALIDATION_REPORT.md`, copy-redacted per `THR-06`.
- `public`: Publishable artifact layout omitting internal validation logs, diversity diagnostics, rejected candidates, and `llm_usage.calls`.
- `internal`: Complete diagnostics including LLM call records (still secret-scanned and copy-redacted).

## Determinism & Verification

- ZIP entries are sorted lexicographically with normalized timestamps `(1980, 1, 1, 0, 0, 0)` and permissions `0o644`.
- `BundleExporter._verify_zip_round_trip` extracts the written ZIP into an isolated temp directory inside `PathManager.temp_root`, rejects symlinks/`..`/drive paths, and verifies SHA-256 of every file against `SHA256SUMS.json` before committing the `EvidenceBundle` record.

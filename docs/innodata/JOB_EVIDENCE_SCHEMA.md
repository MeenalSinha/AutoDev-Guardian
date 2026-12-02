# `JOB_EVIDENCE.json` Schema (Phase 16)

Validated by strict Pydantic v2 `JobEvidenceDocument` (`extra="forbid"`) in [evidence_reporter.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/services/evidence_reporter.py).

## Top-Level Fields

- `schema_version` (`"1.0"` via `settings.evidence_schema_version`)
- `exporter_version` (`"1.0.0"` via `settings.evidence_exporter_version`)
- `generated_at` (ISO-8601 UTC timestamp)
- `evidence_status`: `"final"` | `"incomplete_diagnostic"` | `"blocked"`
- `export_profile`: `"reviewer"` | `"public"` | `"internal"`
- `project_id`, `job_id`, `target_task_count`, `selected_task_count`
- `repository`: `EvidenceRepositorySection` (`slug`, `remote_url`, `language`, `license_spdx`, `git_ref`, `commit_sha`, `tag_object_sha`, `package_version`, `is_clean`, `is_allowlisted`)
- `baseline`: `EvidenceBaselineSection` (counts, `install_cmd`, `test_cmd`, `duration_sec`)
- `selected_tasks`: list of `EvidenceTaskSection` (lineage SHAs, `nop_validation`, `oracle_validation`, `quality_verdict`, `selection_status`, `overall_quality_score`, `rubric_version`, `mutation_threshold_version`, `mutation_threshold`, `mutation_kill_rate`, `mutation_counts`, `artifact_ids`)
- `rejected_candidates`: summary of non-selected candidates (omitted when `export_profile == "public"`)
- `diversity`: parsed `DIVERSITY_REPORT.json` summary
- `llm_usage`: `EvidenceLLMUsageSection` (`call_count`, `tokens_in`, `tokens_out`, `estimated_cost_usd`, `has_unavailable_tokens`, `has_unavailable_costs`, `models_used`, `disclosure`, `calls` for `internal` profile)
- `stage_ledger`: ordered `PipelineStage` list with status, attempts, and duration
- `integrity`: `EvidenceIntegritySection` (`completeness_passed`, `checked_artifact_count`, `verified_artifact_ids`, `missing_evidence`, `integrity_errors`)
- `disclosures`: explicit calibrated threshold and telemetry disclosures

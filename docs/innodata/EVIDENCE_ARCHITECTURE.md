# Evidence Architecture (Phase 16)

Phase 16 implements end-to-end causal chain verification, report synthesis, copy-only secret redaction, and deterministic ZIP export across **DAG Stage 17 (`validated_package_assembly`)** and **DAG Stage 18 (`evidence_reports_generation`)** in [stage_handlers_phase16.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/worker/stage_handlers_phase16.py).

## Components

1. **[EvidenceReporter](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/services/evidence_reporter.py):** Verifies the full causal provenance chain (`Repository -> RepositorySnapshot -> BaselineVerification -> FeatureCandidate -> FeatureSpecification -> ReferencePatch -> TestSuite -> HarborTask -> ValidationRun (NOP & ORACLE) -> QualityReport -> Diversity Report -> ArtifactStore`) and generates versioned `JOB_EVIDENCE.json` + `VALIDATION_REPORT.md`.
2. **[SecretScanner](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/services/secret_scanner.py):** Scans staged export directories per `THR-06`, performing copy-only redaction on text/JSON/log copies while never mutating original internal artifacts, and blocking exports containing forbidden secret files (`.env`, `.pem`, `.key`, `id_rsa`, `credentials.json`) or unredactable secrets.
3. **[BundleExporter](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/services/bundle_exporter.py):** Enforces archive limits (`evidence_max_file_count`, `evidence_max_artifact_bytes`, `evidence_max_archive_bytes`, `evidence_max_path_length`, `evidence_max_nesting_depth`), computes `SHA256SUMS.json`, writes deterministic ZIPs, runs full extraction + hash round-trip verification, and records immutable versioned `EvidenceBundle` rows.

# Reproducibility & Provenance Audit Trail (Phase 16)

Implemented by `EvidenceReporter.build_and_persist` in [evidence_reporter.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/services/evidence_reporter.py).

## Verified Causal Links

Every `evidence_status == "final"` bundle proves:
1. Repository matches allowlist (`Repository.is_allowlisted == True`), clean 40-char commit SHA (`RepositorySnapshot.commit_sha`).
2. Latest `BaselineVerification` for that snapshot passed cleanly.
3. Selected task count equals `Project.target_task_count` (`is_final_selected == True`).
4. Each selected task satisfies:
   - `task_type == "feature"` and `novelty_status == "verified_novel"`.
   - `FeatureSpecification.leakage_check_passed` & `immutable_locked`.
   - `ReferencePatch.git_apply_clean`, `sast_passed`, and `base_commit == snapshot.commit_sha`.
   - `TestSuite.offline_policy_passed` & `differential_status == "passed"`.
   - `HarborTask.lint_passed` & `base_commit == snapshot.commit_sha`.
   - Passed `ValidationRun(mode="nop", reward=0.0)` and `ValidationRun(mode="oracle", reward=1.0)` with safe container cleanup status (`ALREADY_REMOVED`, `REMOVED_BY_FALLBACK`, or `NO_CONTAINER_SPAWNED`).
   - `QualityReport(verdict="accepted", selection_status="selected")` with real `mutation_kill_rate >= mutation_threshold`.
   - `DIVERSITY_REPORT.json` verified with `passed=True`.
   - Every referenced `Artifact` row passes on-disk SHA-256 checksum verification (`ArtifactStore.verify_artifact`).
5. Fail-closed gate: `allow_incomplete_diagnostic=False` raises `EvidenceCompletenessError` on any missing link or tampered artifact/reward.

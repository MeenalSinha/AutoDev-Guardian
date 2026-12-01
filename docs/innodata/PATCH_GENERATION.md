# Phase 11 — Reference Patch Generation (`PatchGenerator`)

## Architecture & Workflow (DAG Stage 9: `reference_patch_generation`)

1. **Input Gate**: Requires Stage 8 (`feature_spec_generation`) passed and `immutable_locked=True` `FeatureSpecification` records alongside stored `instruction.md` artifacts.
2. **Context Retrieval (`_build_repo_context`)**:
   - Combines `FeatureCandidate.target_files_json` with Phase 7 hybrid retrieval hits (`RepoIntelligenceQuery.search(...)`).
   - Enforces path containment within the baseline snapshot root and caps each excerpt using `Settings.patch_context_max_file_bytes` wrapped with `wrap_untrusted_content(...)`.
3. **Structured Implementation Plan (`ImplementationPlanPayload`)**:
   - Generated via `LLMGateway.generate_structured(...)` using YAML prompt `backend/services/llm/prompts/implementation_plan_v1.yaml`.
   - Persisted as `artifact_type='impl_plan'` and referenced via `ReferencePatch.plan_artifact_id`.
4. **Unified Diff & Bounded Repair Loop**:
   - Uses `backend/services/llm/prompts/reference_patch_v1.yaml` up to `Settings.patch_max_repair_attempts` attempts.
   - Feeds exact verification errors back into subsequent repair turns.
   - **Audit Preservation**: Every failed intermediate patch attempt is saved to `ArtifactStore` (`validation_log`) and linked inside `ReferencePatch.verification_report_json["attempt_history"]`. If retries exhaust, a `ReferencePatch` row with `verification_status="failed"` is persisted before raising `PatchGenerationError`.
5. **Harbor Oracle Script (`solution/solve.sh`)**:
   - Deterministically rendered with LF line endings via `render_solve_sh(...)` embedding the SHA-256-verified diff inside a quoted `git apply` heredoc (`artifact_type='solve_script'`).

## Configuration Controls (`backend/core/config.py`)

- `PATCH_MAX_REPAIR_ATTEMPTS` (`patch_max_repair_attempts`)
- `PATCH_MAX_BYTES` (`patch_max_bytes`)
- `PATCH_MAX_FILES` (`patch_max_files`)
- `PATCH_MAX_DIFF_LINES` (`patch_max_diff_lines`)
- `PATCH_CONTEXT_TOP_K` (`patch_context_top_k`)
- `PATCH_CONTEXT_MAX_FILE_BYTES` (`patch_context_max_file_bytes`)
- `PATCH_SYNTAX_CHECK_TIMEOUT_SEC` (`patch_syntax_check_timeout_sec`)

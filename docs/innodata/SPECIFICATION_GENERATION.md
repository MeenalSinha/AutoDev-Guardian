# Feature Specification Generation (Phase 10 / Stage 8)

## 1. Purpose
[`SpecGenerator`](../../backend/services/spec_generator.py) executes DAG Stage 8 (`feature_spec_generation`), turning verified novel candidates (`VERIFIED_NOVEL`) into self-contained, unambiguous, non-leaking Harbor-ready `instruction.md` specifications.

---

## 2. Pipeline & Invariants
1. **Verified Prerequisite**: Refuses generation (`SpecGenerationError`) for any candidate whose `novelty_status != 'verified_novel'`.
2. **Architecture Grounding**: Injects relevant public symbol signatures and indexed chunks wrapped in cryptographic `<untrusted_repo_content>` isolation tags into the versioned [`feature_specification_v1.yaml`](../../backend/services/llm/prompts/feature_specification_v1.yaml) prompt via `LLMGateway.generate_structured`.
3. **Deterministic Rendering**: Renders structured `GeneratedSpecificationPayload` sections deterministically into standardized Markdown via `render_instruction_markdown()`.
4. **Lint & Bounded Repair**: Evaluates rendered specifications through [`SpecLinter`](../../backend/services/spec_linter.py). Failing specs trigger up to `Settings.spec_max_repair_attempts` targeted repairs preserving the candidate's scope before failing closed.
5. **Immutable Versioned Persistence**: Persists both `instruction.md` and `spec.json` via `ArtifactStore` (`artifact_type='feature_spec'`), computes SHA-256 `content_sha256`, and writes an immutable versioned [`FeatureSpecification`](../../backend/core/models/entities.py) record (`immutable_locked=True` when passed).

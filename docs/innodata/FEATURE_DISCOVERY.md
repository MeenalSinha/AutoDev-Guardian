# Feature Opportunity Discovery (Phase 9 / Stage 6)

## 1. Architecture
[`DiscoveryService`](../../backend/services/discovery_service.py) drives DAG Stage 6 (`feature_opportunity_discovery`) by combining:
- **Phase 7 Repository Intelligence** (`RepoIntelligenceQuery`): subsystem profiles, public API symbols, extension points, mapped tests, and BM25/hybrid retrieved code & documentation chunks.
- **Phase 8 LLMGateway**: versioned `feature_discovery` prompt template loaded from [`feature_discovery_v1.yaml`](../../backend/services/llm/prompts/feature_discovery_v1.yaml), wrapped in cryptographic `<untrusted_repo_content>` isolation tags, validated strictly via Pydantic (`DiscoveryProposalBatch`).

---

## 2. Competition-Aligned Guardrails & Oversampling
- **Oversampling**: Requests `max(Settings.discovery_min_candidates, Settings.discovery_candidate_oversample_count)` (default `10`, minimum `8`) candidates across distinct repository subsystems so downstream novelty verification retains at least `Settings.discovery_target_task_count` (`5`) valid tasks.
- **Non-Feature Rejection**: `classify_non_feature_rejection()` deterministically rejects `bug_fix` and `refactor`-only proposals (via both `task_type` and regex/intent screening) as `rejected_bug_fix` or `rejected_refactor_only`, preserving audit evidence in `FeatureCandidate`.
- **No Unapproved Mutations**: Discovery operates read-only against the verified snapshot index.

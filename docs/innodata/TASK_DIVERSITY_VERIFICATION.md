# Multi-Modal Task Diversity Verification (Phase 15)

Implemented in [diversity_features.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/services/quality/diversity_features.py) and [diversity_verifier.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/services/quality/diversity_verifier.py).

## Feature Extraction (`TaskDiversityProfile`)

For every quality-accepted `HarborTask` candidate in the pool (`diversity_candidate_pool_limit`, default `20`):
- `changed_files`: normalized file paths from `ReferencePatch.files_changed_json` (`Jaccard`).
- `symbols`: added AST function/class symbols + repository graph symbols (`Jaccard`).
- `ast_histogram`: AST node type frequency histogram of added patch code (`Cosine`).
- `test_intent_tokens`: AST-extracted assertion patterns, call targets, and test identifier tokens (`Jaccard`).
- `semantic_tokens` / `embedding_vector`: deterministic unigram+bigram lexical vector fallback (`deterministic_lexical_cosine`), or provider embeddings via `LLMGateway.embed(...)` when `settings.ai_embedding_model` is configured (`provider_embedding`).
- `subsystem`: normalized target subsystem string (`1.0` overlap if identical, `0.0` otherwise).

## Pairwise Metrics & Duplicate Gate

`compute_pair_metrics(...)` computes:
- `behavioral_overlap = 0.45 * semantic_similarity + 0.35 * test_intent_similarity + 0.20 * structural_similarity`
- `combined_similarity = 0.20 * file_overlap + 0.15 * symbol_overlap + 0.20 * structural_similarity + 0.25 * semantic_similarity + 0.10 * test_intent_similarity + 0.10 * subsystem_overlap`
- `diversity_score = 1.0 - combined_similarity`
- Behavioral duplicate flag (`is_behavioral_duplicate`): triggered when `behavioral_overlap >= settings.diversity_behavioral_overlap_max` (default `0.50`) or `(file_overlap >= 0.8 and semantic_similarity >= 0.6)`.

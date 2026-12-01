# Documentation Indexing & Hybrid Retrieval (Phase 7)

## 1. Documentation & Changelog Indexing
[`doc_indexer.py`](../../backend/services/repo_intelligence/doc_indexer.py) indexes:
- `README*` (`readme`)
- `CHANGES*`, `CHANGELOG*`, `HISTORY*`, `RELEASE*` (`changelog`)
- Markdown (`.md`) and reStructuredText (`.rst`) sections split by heading hierarchy with exact `start_line..end_line` spans
- Package metadata (`pyproject.toml`, `setup.cfg`, `package.json`, `CMakeLists.txt`)
- Module & public symbol docstrings (`module_docstring`, `symbol_docstring`)

Backtick-delimited identifiers in documentation sections are cross-linked against `SymbolGraph` (`related_symbols`) so discovery and novelty verification trace documented features directly back to code symbols.

---

## 2. Deterministic Chunking
[`build_deterministic_chunks`](../../backend/services/repo_intelligence/retrieval.py) chunks source code along AST symbol boundaries and docs along heading boundaries, respecting `Settings.repo_intel_chunk_max_chars`, `Settings.repo_intel_chunk_overlap_chars`, and `Settings.repo_intel_max_chunks`, attaching SHA-256 content hashes and line spans.

---

## 3. BM25 Lexical Index + Honest Semantic Embedding Policy
- **BM25 Lexical Search (`BM25Index`)**: code-aware identifier tokenization splits `snake_case` and `camelCase` identifiers while preserving full tokens, scored via Okapi BM25 (`Settings.repo_intel_bm25_k1`, `Settings.repo_intel_bm25_b`).
- **Genuine Embeddings Only (`EmbeddingClient`)**: accepts real configured embedding providers (`openai`, `openai_compatible`, `ollama`, `gemini` via Phase 8 Gateway or injected embedding callbacks). **Hash-based or random pseudo-vectors are strictly forbidden.**
  - When no real embedding provider is configured (`repo_intel_embedding_provider='none'`) or available, `embedding_complete=False`, `RepositoryIndex.status='incomplete'`, and retrieval operates transparently in `mode='bm25_lexical'`.
  - When real embeddings are present, `HybridRetriever` fuses BM25 and cosine semantic rankings using configurable Reciprocal Rank Fusion (`repo_intel_rrf_k`) and normalized weights (`repo_intel_hybrid_lexical_weight`, `repo_intel_hybrid_semantic_weight`) in `mode='hybrid'`.

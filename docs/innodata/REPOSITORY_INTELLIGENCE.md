# Repository Intelligence Architecture (Phase 7)

## 1. Purpose
Phase 7 transforms a verified repository snapshot at a fixed commit SHA into a structured, persistent, queryable architectural knowledge base used by Feature Opportunity Discovery (Stage 6), Novelty Verification (Stage 7), and Feature Specification Generation (Stage 8).

All analysis runs in DAG Stage 5 (`repository_intelligence`) via [`RepositoryIntelligenceService`](../../backend/services/repo_intelligence/indexer.py) and exposes a read/search/impact interface via [`RepoIntelligenceQuery`](../../backend/services/repo_intelligence/query.py) and authenticated API endpoints (`/api/jobs/{job_id}/repository-index*`).

---

## 2. Static Safety Guarantees

Target repository code is **untrusted input**:
- Python source and test files are parsed strictly with Python stdlib `ast.parse()` inside [`PythonASTAdapter`](../../backend/services/repo_intelligence/adapters.py).
- Target repository directories are **never** added to `sys.path`, imported via `importlib`, executed, or `eval()`ed.
- Filesystem traversal skips symlinks escaping the repository root, honors centralized ignore directories (`Settings.repo_intel_ignored_dirs`), enforces file-size and total-file/chunk caps (`repo_intel_max_file_bytes`, `repo_intel_max_repo_files`, `repo_intel_max_chunks`), and skips binary NUL files cleanly.
- Syntax errors are captured per-file as structured `ParseDiagnostic` entries rather than crashing index construction.

---

## 3. Pluggable Language Adapter Boundary

| Adapter | Language | Extensions | Implemented | Current Scope |
|---|---|---|---|---|
| `PythonASTAdapter` | `python` | `.py`, `.pyi` | `True` | Full static AST support (tested against `pallets/click` 8.5.1) |
| `TypeScriptStubAdapter` | `typescript` | `.ts`, `.tsx`, `.mts`, `.cts` | `False` | Registered interface for future `colinhacks/zod`; files logged in `unsupported_files` |
| `CppStubAdapter` | `cpp` | `.cpp`, `.cc`, `.cxx`, `.hpp`, `.hxx`, `.hh`, `.h`, `.c` | `False` | Registered interface for future `open-source-parsers/jsoncpp`; files logged in `unsupported_files` |

Unimplemented language files are never faked as analyzed; they are transparently reported in `RepositoryIndex.unsupported_files_json`.

---

## 4. Snapshot-Pinned Persistence & Invalidation

- `RepositoryIndex` rows in PostgreSQL/SQLite enforce a uniqueness key over `(snapshot_id, parser_version, chunking_version)`.
- The full serialized snapshot (`RepositoryIntelligenceSnapshot`) is persisted via `ArtifactStore` (`artifact_type='repo_index'`) with SHA-256 verification.
- Re-running Stage 5 on the same `(snapshot_id, parser_version, chunking_version)` with a matching commit SHA and valid artifact checksum reuses the cached index cleanly.
- Changing the repository snapshot (commit SHA) or updating `RTF_REPO_INTEL_PARSER_VERSION` / `RTF_REPO_INTEL_CHUNKING_VERSION` automatically invalidates prior cached entries and rebuilds a fresh index.

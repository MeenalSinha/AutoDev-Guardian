# Symbol Graph Design (Phase 7)

## 1. Symbol Extraction (`PythonASTAdapter`)
[`PythonASTAdapter`](../../backend/services/repo_intelligence/adapters.py) extracts `SymbolNode` entities containing:
- `symbol_id`: deterministic SHA-256 hash over `(file_path, qualname, kind)`.
- `kind`: `module`, `class`, `function`, `method`, `async_function`, `async_method`, `property`, `constant`.
- `parameters` (`ParameterInfo`): positional-only, positional-or-keyword, `*args`, keyword-only, `**kwargs`, type annotations (`ast.unparse`), and default expressions.
- `return_annotation`, `decorators`, `bases`, `docstring`, `start_line..end_line`, `is_public`, `is_exported` (via `__all__` inspection), and `is_test`.

---

## 2. Dependency Edges & Confidence Levels (`SymbolGraph`)
[`SymbolGraph`](../../backend/services/repo_intelligence/symbol_graph.py) resolves AST references (`imports`, `calls`, `inherits`, `decorates`, `exports`) into directed `DependencyEdge` records with explicit confidence levels:
- `CONFIRMED_STATIC_REFERENCE`: unique dotted module/symbol resolution (e.g., relative `from .engine import WidgetEngine`, same-module reference, or unambiguous repository symbol).
- `POSSIBLE_REFERENCE`: ambiguous unqualified name matching multiple non-test or repo symbols.
- `UNRESOLVED_REFERENCE`: external third-party/stdlib symbol or dynamic call target outside the static index.

---

## 3. Architectural Queries & Subsystem Discovery
- **`find_symbol` / `resolve_public_identifier`**: exact, qualified, and substring lookup over public APIs and internals.
- **`get_dependencies` / `get_dependents`**: outgoing/incoming AST edges.
- **`impact_radius(target)`**: computes directly dependent symbols and impacted files for change planning and novelty blast-radius analysis.
- **`build_subsystem_profiles()`**: aggregates modules by package subsystem (e.g. `click.core`, `click.termui`, `click.shell_completion`), surfacing file counts, public API surface counts, linked test coverage, docs, and extension points (classes / decorated entrypoints).

# Phases 7–10 Remediation Report

---

## 1. Before / After Defect Register

| ID | Severity | Phase | File / Function | Root Cause | Fix Applied | Regression Test |
|---|---|---|---|---|---|---|
| **DEF-01** | HIGH | Phase 8 | `services/llm/providers.py` (`_post_json`) | Unbounded response JSON buffering | Added `llm_max_response_bytes` (`RTF_LLM_MAX_RESPONSE_BYTES`, default `2097152`) check before `resp.json()` | `test_phase8_stress_edge_cases` |
| **DEF-02** | HIGH | Phase 10 | `services/spec_linter.py` (`SpecLinter.lint`), `core/config.py` | Missed bare `test_*.py`, Windows `tests\...`, `solution/solve.sh`, `tests/test.sh`, and echoed prompt-injection markers | Expanded `_TEST_CODE_RE`, `spec_forbidden_path_markers`, and added `LEAK_PROMPT_INJECTION` | `test_phase10_and_api_stress_edge_cases` |
| **DEF-03** | MEDIUM | Phase 10 | `core/models/entities.py`, `services/spec_generator.py` | Locked specs could be updated in ORM; concurrent version allocation lacked lock/retry | Added `@event.listens_for(FeatureSpecification, "before_update")` immutability lock + `with_for_update()` / savepoint retry | `test_phase10_and_api_stress_edge_cases` |
| **DEF-04** | MEDIUM | Phase 7 | `services/repo_intelligence/adapters.py`, `indexer.py` | `_walk_body` skipped `ast.If`/`ast.Try`/`ast.With`; `indexer` silently decoded bad UTF-8, truncated silently at `max_repo_files`, and lacked savepoint on concurrent index upserts | Added recursive conditional/try/with AST walk, UTF-8 `ParseDiagnostic`, `<repository>` truncation warning, and `begin_nested()` `IntegrityError` handling | `test_phase7_stress_edge_cases` |
| **DEF-05** | MEDIUM | Phase 9 | `services/novelty_verifier.py` (`verify_candidates`) | Non-zero/error `git log` on a `.git` checkout fell through to `VERIFIED_NOVEL` | Classified candidates as `NEEDS_REVIEW` (`passed=False`) whenever `.git` history scan errors | `test_phase9_stress_edge_cases` |
| **DEF-06** | MEDIUM | API | `api/forge_routes.py` | `/repository-index/search`, `/candidates`, `/specifications` lacked query length and pagination bounds | Added `Query(min_length=1, max_length=1000)` on `q` and `limit`/`offset` pagination | `test_phase10_and_api_stress_edge_cases` |

---

## 2. Final Regression Summary

- **Phases 7–10 Focused + Stress + E2E (`not postgresql`):** **22 passed, 1 deselected** (`141.37s`)
- **Phases 5–6 Git, Docker & Stages 1–4 E2E:** **11 passed** (`105.36s`)
- **Phases 1–4, Audit, Offline & API (`not live_redis and not postgresql and not test_real_pypi_fetch`):** **134 passed, 4 deselected** (`197.30s`)
- **Live PostgreSQL 16 + Alembic `0003` + Redis 7 + Celery + Docker Stages 1–8:** **4 passed** (`7.24s` + `72.33s` + `21.56s`)
- **Frontend & Static:** `compileall` (`exit 0`), `bandit` (`exit 0`), `npx vitest run` (**6 passed**, `3.46s`), `npx vite build` (`639` modules, `2.97s`).
- **Remaining Blocker:** Stage 9 (`reference_patch_generation`) and Phases 11–18 remain intentionally unimplemented (`BLOCKED`).

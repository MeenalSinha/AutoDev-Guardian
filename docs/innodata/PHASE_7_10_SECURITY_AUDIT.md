# Security Audit — Phases 7–10

**Audit Scope:** Static AST repository analysis, LLM prompt-injection & credential security, HTTP response bounds, anti-leakage boundary (**TB-4**), immutability enforcement, read-only Git inspection, API authorization/input bounds, and Bandit SAST.

---

## 1. Threat Model & Remediations Verified

| Threat / Boundary | Control & Remediation | Verification |
|---|---|---|
| **Target Repo Code Execution on Worker** | [`PythonASTAdapter`](../../backend/services/repo_intelligence/adapters.py) uses stdlib `ast.parse` only; symlinks skipped; zero `exec`/`eval`/`importlib`/`sys.path`. | `test_phase7_stress_edge_cases` verifies trap file with `Path(...).write_text(...)` never executes. |
| **Prompt Injection via Repo Context (THR-01)** | [`wrap_untrusted_content`](../../backend/services/llm/security.py) escapes close tags, neutralizes `<system>`/`[INST]`/`### SYSTEM:`, and [`SpecLinter`](../../backend/services/spec_linter.py) rejects echoed prompt-injection markers (`LEAK_PROMPT_INJECTION`). | `test_phase8_stress_edge_cases` & `test_phase10_and_api_stress_edge_cases`. |
| **Secret Exposure in Errors & Raw Artifacts (THR-06)** | [`redact_payload`](../../backend/services/llm/security.py) masks API keys & `core/redaction.py` patterns across HTTP errors and persisted `llm_raw_output` artifacts. | `test_phase8_stress_edge_cases` (`401` secret masking verified). |
| **Unbounded Model HTTP Responses** | Added configurable `llm_max_response_bytes` (`RTF_LLM_MAX_RESPONSE_BYTES`, default `2097152`) checked in `ProviderAdapter._post_json` before JSON decoding. | `test_phase8_stress_edge_cases` verifies `>1024`-byte payload rejected cleanly. |
| **Hidden Test, Patch & Path Leakage (TB-4)** | [`SpecLinter`](../../backend/services/spec_linter.py) blocks `def test_`, `import pytest`, unified diff hunks, `/logs/verifier`, `solution/solve.sh`, `tests/test.sh`, bare `test_*.py` / Windows `tests\...` paths, and internal UUID storage paths. | `test_phase10_spec_linter.py` & `test_phase10_and_api_stress_edge_cases`. |
| **Tampering With Locked Specs** | SQLAlchemy `before_update` listener on [`FeatureSpecification`](../../backend/core/models/entities.py) rejects mutations once `immutable_locked=True`. | `test_phase10_and_api_stress_edge_cases` verifies `ValueError("...immutable_locked...")`. |
| **Uncertain Git Novelty Passing Silently** | [`NoveltyVerifier`](../../backend/services/novelty_verifier.py) classifies candidates as `NEEDS_REVIEW` when `.git` exists but read-only `git` command fails/times out. | `test_phase9_stress_edge_cases`. |
| **API IDOR & Oversized Queries** | `require_active_user` + `authorize_job` (`404` cross-user) + `Query(min_length=1, max_length=1000)` on search + `limit`/`offset` bounds. | `test_phase10_and_api_stress_edge_cases`. |

---

## 2. Bandit SAST Result

- `python -m bandit -r backend/api backend/core backend/worker backend/services -ll -q` → **Exit `0`** (`0` Medium/High findings).
- Remaining known low/pre-existing note: `backend/agents/deployment_agent.py` (outside Phases 7–10 production worker/service packages) retains pre-existing `urllib.request.urlopen` (`B310`).

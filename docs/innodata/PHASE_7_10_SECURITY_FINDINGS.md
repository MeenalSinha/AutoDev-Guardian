# Security Audit & Findings Report — Phases 7–10

**Audit Scope:** Static analysis, prompt-injection defense, untrusted repository analysis safety, AI Gateway resource controls, secret redaction, anti-leakage boundary (**TB-4**), and API access control across Phases 7–10.

---

## 1. Threat Mitigations Verified

| Threat / Boundary | Mitigation Implemented | Verification Evidence |
|---|---|---|
| **Arbitrary Code Execution via Target Repo Analysis** | [`PythonASTAdapter`](../../backend/services/repo_intelligence/adapters.py) uses pure `ast.parse(...)` on UTF-8 text bounded by `repo_intel_max_file_bytes`. Zero `importlib`, `exec`, `eval`, or `sys.path` mutation of target repository code on the worker host. | `test_phase7_repo_intelligence.py::test_repo_intelligence_never_executes_untrusted_code` passes with side-effect Python modules in the fixture tree. |
| **Prompt Injection via Untrusted Repo Code / Docs (THR-01)** | [`wrap_untrusted_content`](../../backend/services/llm/security.py) escapes embedded tag markers and wraps every AST snippet, symbol signature, doc excerpt, and changelog chunk in `<untrusted_repo_content source="..." label="...">` blocks while Stage 6–8 system prompts explicitly prohibit following instructions inside data blocks. | `test_phase8_llm_gateway.py::test_prompts_registry_injection_defense_and_concurrent_budget_guard` |
| **Secret Leakage in Logs, Errors & Failure Artifacts (THR-06)** | [`redact_payload`](../../backend/services/llm/security.py) + existing `backend/core/redaction.py` strip API keys, Bearer tokens, and DB URLs before persisting `llm_raw_output` artifacts or exception messages. | `test_phase8_llm_gateway.py::test_structured_output_repair_and_failed_payload_artifact_persistence` |
| **Hidden Test / Reference Patch Leakage in Specs (TB-4)** | [`SpecLinter`](../../backend/services/spec_linter.py) rejects pytest definitions/imports/nodeids (`LEAK_HIDDEN_TEST`), unified diff hunks (`LEAK_REFERENCE_PATCH`), verifier/Harbor markers (`LEAK_VERIFIER_INTERNALS`), internal `/app/var/` or UUID paths (`LEAK_INTERNAL_ARTIFACT_PATH`), vague criteria (`VAGUE_SPEC_LANGUAGE`), and ungrounded symbols while preserving legitimate public usage examples. Stage 8 fails cleanly and refuses to lock (`immutable_locked=False`) persistently failing drafts. | `test_phase10_spec_linter.py` (`2 passed`) & `test_phase10_spec_generator.py` (`2 passed`). |
| **Read-Only Git Subprocess Safety** | [`NoveltyVerifier`](../../backend/services/novelty_verifier.py) Check 4 executes `git` via fixed argument lists with `shell=False` and read-only commands (`rev-list`, `log`, `show`), never mutating the baseline checkout. | `test_phase9_novelty.py::test_novelty_verifier_detects_post_baseline_upstream_commit_without_mutating_checkout` |
| **Tenant / Ownership Isolation (IDOR Protection)** | All new Phase 7–10 endpoints (`/jobs/{id}/repository-index*`, `/llm-usage`, `/candidates*`, `/specifications*`) enforce `require_active_user` + `authorize_job(...)` returning `404` for unauthorized users. | `test_phase7_10_e2e_click.py` cross-user `404` checks across all Phase 7–10 API routes. |
| **Budget & Concurrency Exhaustion** | [`BudgetGuard`](../../backend/services/llm/accounting.py) reserves max estimated job cost under thread locking against `AI_MAX_COST_USD_PER_JOB`, and [`DistributedRateLimiter`](../../backend/services/llm/rate_limiter.py) enforces RPM/TPM/concurrency limits via Redis or local window state. | `test_phase8_llm_gateway.py` concurrent reservation & budget exceedance tests. |

---

## 2. Static SAST Scan (Bandit)

- Command: `python -m bandit -r backend/api backend/core backend/worker backend/services -ll -q`
- Result: **Exit `0`** — **0 Medium or High severity findings** across all production packages (`api`, `core`, `worker`, `services`).
- Note: Scanning legacy `backend/agents/deployment_agent.py` outside CI's production target packages still flags pre-existing `[B310:blacklist]` (`urllib.request.urlopen` at line 132), which was intentionally left untouched out of Phases 7–10 scope.

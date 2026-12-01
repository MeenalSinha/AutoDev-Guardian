# Hardcoding & Configuration Audit — Phases 7–10

**Scope:** All new and modified runtime modules introduced across Phases 7, 8, 9, and 10 (`backend/services/repo_intelligence/`, `backend/services/llm/`, `backend/services/discovery_service.py`, `backend/services/novelty_verifier.py`, `backend/services/spec_generator.py`, `backend/services/spec_linter.py`, `backend/worker/stage_handlers_phase7_10.py`, `backend/api/forge_routes.py`, `backend/core/mistral_client.py`, `backend/core/vector_db.py`).

---

## 1. Automated Static Pattern Scan Result

Command executed against runtime packages (`backend/services`, `backend/worker`, `backend/api`):

```python
pat = re.compile(
    r"api\.openai\.com|api\.anthropic\.com|generativelanguage|"
    r"sk-[A-Za-z0-9]{10,}|ghp_[A-Za-z0-9]+|cf19179e8e2fd54c601378cec9e0d21bb12b6fb1"
)
```

**Final Scan Output:** **0 hits** across `backend/services/`, `backend/worker/`, and `backend/api/`.

*(During this audit, three default provider base URLs originally in `backend/services/llm/providers.py` were refactored out of service code into centralized Pydantic `Settings` fields `llm_openai_base_url`, `llm_anthropic_base_url`, and `llm_gemini_base_url` in [`config.py`](../../backend/core/config.py) with `resolve_llm_endpoint(...)`, ensuring every provider URL is operator-overridable via environment configuration.)*

---

## 2. Externalized Parameter Inventory

| Concern | Configuration Source | Location |
|---|---|---|
| Parser/chunking versions, file caps, BM25 `k1`/`b`, hybrid lexical/dense weights, ignored dirs, embedding provider/model/dimensions | `RTF_REPO_INTEL_*` fields on `Settings` | [`config.py`](../../backend/core/config.py) |
| Model pricing & token rates | External YAML catalog (`RTF_LLM_PRICING_PATH`) | [`llm_pricing.yaml`](../../config/llm_pricing.yaml) |
| Prompt instructions & versions | External YAML prompt templates (`RTF_LLM_PROMPTS_DIR`) | [`prompts/`](../../backend/services/llm/prompts/) |
| Provider endpoints, models, timeouts, retries, max tokens, cost caps, RPM/TPM/concurrency limits | `AI_*` & `LLM_*` fields on `Settings` | [`config.py`](../../backend/core/config.py) |
| Discovery oversampling, target task count (`ge=5`), 5 rubric weights, duplicate threshold, post-baseline commit window | `DISCOVERY_*` & `NOVELTY_*` fields on `Settings` | [`config.py`](../../backend/core/config.py) |
| Spec clarity threshold, repair cap, acceptance/edge-case minimums, max length, forbidden path markers | `SPEC_*` fields on `Settings` | [`config.py`](../../backend/core/config.py) |

---

## 3. Prohibited Fallback & Fabrication Checks

- **Zero fake embeddings:** When `REPO_INTEL_EMBEDDING_PROVIDER="none"`, retrieval uses pure lexical BM25 (`embedding_complete=False`) and never emits hash-based or random pseudo-vectors.
- **Zero silent demo/fallback LLM responses:** [`LLMGateway`](../../backend/services/llm/gateway.py) and [`GatewayAIProvider`](../../backend/core/mistral_client.py) raise typed errors (`LLMConfigurationError`, `LLMValidationError`, `LLMBudgetExceededError`, `LLMRateLimitError`, `LLMGatewayError`) rather than returning canned strings; `ai_provider="demo"` and `demo_mode=True` are blocked in `production`.
- **Zero fabricated cost/token accounting:** Missing provider usage fields are explicitly labeled `token_source="locally_estimated"` or `"unavailable"`, and unpriced models are recorded with `cost_status="unavailable"` and `estimated_cost_usd=None`.
- **Zero hardcoded target SHA:** All stage handlers resolve `commit_sha` dynamically from the persisted `RepositorySnapshot` created during Stages 1–3.

# Hardcoding Audit — Phases 7–10

**Search Scope:** `backend/services/`, `backend/worker/`, `backend/api/`, `backend/core/`.

---

## 1. Static Scan Findings & False Positives

Executed Python regex scan over all `.py` files in `backend/services`, `backend/worker`, `backend/api`, `backend/core`:

- **Actual Hardcoding Issues Found & Fixed Earlier:** 3 default provider base URLs in `services/llm/providers.py` were extracted to centralized `Settings` fields (`llm_openai_base_url`, `llm_anthropic_base_url`, `llm_gemini_base_url`) in [`config.py`](../../backend/core/config.py).
- **Legitimate Justified Constants / False Positives Remaining:**
  - `backend/core/config.py` lines 997, 1001, 1005: centralized Pydantic `Settings` default values for `LLM_OPENAI_BASE_URL`, `LLM_ANTHROPIC_BASE_URL`, `LLM_GEMINI_BASE_URL` (all overridable via env / `RTF_AI_ENDPOINT`).
  - `backend/core/mistral_client.py` lines 87, 142: deprecated legacy `OllamaAIProvider` / `HuggingFaceAIProvider` preserved strictly for Phase 1 backward compatibility (`test_phase1_foundation.py` `requests.post` patch test); all Phases 7–10 services invoke `LLMGateway` directly.
  - `backend/services/novelty_verifier.py` line 170 & `backend/services/repo_service.py` line 178: fixed-argv `shell=False` `git` subprocess invocations (`self.settings.git_executable`).
  - **0 hardcoded API keys, 0 hardcoded target commit SHAs, 0 hardcoded token prices, 0 synthetic embeddings, and 0 demo fallbacks** exist across Phases 7–10 services, workers, or APIs.

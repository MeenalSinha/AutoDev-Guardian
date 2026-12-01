# LLM Gateway Architecture (Phase 8)

## 1. Overview
The Phase 8 AI Gateway (`backend/services/llm/`) centralizes all model calls behind [`LLMGateway`](../../backend/services/llm/gateway.py) with explicit provider independence, structured Pydantic v2 validation + bounded repair, token/cost telemetry, per-job budget enforcement, distributed rate limiting, and prompt-injection isolation.

```
Caller (Discovery / Novelty / Spec / Embeddings / Legacy Agents)
        │
        ▼
  PromptRegistry + security.wrap_untrusted_content()
        │
        ▼
  BudgetGuard.reserve(job_id)  ◄── PostgreSQL SELECT FOR UPDATE + in-flight RLock
        │
        ▼
  DistributedRateLimiter (Redis RPM/TPM + semaphore; local fallback)
        │
        ▼
  Retry Loop (only retryable 429/5xx/timeouts; never silent provider fallback)
        │
        ▼
  ProviderAdapter (OpenAI | Anthropic | Gemini | Ollama | OpenAI-Compatible)
        │
        ▼
  Pydantic Validation + Bounded Repair ─(if exhausted)─► ArtifactStore ('llm_raw_output')
        │
        ▼
  LLMCallLogRepository.record_call() + BudgetGuard.release()
```

---

## 2. Core Design Guarantees
- **No Silent Fallback**: Misconfigured, unauthenticated, or failing providers fail fast with typed errors (`LLMConfigurationError`, `LLMAuthenticationError`, `LLMRateLimitError`, `LLMTimeoutError`, `LLMProviderUnavailableError`). The gateway never silently substitutes `DemoAIProvider` or another vendor.
- **No Hardcoding**: Provider URLs, models, API keys, retries, timeouts, concurrency/RPM/TPM limits, repair counts, prompt directory, and pricing tables are loaded exclusively from centralized [`Settings`](../../backend/core/config.py) and [`llm_pricing.yaml`](../../config/llm_pricing.yaml).
- **Phase 7 Integration**: [`GatewayEmbeddingClient`](../../backend/services/llm/gateway.py) plugs cleanly into Phase 7 `RepositoryIntelligenceService` and `RepoIntelligenceQuery` to power genuine semantic + BM25 hybrid retrieval.

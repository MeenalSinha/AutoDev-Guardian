# LLM Token Accounting, Pricing & Cost Control (Phase 8)

## 1. Honest Usage Attribution
Every [`LLMCallLog`](../../backend/core/models/entities.py) record separates measured provider counts from estimates using explicit enums (`LLM_TOKEN_SOURCES`, `LLM_COST_STATUSES`):
- `provider_reported`: Provider API returned exact token counts.
- `locally_estimated`: Computed deterministically when provider omitted usage metadata (never labeled `provider_reported`).
- `unavailable`: Call failed prior to response / quota rejected.

---

## 2. Configurable Pricing Catalog
Token pricing is externalized in [`config/llm_pricing.yaml`](../../config/llm_pricing.yaml) (configured via `Settings.llm_pricing_path`):
- Computes exact `estimated_cost_usd` (`cost_status='computed'`) when both provider/model rates and token counts are known.
- Custom or unlisted models explicitly record `cost_status='unavailable'` with `estimated_cost_usd=None` rather than guessing rates.

---

## 3. Concurrency-Safe Job Budget Guard
[`BudgetGuard`](../../backend/services/llm/accounting.py) prevents parallel workers from overshooting `Settings.ai_max_cost_usd_per_job`:
1. Before each call, `BudgetGuard.reserve()` locks the `GenerationJob` row (`SELECT ... FOR UPDATE`) and adds in-flight thread reservations to committed spend (`job.llm_cost_usd`).
2. If projected spend exceeds `ai_max_cost_usd_per_job`, `LLMBudgetExceededError` is raised **before** dispatching any HTTP call and logged (`status='budget_exceeded'`).
3. On completion, `LLMCallLogRepository.record_call()` atomically updates `GenerationJob.llm_tokens_in`, `llm_tokens_out`, and `llm_cost_usd` and `BudgetGuard.release()` frees the reservation.

Operators inspect per-job usage via `GET /api/jobs/{job_id}/llm-usage` under strict ownership checks.

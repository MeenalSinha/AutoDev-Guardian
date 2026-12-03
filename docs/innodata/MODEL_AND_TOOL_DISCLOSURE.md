# Model and Tool Disclosure

## 1. Runtime AI Gateway Configuration (`backend/services/llm/`)
- **LLM Gateway:** Provider-agnostic `LLMGateway` supporting configured Anthropic / OpenAI providers via environment variables (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`), with per-job token/cost accounting persisted in `LLMCallLog` and surfaced in `JOB_EVIDENCE.json` without fabricating unavailable telemetry.
- **Live Competition Run:** Not executed in this environment (`com.docker.service` Stopped, `.env` absent). No fabricated model call logs or token counts are claimed.

## 2. Engineering & Verification Tools Used
- **Benchmark Framework:** Harbor `0.25.0` CLI & Python SDK.
- **Security & Testing:** `bandit`, `pytest`, `vitest`, `@testing-library/react`, `npm audit`.
- **Frontend & Build:** Vite `5.4.21`, React `18.2.0`, React Router `6.21.3`, Nginx `1.25-alpine`.

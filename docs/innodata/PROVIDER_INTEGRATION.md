# Provider Integration Guide (Phase 8)

All provider adapters inherit from [`ProviderAdapter`](../../backend/services/llm/providers.py) and share a uniform HTTP client wrapper built on `httpx.Client` (supporting injected `httpx.BaseTransport` for recorded HTTP test fixtures without fake demo mocks).

| Provider | Chat Endpoint | Embeddings Endpoint | Credential Placement | Usage Field Mapping |
|---|---|---|---|---|
| `openai` | `POST /chat/completions` (`response_format=json_object` supported) | `POST /embeddings` | `Authorization: Bearer <key>` | `usage.prompt_tokens` / `completion_tokens` -> `provider_reported` |
| `anthropic` | `POST /messages` | Raises `LLMUnsupportedOperationError` honestly | `x-api-key` + `anthropic-version: 2023-06-01` | `usage.input_tokens` / `output_tokens` -> `provider_reported` |
| `gemini` | `POST /models/{model}:generateContent` (`responseMimeType=application/json`) | `POST /models/{model}:batchEmbedContents` | `x-goog-api-key` header (never query param) | `usageMetadata.promptTokenCount` / `candidatesTokenCount` -> `provider_reported` |
| `ollama` | `POST /api/chat` (`format=json`) | `POST /api/embed` | Optional (`endpoint` required) | `prompt_eval_count` / `eval_count` -> `provider_reported` else `locally_estimated` |
| `openai_compatible` | `POST /chat/completions` | `POST /embeddings` | Optional Bearer token (`endpoint` required) | OpenAI usage format -> `provider_reported` else `locally_estimated` |

Legacy [`core/mistral_client.py`](../../backend/core/mistral_client.py) now bridges `openai`, `anthropic`, `gemini`, and `openai_compatible` calls directly onto `LLMGateway` via `GatewayAIProvider`, while preserving explicit test-only `DemoAIProvider` isolation (blocked in `production`).

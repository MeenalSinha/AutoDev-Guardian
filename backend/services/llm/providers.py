"""Real HTTP adapters for OpenAI, Anthropic, Gemini, Ollama, and OpenAI-compatible endpoints."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Optional

import httpx

from services.llm.accounting import TokenSource, estimate_tokens_locally
from services.llm.errors import (
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMGatewayError,
    LLMProviderUnavailableError,
    LLMRateLimitError,
    LLMTimeoutError,
    LLMUnsupportedOperationError,
)
from services.llm.security import redact_payload


@dataclass
class ProviderChatResult:
    text: str
    model: str
    tokens_in: Optional[int]
    tokens_out: Optional[int]
    token_source: TokenSource
    finish_reason: Optional[str] = None
    raw_response: Optional[dict[str, Any]] = None


@dataclass
class ProviderEmbedResult:
    vectors: list[list[float]]
    model: str
    tokens_in: Optional[int]
    token_source: TokenSource
    dimensions: Optional[int] = None


def _parse_retry_after(resp: httpx.Response) -> Optional[float]:
    val = resp.headers.get("Retry-After")
    if not val:
        return None
    try:
        return max(0.0, float(val))
    except ValueError:
        return None


def _raise_for_http_status(
    resp: httpx.Response,
    *,
    provider: str,
    secrets_to_mask: list[Optional[str]],
) -> None:
    if resp.status_code < 400:
        return
    body_preview = redact_payload(resp.text[:400], secrets_to_mask)
    if resp.status_code in (401, 403):
        raise LLMAuthenticationError(
            f"{provider} authentication failed (HTTP {resp.status_code}).",
            status_code=resp.status_code,
        )
    if resp.status_code == 429:
        raise LLMRateLimitError(
            f"{provider} rate limit reached (HTTP 429): {body_preview}",
            status_code=429,
            retry_after_sec=_parse_retry_after(resp),
        )
    if resp.status_code >= 500:
        raise LLMProviderUnavailableError(
            f"{provider} upstream error (HTTP {resp.status_code}): {body_preview}",
            status_code=resp.status_code,
        )
    raise LLMGatewayError(
        f"{provider} request rejected (HTTP {resp.status_code}): {body_preview}",
        status_code=resp.status_code,
    )


class ProviderAdapter(ABC):
    """Unified provider adapter contract."""

    provider_name: str

    def __init__(
        self,
        *,
        model: Optional[str],
        endpoint: Optional[str],
        api_key: Optional[str],
        timeout_sec: float,
        max_response_bytes: int = 2_097_152,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        self.model = (model or "").strip()
        self.endpoint = (endpoint or "").strip().rstrip("/")
        self.api_key = api_key
        self.timeout_sec = float(timeout_sec)
        self.max_response_bytes = int(max_response_bytes)
        self._transport = transport

    def _client(self) -> httpx.Client:
        kwargs: dict[str, Any] = {"timeout": self.timeout_sec}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.Client(**kwargs)

    def _post_json(
        self,
        url: str,
        *,
        headers: dict[str, str],
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        secrets = [self.api_key]
        try:
            with self._client() as client:
                resp = client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            raise LLMTimeoutError(
                f"{self.provider_name} timed out after {self.timeout_sec}s."
            ) from exc
        except httpx.RequestError as exc:
            raise LLMProviderUnavailableError(
                f"{self.provider_name} network failure: {redact_payload(str(exc), secrets)}"
            ) from exc

        _raise_for_http_status(resp, provider=self.provider_name, secrets_to_mask=secrets)
        if len(resp.content) > self.max_response_bytes:
            raise LLMGatewayError(
                f"{self.provider_name} response exceeded max allowed size "
                f"({len(resp.content)} > {self.max_response_bytes} bytes)."
            )
        try:
            data = resp.json()
        except ValueError as exc:
            raise LLMGatewayError(
                f"{self.provider_name} returned non-JSON payload."
            ) from exc
        if not isinstance(data, dict):
            raise LLMGatewayError(f"{self.provider_name} returned unexpected JSON root type.")
        return data

    @abstractmethod
    def chat(
        self,
        *,
        system_prompt: str,
        user_message: str,
        max_tokens: int,
        temperature: float = 0.2,
        json_mode: bool = False,
    ) -> ProviderChatResult:
        raise NotImplementedError

    @abstractmethod
    def embed(self, *, texts: list[str], model: Optional[str] = None) -> ProviderEmbedResult:
        raise NotImplementedError


class OpenAIAdapter(ProviderAdapter):
    provider_name = "openai"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        if not self.api_key:
            raise LLMConfigurationError("AI_API_KEY is required when AI_PROVIDER='openai'.")
        if not self.model:
            raise LLMConfigurationError("AI_MODEL is required when AI_PROVIDER='openai'.")
        if not self.endpoint:
            raise LLMConfigurationError("OpenAI base endpoint is required (configure AI_ENDPOINT or LLM_OPENAI_BASE_URL).")

    def chat(
        self,
        *,
        system_prompt: str,
        user_message: str,
        max_tokens: int,
        temperature: float = 0.2,
        json_mode: bool = False,
    ) -> ProviderChatResult:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        data = self._post_json(f"{self.endpoint}/chat/completions", headers=headers, payload=payload)
        try:
            choice = data["choices"][0]
            content = choice["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMGatewayError(f"OpenAI malformed response: {exc}") from exc
        if not isinstance(content, str) or not content.strip():
            raise LLMGatewayError("OpenAI returned empty completion content.")

        usage = data.get("usage")
        if isinstance(usage, dict) and "prompt_tokens" in usage and "completion_tokens" in usage:
            tin = int(usage["prompt_tokens"])
            tout = int(usage["completion_tokens"])
            tsrc: TokenSource = "provider_reported"
        else:
            tin, _ = estimate_tokens_locally(f"{system_prompt}\n{user_message}", model=self.model)
            tout, _ = estimate_tokens_locally(content, model=self.model)
            tsrc = "locally_estimated"

        return ProviderChatResult(
            text=content,
            model=str(data.get("model") or self.model),
            tokens_in=tin,
            tokens_out=tout,
            token_source=tsrc,
            finish_reason=choice.get("finish_reason"),
            raw_response=data,
        )

    def embed(self, *, texts: list[str], model: Optional[str] = None) -> ProviderEmbedResult:
        emb_model = (model or self.model).strip()
        if not emb_model:
            raise LLMConfigurationError("Embedding model must be configured for OpenAI embeddings.")
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        data = self._post_json(
            f"{self.endpoint}/embeddings",
            headers=headers,
            payload={"model": emb_model, "input": texts},
        )
        items = sorted(data.get("data") or [], key=lambda x: int(x.get("index", 0)))
        vectors = [list(map(float, item["embedding"])) for item in items if "embedding" in item]
        if len(vectors) != len(texts):
            raise LLMGatewayError("OpenAI embeddings returned mismatched vector count.")
        usage = data.get("usage")
        if isinstance(usage, dict) and "prompt_tokens" in usage:
            tin = int(usage["prompt_tokens"])
            tsrc: TokenSource = "provider_reported"
        else:
            tin, _ = estimate_tokens_locally("\n".join(texts), model=emb_model)
            tsrc = "locally_estimated"
        dims = len(vectors[0]) if vectors and vectors[0] else None
        return ProviderEmbedResult(
            vectors=vectors,
            model=emb_model,
            tokens_in=tin,
            token_source=tsrc,
            dimensions=dims,
        )


class OpenAICompatibleAdapter(OpenAIAdapter):
    """Generic OpenAI-compatible API endpoint (vLLM, LM Studio, Groq, Together, etc.)."""

    provider_name = "openai_compatible"

    def __init__(self, **kwargs: Any) -> None:
        ProviderAdapter.__init__(self, **kwargs)
        if not self.endpoint:
            raise LLMConfigurationError(
                "AI_ENDPOINT is required when AI_PROVIDER='openai_compatible'."
            )
        if not self.model:
            raise LLMConfigurationError(
                "AI_MODEL is required when AI_PROVIDER='openai_compatible'."
            )
        # Keep endpoint base without trailing /chat/completions if supplied cleanly
        if self.endpoint.endswith("/chat/completions"):
            self.endpoint = self.endpoint[: -len("/chat/completions")]

    def chat(
        self,
        *,
        system_prompt: str,
        user_message: str,
        max_tokens: int,
        temperature: float = 0.2,
        json_mode: bool = False,
    ) -> ProviderChatResult:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        data = self._post_json(f"{self.endpoint}/chat/completions", headers=headers, payload=payload)
        try:
            choice = data["choices"][0]
            content = choice["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMGatewayError(f"OpenAI-compatible endpoint malformed response: {exc}") from exc
        if not isinstance(content, str) or not content.strip():
            raise LLMGatewayError("OpenAI-compatible endpoint returned empty completion.")
        usage = data.get("usage")
        if isinstance(usage, dict) and "prompt_tokens" in usage and "completion_tokens" in usage:
            tin = int(usage["prompt_tokens"])
            tout = int(usage["completion_tokens"])
            tsrc: TokenSource = "provider_reported"
        else:
            tin, _ = estimate_tokens_locally(f"{system_prompt}\n{user_message}", model=self.model)
            tout, _ = estimate_tokens_locally(content, model=self.model)
            tsrc = "locally_estimated"
        return ProviderChatResult(
            text=content,
            model=str(data.get("model") or self.model),
            tokens_in=tin,
            tokens_out=tout,
            token_source=tsrc,
            finish_reason=choice.get("finish_reason"),
            raw_response=data,
        )

    def embed(self, *, texts: list[str], model: Optional[str] = None) -> ProviderEmbedResult:
        emb_model = (model or self.model).strip()
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        data = self._post_json(
            f"{self.endpoint}/embeddings",
            headers=headers,
            payload={"model": emb_model, "input": texts},
        )
        items = sorted(data.get("data") or [], key=lambda x: int(x.get("index", 0)))
        vectors = [list(map(float, item["embedding"])) for item in items if "embedding" in item]
        if len(vectors) != len(texts):
            raise LLMGatewayError("OpenAI-compatible embeddings returned mismatched vector count.")
        usage = data.get("usage")
        if isinstance(usage, dict) and "prompt_tokens" in usage:
            tin = int(usage["prompt_tokens"])
            tsrc: TokenSource = "provider_reported"
        else:
            tin, _ = estimate_tokens_locally("\n".join(texts), model=emb_model)
            tsrc = "locally_estimated"
        dims = len(vectors[0]) if vectors and vectors[0] else None
        return ProviderEmbedResult(
            vectors=vectors,
            model=emb_model,
            tokens_in=tin,
            token_source=tsrc,
            dimensions=dims,
        )


class AnthropicAdapter(ProviderAdapter):
    provider_name = "anthropic"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        if not self.api_key:
            raise LLMConfigurationError("AI_API_KEY is required when AI_PROVIDER='anthropic'.")
        if not self.model:
            raise LLMConfigurationError("AI_MODEL is required when AI_PROVIDER='anthropic'.")
        if not self.endpoint:
            raise LLMConfigurationError("Anthropic base endpoint is required (configure AI_ENDPOINT or LLM_ANTHROPIC_BASE_URL).")

    def chat(
        self,
        *,
        system_prompt: str,
        user_message: str,
        max_tokens: int,
        temperature: float = 0.2,
        json_mode: bool = False,
    ) -> ProviderChatResult:
        payload = {
            "model": self.model,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_message}],
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        headers = {
            "x-api-key": str(self.api_key),
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        data = self._post_json(f"{self.endpoint}/messages", headers=headers, payload=payload)
        blocks = data.get("content")
        if not isinstance(blocks, list) or not blocks:
            raise LLMGatewayError("Anthropic returned empty content blocks.")
        text = "".join(
            str(b.get("text", ""))
            for b in blocks
            if isinstance(b, dict) and b.get("type") == "text"
        ).strip()
        if not text:
            raise LLMGatewayError("Anthropic returned empty text response.")
        usage = data.get("usage")
        if isinstance(usage, dict) and "input_tokens" in usage and "output_tokens" in usage:
            tin = int(usage["input_tokens"])
            tout = int(usage["output_tokens"])
            tsrc: TokenSource = "provider_reported"
        else:
            tin, _ = estimate_tokens_locally(f"{system_prompt}\n{user_message}", model=self.model)
            tout, _ = estimate_tokens_locally(text, model=self.model)
            tsrc = "locally_estimated"
        return ProviderChatResult(
            text=text,
            model=str(data.get("model") or self.model),
            tokens_in=tin,
            tokens_out=tout,
            token_source=tsrc,
            finish_reason=data.get("stop_reason"),
            raw_response=data,
        )

    def embed(self, *, texts: list[str], model: Optional[str] = None) -> ProviderEmbedResult:
        raise LLMUnsupportedOperationError(
            "Anthropic Messages API does not provide a native embeddings endpoint."
        )


class GeminiAdapter(ProviderAdapter):
    provider_name = "gemini"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        if not self.api_key:
            raise LLMConfigurationError("AI_API_KEY is required when AI_PROVIDER='gemini'.")
        if not self.model:
            raise LLMConfigurationError("AI_MODEL is required when AI_PROVIDER='gemini'.")
        if not self.endpoint:
            raise LLMConfigurationError("Gemini base endpoint is required (configure AI_ENDPOINT or LLM_GEMINI_BASE_URL).")

    def chat(
        self,
        *,
        system_prompt: str,
        user_message: str,
        max_tokens: int,
        temperature: float = 0.2,
        json_mode: bool = False,
    ) -> ProviderChatResult:
        gen_cfg: dict[str, Any] = {
            "maxOutputTokens": max_tokens,
            "temperature": temperature,
        }
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_message}]}],
            "generationConfig": gen_cfg,
        }
        # Pass credential strictly in header, never query string URL
        headers = {
            "x-goog-api-key": str(self.api_key),
            "Content-Type": "application/json",
        }
        data = self._post_json(
            f"{self.endpoint}/models/{self.model}:generateContent",
            headers=headers,
            payload=payload,
        )
        try:
            cand = data["candidates"][0]
            parts = cand["content"]["parts"]
            text = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict)).strip()
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMGatewayError(f"Gemini malformed response: {exc}") from exc
        if not text:
            raise LLMGatewayError("Gemini returned empty candidate text.")

        usage = data.get("usageMetadata")
        if (
            isinstance(usage, dict)
            and "promptTokenCount" in usage
            and "candidatesTokenCount" in usage
        ):
            tin = int(usage["promptTokenCount"])
            tout = int(usage["candidatesTokenCount"])
            tsrc: TokenSource = "provider_reported"
        else:
            tin, _ = estimate_tokens_locally(f"{system_prompt}\n{user_message}", model=self.model)
            tout, _ = estimate_tokens_locally(text, model=self.model)
            tsrc = "locally_estimated"

        return ProviderChatResult(
            text=text,
            model=self.model,
            tokens_in=tin,
            tokens_out=tout,
            token_source=tsrc,
            finish_reason=cand.get("finishReason"),
            raw_response=data,
        )

    def embed(self, *, texts: list[str], model: Optional[str] = None) -> ProviderEmbedResult:
        emb_model = (model or self.model).strip()
        headers = {
            "x-goog-api-key": str(self.api_key),
            "Content-Type": "application/json",
        }
        model_resource = emb_model if emb_model.startswith("models/") else f"models/{emb_model}"
        reqs = [
            {
                "model": model_resource,
                "content": {"parts": [{"text": txt}]},
            }
            for txt in texts
        ]
        data = self._post_json(
            f"{self.endpoint}/{model_resource}:batchEmbedContents",
            headers=headers,
            payload={"requests": reqs},
        )
        embs = data.get("embeddings") or []
        vectors = [list(map(float, e["values"])) for e in embs if isinstance(e, dict) and "values" in e]
        if len(vectors) != len(texts):
            raise LLMGatewayError("Gemini batchEmbedContents returned mismatched vector count.")
        tin, _ = estimate_tokens_locally("\n".join(texts), model=emb_model)
        dims = len(vectors[0]) if vectors and vectors[0] else None
        return ProviderEmbedResult(
            vectors=vectors,
            model=emb_model,
            tokens_in=tin,
            token_source="locally_estimated",
            dimensions=dims,
        )


class OllamaAdapter(ProviderAdapter):
    provider_name = "ollama"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        if not self.endpoint:
            raise LLMConfigurationError("AI_ENDPOINT is required when AI_PROVIDER='ollama'.")
        if not self.model:
            raise LLMConfigurationError("AI_MODEL is required when AI_PROVIDER='ollama'.")

    def chat(
        self,
        *,
        system_prompt: str,
        user_message: str,
        max_tokens: int,
        temperature: float = 0.2,
        json_mode: bool = False,
    ) -> ProviderChatResult:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            "stream": False,
            "options": {"num_predict": max_tokens, "temperature": temperature},
        }
        if json_mode:
            payload["format"] = "json"
        headers = {"Content-Type": "application/json"}
        data = self._post_json(f"{self.endpoint}/api/chat", headers=headers, payload=payload)
        try:
            content = data["message"]["content"]
        except (KeyError, TypeError) as exc:
            raise LLMGatewayError(f"Ollama malformed chat response: {exc}") from exc
        if not isinstance(content, str) or not content.strip():
            raise LLMGatewayError("Ollama returned empty completion.")

        if "prompt_eval_count" in data and "eval_count" in data:
            tin = int(data["prompt_eval_count"])
            tout = int(data["eval_count"])
            tsrc: TokenSource = "provider_reported"
        else:
            tin, _ = estimate_tokens_locally(f"{system_prompt}\n{user_message}", model=self.model)
            tout, _ = estimate_tokens_locally(content, model=self.model)
            tsrc = "locally_estimated"
        return ProviderChatResult(
            text=content,
            model=str(data.get("model") or self.model),
            tokens_in=tin,
            tokens_out=tout,
            token_source=tsrc,
            finish_reason=data.get("done_reason"),
            raw_response=data,
        )

    def embed(self, *, texts: list[str], model: Optional[str] = None) -> ProviderEmbedResult:
        emb_model = (model or self.model).strip()
        data = self._post_json(
            f"{self.endpoint}/api/embed",
            headers={"Content-Type": "application/json"},
            payload={"model": emb_model, "input": texts},
        )
        vecs = data.get("embeddings") or []
        vectors = [list(map(float, v)) for v in vecs]
        if len(vectors) != len(texts):
            raise LLMGatewayError("Ollama /api/embed returned mismatched vector count.")
        tin = int(data["prompt_eval_count"]) if "prompt_eval_count" in data else None
        if tin is not None:
            tsrc: TokenSource = "provider_reported"
        else:
            tin, _ = estimate_tokens_locally("\n".join(texts), model=emb_model)
            tsrc = "locally_estimated"
        dims = len(vectors[0]) if vectors and vectors[0] else None
        return ProviderEmbedResult(
            vectors=vectors,
            model=emb_model,
            tokens_in=tin,
            token_source=tsrc,
            dimensions=dims,
        )


def build_provider_adapter(
    *,
    provider: str,
    model: Optional[str],
    endpoint: Optional[str],
    api_key: Optional[str],
    timeout_sec: float,
    max_response_bytes: int = 2_097_152,
    transport: Optional[httpx.BaseTransport] = None,
) -> ProviderAdapter:
    name = (provider or "").lower().strip()
    common = dict(
        model=model,
        endpoint=endpoint,
        api_key=api_key,
        timeout_sec=timeout_sec,
        max_response_bytes=max_response_bytes,
        transport=transport,
    )
    if name == "openai":
        return OpenAIAdapter(**common)
    if name == "anthropic":
        return AnthropicAdapter(**common)
    if name == "gemini":
        return GeminiAdapter(**common)
    if name == "ollama":
        return OllamaAdapter(**common)
    if name == "openai_compatible":
        return OpenAICompatibleAdapter(**common)
    raise LLMConfigurationError(
        f"Unsupported LLM provider '{provider}'. Supported real providers: "
        "openai, anthropic, gemini, ollama, openai_compatible."
    )

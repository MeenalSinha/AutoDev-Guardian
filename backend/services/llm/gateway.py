"""Provider-Independent AI Gateway (Phase 8)."""
from __future__ import annotations

import json
import random
import re
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional, Type, TypeVar

import httpx
from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from core.artifacts import ArtifactStore
from core.config import Settings, get_settings
from core.repositories import LLMCallLogRepository
from services.llm.accounting import (
    BudgetGuard,
    CostStatus,
    PricingCatalog,
    TokenSource,
    estimate_tokens_locally,
)
from services.llm.errors import (
    LLMBudgetExceededError,
    LLMConfigurationError,
    LLMGatewayError,
    LLMRateLimitError,
    LLMValidationError,
)
from services.llm.prompts import PromptRegistry
from services.llm.providers import ProviderAdapter, build_provider_adapter
from services.llm.rate_limiter import DistributedRateLimiter
from services.llm.security import redact_payload
from services.repo_intelligence.retrieval import EmbeddingClient

TModel = TypeVar("TModel", bound=BaseModel)

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def _extract_json_text(raw: str) -> str:
    stripped = raw.strip()
    if stripped.startswith(("{", "[")):
        try:
            json.loads(stripped)
            return stripped
        except ValueError:
            pass
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 3 and lines[-1].strip().startswith("```"):
            inner = "\n".join(lines[1:-1]).strip()
            if inner:
                return inner
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start = stripped.find(open_ch)
        end = stripped.rfind(close_ch)
        if start != -1 and end != -1 and end > start:
            candidate = stripped[start : end + 1]
            try:
                json.loads(candidate)
                return candidate
            except ValueError:
                pass
    m = _JSON_FENCE_RE.search(stripped)
    if m:
        return m.group(1).strip()
    return stripped


@dataclass
class LLMResult:
    text: str
    provider: str
    model: str
    tokens_in: Optional[int]
    tokens_out: Optional[int]
    token_source: TokenSource
    estimated_cost_usd: Optional[float]
    cost_status: CostStatus
    latency_ms: float
    prompt_id: Optional[str] = None
    prompt_version: Optional[str] = None
    repair_attempts: int = 0
    parsed: Optional[BaseModel] = None


class LLMGateway:
    """
    Central gateway enforcing provider abstraction, rate limiting, retries,
    Pydantic schema validation + bounded repair, token/cost tracking, and budget caps.
    """

    def __init__(
        self,
        settings: Optional[Settings] = None,
        *,
        transport: Optional[httpx.BaseTransport] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        rate_limiter: Optional[DistributedRateLimiter] = None,
        pricing: Optional[PricingCatalog] = None,
        budget_guard: Optional[BudgetGuard] = None,
        prompt_registry: Optional[PromptRegistry] = None,
    ) -> None:
        self.settings = settings or get_settings()
        if self.settings.app_env == "production" and (
            self.settings.demo_mode or self.settings.ai_provider == "demo"
        ):
            raise LLMConfigurationError("Demo mode and demo AI provider are forbidden in production.")
        if self.settings.ai_provider in ("none", "demo"):
            raise LLMConfigurationError(
                f"LLMGateway requires a real configured AI provider (current: '{self.settings.ai_provider}')."
            )

        self._api_key = self.settings.get_ai_api_key()
        resolved_endpoint = self.settings.resolve_llm_endpoint(self.settings.ai_provider)
        self.adapter: ProviderAdapter = build_provider_adapter(
            provider=self.settings.ai_provider,
            model=self.settings.ai_model,
            endpoint=resolved_endpoint,
            api_key=self._api_key,
            timeout_sec=self.settings.ai_timeout_sec,
            max_response_bytes=self.settings.llm_max_response_bytes,
            transport=transport,
        )
        self._sleep = sleep_fn
        self.pricing = pricing or PricingCatalog(self.settings.llm_pricing_path)
        self.prompts = prompt_registry or PromptRegistry(self.settings.llm_prompts_dir)
        self.budget_guard = budget_guard or BudgetGuard(
            pricing=self.pricing,
            max_cost_usd_per_job=self.settings.ai_max_cost_usd_per_job,
        )
        self.rate_limiter = rate_limiter or DistributedRateLimiter(
            max_concurrent=self.settings.llm_max_concurrent_calls,
            rpm=self.settings.llm_rate_limit_rpm,
            tpm=self.settings.llm_rate_limit_tpm,
            redis_url=self.settings.get_redis_url() if hasattr(self.settings, "get_redis_url") else None,
        )

    def _compute_backoff(self, attempt: int, retry_after: Optional[float] = None) -> float:
        base = float(self.settings.llm_retry_base_delay_sec)
        cap = float(self.settings.llm_retry_max_delay_sec)
        jitter = random.uniform(0.0, max(0.01, base * 0.25))  # nosec B311 - retry jitter only
        delay = min(cap, (base * (2**attempt)) + jitter)
        if retry_after is not None:
            delay = min(cap, max(delay, retry_after))
        return delay

    def _record_raw_failure_artifact(
        self,
        *,
        db: Optional[Session],
        owner_id: Optional[str],
        project_id: Optional[str],
        job_id: Optional[str],
        stage_name: Optional[str],
        raw_text: str,
        reason: str,
    ) -> Optional[str]:
        if db is None or not owner_id:
            return None
        safe_payload = json.dumps(
            {
                "stage_name": stage_name,
                "provider": self.adapter.provider_name,
                "model": self.adapter.model,
                "reason": redact_payload(reason, [self._api_key]),
                "raw_output": redact_payload(raw_text, [self._api_key]),
            },
            indent=2,
        ).encode("utf-8")
        try:
            art = ArtifactStore.from_settings(self.settings).store_bytes(
                db,
                owner_id=owner_id,
                artifact_type="llm_raw_output",
                logical_name=f"llm_failed_{stage_name or 'call'}.json",
                data=safe_payload,
                media_type="application/json",
                project_id=project_id,
                job_id=job_id,
            )
            return str(art.id)
        except Exception:
            return None

    def _log_ledger(
        self,
        *,
        db: Optional[Session],
        job_id: Optional[str],
        project_id: Optional[str],
        stage_name: Optional[str],
        operation: str,
        prompt_id: Optional[str],
        prompt_version: Optional[str],
        status: str,
        tokens_in: Optional[int],
        tokens_out: Optional[int],
        token_source: TokenSource,
        cost_usd: Optional[float],
        cost_status: CostStatus,
        latency_ms: float,
        repair_attempts: int = 0,
        error_classification: Optional[str] = None,
        raw_payload_artifact_id: Optional[str] = None,
    ) -> None:
        if db is None:
            return
        LLMCallLogRepository.record_call(
            db,
            job_id=job_id,
            project_id=project_id,
            stage_name=stage_name,
            provider=self.adapter.provider_name,
            model=self.adapter.model,
            operation=operation,
            prompt_id=prompt_id,
            prompt_version=prompt_version,
            status=status,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            token_source=token_source,
            estimated_cost_usd=cost_usd,
            cost_status=cost_status,
            latency_ms=round(latency_ms, 3),
            repair_attempts=repair_attempts,
            error_classification=error_classification,
            raw_payload_artifact_id=raw_payload_artifact_id,
        )

    def _call_with_retries(self, fn: Callable[[], Any], *, est_tokens: int) -> Any:
        max_retries = int(self.settings.ai_max_retries)
        attempt = 0
        while True:
            try:
                self.rate_limiter.acquire_quota(
                    provider=self.adapter.provider_name,
                    estimated_tokens=est_tokens,
                )
                with self.rate_limiter.concurrency_slot():
                    return fn()
            except LLMGatewayError as exc:
                if not exc.retryable or attempt >= max_retries:
                    raise
                retry_after = exc.retry_after_sec if isinstance(exc, LLMRateLimitError) else None
                delay = self._compute_backoff(attempt, retry_after=retry_after)
                self._sleep(delay)
                attempt += 1

    def generate_text(
        self,
        *,
        system_prompt: str,
        user_message: str,
        max_tokens: Optional[int] = None,
        temperature: float = 0.2,
        json_mode: bool = False,
        prompt_id: Optional[str] = None,
        prompt_version: Optional[str] = None,
        db: Optional[Session] = None,
        job_id: Optional[str] = None,
        project_id: Optional[str] = None,
        stage_name: Optional[str] = None,
        operation: str = "chat",
    ) -> LLMResult:
        eff_max_tokens = int(max_tokens or self.settings.ai_max_tokens)
        est_in, _ = estimate_tokens_locally(f"{system_prompt}\n{user_message}", model=self.adapter.model)
        est_total = (est_in or 1) + eff_max_tokens

        try:
            reserved = self.budget_guard.reserve(
                job_id=job_id,
                provider=self.adapter.provider_name,
                model=self.adapter.model,
                prompt_text=f"{system_prompt}\n{user_message}",
                max_tokens=eff_max_tokens,
                db=db,
            )
        except LLMBudgetExceededError:
            self._log_ledger(
                db=db,
                job_id=job_id,
                project_id=project_id,
                stage_name=stage_name,
                operation=operation,
                prompt_id=prompt_id,
                prompt_version=prompt_version,
                status="budget_exceeded",
                tokens_in=None,
                tokens_out=None,
                token_source="unavailable",
                cost_usd=None,
                cost_status="unavailable",
                latency_ms=0.0,
                error_classification="BUDGET_EXCEEDED",
            )
            raise

        t0 = time.monotonic()
        actual_cost: Optional[float] = None
        try:
            chat_res = self._call_with_retries(
                lambda: self.adapter.chat(
                    system_prompt=system_prompt,
                    user_message=user_message,
                    max_tokens=eff_max_tokens,
                    temperature=temperature,
                    json_mode=json_mode,
                ),
                est_tokens=est_total,
            )
            latency_ms = (time.monotonic() - t0) * 1000.0
            cost_usd, cost_status = self.pricing.compute_cost(
                provider=self.adapter.provider_name,
                model=chat_res.model,
                tokens_in=chat_res.tokens_in,
                tokens_out=chat_res.tokens_out,
            )
            actual_cost = cost_usd
            self._log_ledger(
                db=db,
                job_id=job_id,
                project_id=project_id,
                stage_name=stage_name,
                operation=operation,
                prompt_id=prompt_id,
                prompt_version=prompt_version,
                status="success",
                tokens_in=chat_res.tokens_in,
                tokens_out=chat_res.tokens_out,
                token_source=chat_res.token_source,
                cost_usd=cost_usd,
                cost_status=cost_status,
                latency_ms=latency_ms,
            )
            return LLMResult(
                text=chat_res.text,
                provider=self.adapter.provider_name,
                model=chat_res.model,
                tokens_in=chat_res.tokens_in,
                tokens_out=chat_res.tokens_out,
                token_source=chat_res.token_source,
                estimated_cost_usd=cost_usd,
                cost_status=cost_status,
                latency_ms=round(latency_ms, 3),
                prompt_id=prompt_id,
                prompt_version=prompt_version,
            )
        except LLMRateLimitError as exc:
            latency_ms = (time.monotonic() - t0) * 1000.0
            self._log_ledger(
                db=db,
                job_id=job_id,
                project_id=project_id,
                stage_name=stage_name,
                operation=operation,
                prompt_id=prompt_id,
                prompt_version=prompt_version,
                status="rate_limited",
                tokens_in=None,
                tokens_out=None,
                token_source="unavailable",
                cost_usd=None,
                cost_status="unavailable",
                latency_ms=latency_ms,
                error_classification=exc.error_classification,
            )
            raise
        except LLMGatewayError as exc:
            latency_ms = (time.monotonic() - t0) * 1000.0
            self._log_ledger(
                db=db,
                job_id=job_id,
                project_id=project_id,
                stage_name=stage_name,
                operation=operation,
                prompt_id=prompt_id,
                prompt_version=prompt_version,
                status="failed",
                tokens_in=None,
                tokens_out=None,
                token_source="unavailable",
                cost_usd=None,
                cost_status="unavailable",
                latency_ms=latency_ms,
                error_classification=exc.error_classification,
            )
            raise
        finally:
            self.budget_guard.release(
                job_id=job_id,
                reserved_amt=reserved,
                actual_cost_usd=actual_cost,
                has_db=(db is not None),
            )

    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_message: str,
        response_model: Type[TModel],
        max_tokens: Optional[int] = None,
        temperature: float = 0.1,
        prompt_id: Optional[str] = None,
        prompt_version: Optional[str] = None,
        db: Optional[Session] = None,
        job_id: Optional[str] = None,
        project_id: Optional[str] = None,
        owner_id: Optional[str] = None,
        stage_name: Optional[str] = None,
    ) -> LLMResult:
        """
        Invoke LLM with Pydantic v2 structured output enforcement and bounded repair.
        """
        schema_json = json.dumps(response_model.model_json_schema(), indent=2)
        enriched_sys = (
            f"{system_prompt}\n\n"
            f"OUTPUT SCHEMA (return ONLY valid JSON matching this schema):\n{schema_json}"
        ).strip()

        max_repairs = int(self.settings.llm_max_repair_attempts)
        cur_user_msg = user_message
        total_tin = 0
        total_tout = 0
        total_cost = 0.0
        any_cost_computed = False
        token_src: TokenSource = "unavailable"
        last_raw = ""
        last_err = ""
        t0 = time.monotonic()

        for attempt in range(max_repairs + 1):
            res = self.generate_text(
                system_prompt=enriched_sys,
                user_message=cur_user_msg,
                max_tokens=max_tokens,
                temperature=temperature,
                json_mode=True,
                prompt_id=prompt_id,
                prompt_version=prompt_version,
                db=db,
                job_id=job_id,
                project_id=project_id,
                stage_name=stage_name,
                operation="structured",
            )
            last_raw = res.text
            if res.tokens_in:
                total_tin += res.tokens_in
            if res.tokens_out:
                total_tout += res.tokens_out
            if res.token_source != "unavailable":
                token_src = res.token_source
            if res.estimated_cost_usd is not None:
                total_cost += res.estimated_cost_usd
                any_cost_computed = True

            candidate_json = _extract_json_text(res.text)
            try:
                parsed_obj = response_model.model_validate_json(candidate_json)
                if attempt > 0:
                    self._log_ledger(
                        db=db,
                        job_id=job_id,
                        project_id=project_id,
                        stage_name=stage_name,
                        operation="structured",
                        prompt_id=prompt_id,
                        prompt_version=prompt_version,
                        status="repaired",
                        tokens_in=res.tokens_in,
                        tokens_out=res.tokens_out,
                        token_source=res.token_source,
                        cost_usd=res.estimated_cost_usd,
                        cost_status=res.cost_status,
                        latency_ms=(time.monotonic() - t0) * 1000.0,
                        repair_attempts=attempt,
                    )
                return LLMResult(
                    text=res.text,
                    provider=res.provider,
                    model=res.model,
                    tokens_in=total_tin if token_src != "unavailable" else None,
                    tokens_out=total_tout if token_src != "unavailable" else None,
                    token_source=token_src,
                    estimated_cost_usd=round(total_cost, 8) if any_cost_computed else None,
                    cost_status="computed" if any_cost_computed else "unavailable",
                    latency_ms=round((time.monotonic() - t0) * 1000.0, 3),
                    prompt_id=prompt_id,
                    prompt_version=prompt_version,
                    repair_attempts=attempt,
                    parsed=parsed_obj,
                )
            except (ValidationError, ValueError) as exc:
                last_err = str(exc)
                if attempt >= max_repairs:
                    break
                cur_user_msg = (
                    f"{user_message}\n\n"
                    f"PREVIOUS OUTPUT FAILED SCHEMA VALIDATION:\n{last_err[:800]}\n"
                    f"Fix all errors and return ONLY valid JSON matching the schema."
                )

        art_id = self._record_raw_failure_artifact(
            db=db,
            owner_id=owner_id,
            project_id=project_id,
            job_id=job_id,
            stage_name=stage_name,
            raw_text=last_raw,
            reason=last_err,
        )
        self._log_ledger(
            db=db,
            job_id=job_id,
            project_id=project_id,
            stage_name=stage_name,
            operation="structured",
            prompt_id=prompt_id,
            prompt_version=prompt_version,
            status="failed",
            tokens_in=total_tin if token_src != "unavailable" else None,
            tokens_out=total_tout if token_src != "unavailable" else None,
            token_source=token_src,
            cost_usd=round(total_cost, 8) if any_cost_computed else None,
            cost_status="computed" if any_cost_computed else "unavailable",
            latency_ms=(time.monotonic() - t0) * 1000.0,
            repair_attempts=max_repairs,
            error_classification="VALIDATION_ERROR",
            raw_payload_artifact_id=art_id,
        )
        raise LLMValidationError(
            f"Structured output validation failed after {max_repairs} repair attempt(s): {last_err[:300]}"
        )

    def embed_texts(
        self,
        texts: list[str],
        *,
        model: Optional[str] = None,
        db: Optional[Session] = None,
        job_id: Optional[str] = None,
        project_id: Optional[str] = None,
        stage_name: Optional[str] = None,
    ) -> list[list[float]]:
        if not texts:
            return []
        eff_model = model or self.settings.repo_intel_embedding_model or self.adapter.model
        est_in, _ = estimate_tokens_locally("\n".join(texts), model=eff_model)
        t0 = time.monotonic()
        emb_res = self._call_with_retries(
            lambda: self.adapter.embed(texts=texts, model=eff_model),
            est_tokens=est_in or len(texts),
        )
        latency_ms = (time.monotonic() - t0) * 1000.0
        cost_usd, cost_status = self.pricing.compute_cost(
            provider=self.adapter.provider_name,
            model=emb_res.model,
            tokens_in=emb_res.tokens_in,
            tokens_out=0,
        )
        self._log_ledger(
            db=db,
            job_id=job_id,
            project_id=project_id,
            stage_name=stage_name,
            operation="embedding",
            prompt_id=None,
            prompt_version=None,
            status="success",
            tokens_in=emb_res.tokens_in,
            tokens_out=0,
            token_source=emb_res.token_source,
            cost_usd=cost_usd,
            cost_status=cost_status,
            latency_ms=latency_ms,
        )
        return emb_res.vectors


class GatewayEmbeddingClient(EmbeddingClient):
    """Bridges Phase 8 LLMGateway embeddings into Phase 7 HybridRetriever/Indexer."""

    def __init__(
        self,
        gateway: LLMGateway,
        *,
        model: Optional[str] = None,
        batch_size: int = 32,
    ) -> None:
        eff_model = (
            model
            or gateway.settings.repo_intel_embedding_model
            or gateway.adapter.model
        )
        super().__init__(
            provider=gateway.adapter.provider_name,
            model=eff_model,
            batch_size=batch_size,
            embed_fn=lambda batch: gateway.embed_texts(batch, model=eff_model),
        )

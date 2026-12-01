"""Token accounting, configurable pricing catalog, and concurrency-safe job budget guard."""
from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Optional

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.models import GenerationJob
from services.llm.errors import LLMBudgetExceededError, LLMConfigurationError

TokenSource = Literal["provider_reported", "locally_estimated", "unavailable"]
CostStatus = Literal["computed", "unavailable"]


@dataclass(frozen=True)
class ModelPricing:
    provider: str
    model: str
    input_per_1m_usd: float
    output_per_1m_usd: float


class PricingCatalog:
    """Loads provider/model token pricing strictly from external YAML/JSON config."""

    def __init__(self, pricing_path: Path) -> None:
        self.pricing_path = Path(pricing_path)
        self._rates: dict[tuple[str, str], ModelPricing] = {}
        self.reload()

    def reload(self) -> None:
        self._rates.clear()
        if not self.pricing_path.is_file():
            raise LLMConfigurationError(
                f"LLM pricing catalog not found: {self.pricing_path}"
            )
        data = yaml.safe_load(self.pricing_path.read_text(encoding="utf-8")) or {}
        providers = data.get("providers") or {}
        for prov_name, models in providers.items():
            if not isinstance(models, dict):
                continue
            for model_name, spec in models.items():
                if not isinstance(spec, dict):
                    continue
                self._rates[(str(prov_name).lower(), str(model_name))] = ModelPricing(
                    provider=str(prov_name).lower(),
                    model=str(model_name),
                    input_per_1m_usd=float(spec.get("input_per_1m_usd", 0.0)),
                    output_per_1m_usd=float(spec.get("output_per_1m_usd", 0.0)),
                )

    def lookup(self, provider: str, model: str) -> Optional[ModelPricing]:
        prov = provider.lower()
        if (prov, model) in self._rates:
            return self._rates[(prov, model)]
        # Versioned alias suffix match or wildcard '*' (e.g. ollama local models)
        for (p, m), rate in self._rates.items():
            if p == prov and m != "*" and model.startswith(m):
                return rate
        return self._rates.get((prov, "*"))

    def compute_cost(
        self,
        *,
        provider: str,
        model: str,
        tokens_in: Optional[int],
        tokens_out: Optional[int],
    ) -> tuple[Optional[float], CostStatus]:
        rate = self.lookup(provider, model)
        if rate is None or tokens_in is None:
            return None, "unavailable"
        out_toks = tokens_out or 0
        cost = (tokens_in / 1_000_000.0) * rate.input_per_1m_usd + (
            out_toks / 1_000_000.0
        ) * rate.output_per_1m_usd
        return round(cost, 8), "computed"


def estimate_tokens_locally(text: str, *, model: Optional[str] = None) -> tuple[Optional[int], str]:
    """
    Estimate token count locally when provider omits usage metadata.
    Never labels estimates as provider-reported.
    """
    if not text:
        return 0, "empty"
    try:
        import tiktoken  # type: ignore[import-not-found]

        try:
            enc = tiktoken.encoding_for_model(model or "gpt-4o-mini")
        except Exception:
            enc = tiktoken.get_encoding("cl100k_base")
        return max(1, len(enc.encode(text))), "tiktoken"
    except Exception:
        return max(1, math.ceil(len(text) / 4)), "char_ratio_4"


class BudgetGuard:
    """
    Concurrency-safe per-job cost reservation and enforcement.

    Uses transactional row locking (`SELECT ... FOR UPDATE`) when backed by a DB Session
    and process-level threading locks + reservation map for pre-flight in-flight concurrency.
    """

    def __init__(self, *, pricing: PricingCatalog, max_cost_usd_per_job: float) -> None:
        self.pricing = pricing
        self.max_cost_usd_per_job = float(max_cost_usd_per_job)
        self._lock = threading.RLock()
        self._in_flight_reserved_usd: dict[str, float] = {}
        self._in_memory_spent_usd: dict[str, float] = {}

    def estimate_worst_case_cost(
        self,
        *,
        provider: str,
        model: str,
        prompt_text: str,
        max_tokens: int,
    ) -> float:
        est_in, _ = estimate_tokens_locally(prompt_text, model=model)
        cost, status = self.pricing.compute_cost(
            provider=provider,
            model=model,
            tokens_in=est_in or 0,
            tokens_out=max_tokens,
        )
        return float(cost or 0.0) if status == "computed" else 0.0

    def reserve(
        self,
        *,
        job_id: Optional[str],
        provider: str,
        model: str,
        prompt_text: str,
        max_tokens: int,
        db: Optional[Session] = None,
    ) -> float:
        """Reserve worst-case estimated cost for `job_id` or raise LLMBudgetExceededError."""
        if not job_id:
            return 0.0
        reserve_amt = self.estimate_worst_case_cost(
            provider=provider,
            model=model,
            prompt_text=prompt_text,
            max_tokens=max_tokens,
        )
        with self._lock:
            current_spent = self._in_memory_spent_usd.get(job_id, 0.0)
            if db is not None:
                job = db.scalar(
                    select(GenerationJob).where(GenerationJob.id == job_id).with_for_update()
                )
                if job is not None:
                    current_spent = float(job.llm_cost_usd or 0.0)
            in_flight = self._in_flight_reserved_usd.get(job_id, 0.0)
            projected = current_spent + in_flight + reserve_amt
            if current_spent + in_flight >= self.max_cost_usd_per_job or (
                reserve_amt > 0.0 and projected > self.max_cost_usd_per_job
            ):
                raise LLMBudgetExceededError(
                    f"Job '{job_id}' LLM cost budget exceeded "
                    f"(spent=${current_spent:.6f}, reserved=${in_flight:.6f}, "
                    f"requested=${reserve_amt:.6f}, limit=${self.max_cost_usd_per_job:.6f})."
                )
            self._in_flight_reserved_usd[job_id] = in_flight + reserve_amt
            return reserve_amt

    def release(
        self,
        *,
        job_id: Optional[str],
        reserved_amt: float,
        actual_cost_usd: Optional[float] = None,
        has_db: bool = False,
    ) -> None:
        if not job_id:
            return
        with self._lock:
            cur_res = self._in_flight_reserved_usd.get(job_id, 0.0)
            self._in_flight_reserved_usd[job_id] = max(0.0, cur_res - reserved_amt)
            if not has_db and actual_cost_usd:
                self._in_memory_spent_usd[job_id] = (
                    self._in_memory_spent_usd.get(job_id, 0.0) + float(actual_cost_usd)
                )

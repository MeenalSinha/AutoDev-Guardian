"""Transparent, configurable 7-dimension quality rubric for Phase 15."""
from __future__ import annotations

from typing import Any

from core.config import Settings
from services.quality.schemas import QualityDimensionScore


def normalized_rubric_weights(settings: Settings) -> dict[str, float]:
    raw = {
        "novelty": float(settings.quality_weight_novelty),
        "specification": float(settings.quality_weight_specification),
        "implementation": float(settings.quality_weight_implementation),
        "test_quality": float(settings.quality_weight_test_quality),
        "mutation": float(settings.quality_weight_mutation),
        "realism": float(settings.quality_weight_realism),
        "reproducibility": float(settings.quality_weight_reproducibility),
    }
    total = sum(raw.values())
    if total <= 0:
        raise ValueError("Sum of quality rubric weights must be > 0.")
    return {k: v / total for k, v in raw.items()}


def build_dimension_score(
    *,
    dimension: str,
    score: float,
    weight: float,
    evidence: dict[str, Any],
    reasoning: str,
    validation_status: str,
) -> QualityDimensionScore:
    clamped = max(0.0, min(1.0, float(score)))
    return QualityDimensionScore(
        dimension=dimension,
        score=clamped,
        max_score=1.0,
        weight=weight,
        weighted_contribution=clamped * weight,
        evidence=evidence,
        reasoning=reasoning,
        validation_status=validation_status,
    )

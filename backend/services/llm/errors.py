"""Typed exception taxonomy for the Provider-Independent AI Gateway (Phase 8)."""
from __future__ import annotations

from typing import Optional


class LLMGatewayError(RuntimeError):
    """Base error raised by LLMGateway operations."""

    error_classification: str = "PROVIDER_ERROR"
    retryable: bool = False

    def __init__(self, message: str, *, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class LLMConfigurationError(LLMGatewayError):
    error_classification = "CONFIGURATION_ERROR"
    retryable = False


class LLMAuthenticationError(LLMGatewayError):
    error_classification = "AUTHENTICATION_ERROR"
    retryable = False


class LLMRateLimitError(LLMGatewayError):
    error_classification = "RATE_LIMITED"
    retryable = True

    def __init__(
        self,
        message: str,
        *,
        status_code: Optional[int] = 429,
        retry_after_sec: Optional[float] = None,
    ) -> None:
        super().__init__(message, status_code=status_code)
        self.retry_after_sec = retry_after_sec


class LLMTimeoutError(LLMGatewayError):
    error_classification = "TIMEOUT"
    retryable = True


class LLMProviderUnavailableError(LLMGatewayError):
    error_classification = "PROVIDER_UNAVAILABLE"
    retryable = True


class LLMValidationError(LLMGatewayError):
    error_classification = "VALIDATION_ERROR"
    retryable = False


class LLMBudgetExceededError(LLMGatewayError):
    error_classification = "BUDGET_EXCEEDED"
    retryable = False


class LLMUnsupportedOperationError(LLMGatewayError):
    error_classification = "UNSUPPORTED_OPERATION"
    retryable = False

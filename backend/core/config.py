"""
Centralized, typed application configuration for RepoTask Forge.

Key design guarantees:
- Single validated Pydantic Settings lifecycle (`get_settings()`, `load_settings()`).
- Explicit `.env` file loading ONLY (never traverses parent directories).
- Process environment variables always take precedence over `.env` file values.
- Strict fail-fast validation in `production` (no insecure JWT/admin/SQLite/demo defaults).
- Secrets are wrapped in `SecretStr` and never printed in errors or summaries.
"""
from __future__ import annotations

import json
import os
import secrets
from collections.abc import Mapping
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal, Optional

from dotenv import dotenv_values
from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    EnvSettingsSource,
    NoDecode,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)
from pydantic_settings.sources.utils import parse_env_vars

from core.redaction import REDACTED, redact_string, redact_url_credentials

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BACKEND_DIR.parent
DEFAULT_LOCAL_ENV_FILE = BACKEND_DIR / ".env"
DEFAULT_REPO_ALLOWLIST_PATH = PROJECT_ROOT / "config" / "repositories.yaml"

EnvironmentProfile = Literal["development", "test", "production"]
LogFormat = Literal["console", "json"]
LogOutput = Literal["stdout", "stderr"]
RegistrationPolicy = Literal["open", "disabled", "admin_only"]
AIProviderName = Literal[
    "ollama",
    "huggingface",
    "openai",
    "anthropic",
    "gemini",
    "openai_compatible",
    "demo",
    "none",
]

_VALID_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
_WEAK_SECRET_SUBSTRINGS = (
    "change_me",
    "changeme",
    "placeholder",
    "example",
    "default",
    "adminpass",
    "test-secret",
    "dev-secret",
    "secret-key",
    "password",
    "123456",
)
_POSTGRES_SCHEMES = ("postgresql://", "postgresql+psycopg://", "postgresql+psycopg2://")


class ConfigurationError(ValueError):
    """Raised when configuration loading or validation fails."""


def resolve_explicit_env_file(env_file: Optional[Path | str] = None) -> Optional[Path]:
    """
    Resolve an explicit `.env` path without ever traversing parent directories.

    Precedence:
    1. Explicit `env_file` argument (must exist as a regular file).
    2. `RTF_ENV_FILE` process env var (must exist as a regular file).
    3. `BACKEND_DIR / ".env"` if and only if it already exists as a regular file.
    """
    explicit = env_file if env_file is not None else os.environ.get("RTF_ENV_FILE")
    if explicit is not None and str(explicit).strip() != "":
        candidate = Path(explicit)
        if not candidate.is_absolute():
            candidate = (BACKEND_DIR / candidate).resolve()
        else:
            candidate = candidate.resolve()
        if not candidate.is_file():
            raise ConfigurationError(
                f"Configured environment file does not exist: {candidate}"
            )
        return candidate

    if DEFAULT_LOCAL_ENV_FILE.is_file():
        return DEFAULT_LOCAL_ENV_FILE
    return None


def load_explicit_env_values(
    env_file: Optional[Path | str] = None,
) -> tuple[Optional[Path], dict[str, str]]:
    """
    Read key-value pairs from the resolved explicit `.env` file without mutating
    `os.environ` or walking parent directories.
    """
    resolved = resolve_explicit_env_file(env_file)
    if resolved is None:
        return None, {}
    try:
        raw_values = dotenv_values(resolved)
    except OSError as exc:
        raise ConfigurationError(
            f"Unable to read environment file {resolved}: {redact_string(str(exc))}"
        ) from exc
    cleaned = {
        str(k): str(v)
        for k, v in raw_values.items()
        if k is not None and v is not None
    }
    return resolved, cleaned


def _parse_csv_or_list(value: Any) -> list[str]:
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return []
        if stripped.startswith("[") and stripped.endswith("]"):
            import json

            parsed = json.loads(stripped)
            if isinstance(parsed, list):
                return [str(item).strip() for item in parsed if str(item).strip()]
        return [part.strip() for part in stripped.split(",") if part.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    raise ConfigurationError("Expected a comma-separated string or list of strings")


def _is_weak_secret(secret: str) -> bool:
    lowered = secret.strip().lower()
    if len(lowered) < 32:
        return True
    if any(frag in lowered for frag in _WEAK_SECRET_SUBSTRINGS):
        return True
    if len(set(lowered)) < 8:
        return True
    return False


_ENV_MAPPING_CTX: ContextVar[Optional[Mapping[str, Any]]] = ContextVar(
    "_ENV_MAPPING_CTX", default=None
)


def _serialize_env_override(value: Any) -> str:
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    if isinstance(value, (list, tuple, set)):
        return json.dumps(list(value))
    return str(value)


class _InMemoryEnvSettingsSource(EnvSettingsSource):
    """Pydantic settings source backed by an isolated in-memory mapping (never mutates os.environ)."""

    def __init__(
        self,
        settings_cls: type[BaseSettings],
        env_mapping: Mapping[str, Any],
    ) -> None:
        self._custom_mapping: dict[str, str | None] = {
            str(k): _serialize_env_override(v)
            for k, v in env_mapping.items()
            if v is not None
        }
        super().__init__(
            settings_cls,
            case_sensitive=settings_cls.model_config.get("case_sensitive"),
            env_prefix=settings_cls.model_config.get("env_prefix"),
            env_prefix_target=settings_cls.model_config.get("env_prefix_target"),
            env_nested_delimiter=settings_cls.model_config.get("env_nested_delimiter"),
            env_nested_max_split=settings_cls.model_config.get("env_nested_max_split"),
            env_ignore_empty=settings_cls.model_config.get("env_ignore_empty"),
            env_parse_none_str=settings_cls.model_config.get("env_parse_none_str"),
            env_parse_enums=settings_cls.model_config.get("env_parse_enums"),
        )

    def _load_env_vars(self) -> Mapping[str, str | None]:
        return parse_env_vars(
            self._custom_mapping,
            bool(self.case_sensitive),
            bool(self.env_ignore_empty),
            self.env_parse_none_str,
        )


class Settings(BaseSettings):
    """Validated, centralized application configuration."""

    model_config = SettingsConfigDict(
        extra="ignore",
        case_sensitive=False,
        env_file=None,
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        mapping = _ENV_MAPPING_CTX.get()
        if mapping is not None:
            return (
                init_settings,
                _InMemoryEnvSettingsSource(settings_cls, mapping),
                dotenv_settings,
                file_secret_settings,
            )
        return (init_settings, env_settings, dotenv_settings, file_secret_settings)

    # ── Application ───────────────────────────────────────────────────────────
    app_env: EnvironmentProfile = Field(
        default="development",
        validation_alias=AliasChoices("RTF_APP_ENV", "APP_ENV"),
    )
    app_name: str = Field(
        default="RepoTask Forge",
        validation_alias=AliasChoices("RTF_APP_NAME", "APP_NAME"),
        min_length=1,
        max_length=100,
    )
    app_version: str = Field(
        default="1.0.0",
        validation_alias=AliasChoices("RTF_APP_VERSION", "APP_VERSION"),
        min_length=1,
        max_length=32,
    )
    debug: bool = Field(
        default=False,
        validation_alias=AliasChoices("RTF_DEBUG", "DEBUG"),
    )
    host: str = Field(
        default="127.0.0.1",
        validation_alias=AliasChoices("RTF_HOST", "HOST"),
        min_length=1,
    )
    port: int = Field(
        default=8000,
        validation_alias=AliasChoices("RTF_PORT", "PORT"),
        ge=1,
        le=65535,
    )
    allowed_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000", "http://127.0.0.1:3000"],
        validation_alias=AliasChoices("RTF_ALLOWED_ORIGINS", "ALLOWED_ORIGINS"),
    )
    max_request_size_bytes: int = Field(
        default=10 * 1024 * 1024,
        validation_alias=AliasChoices("RTF_MAX_REQUEST_SIZE_BYTES", "MAX_REQUEST_SIZE_BYTES"),
        ge=1024,
        le=512 * 1024 * 1024,
    )

    # ── Security & Auth ───────────────────────────────────────────────────────
    jwt_secret_key: Optional[SecretStr] = Field(
        default=None,
        validation_alias=AliasChoices("RTF_JWT_SECRET_KEY", "JWT_SECRET_KEY"),
    )
    jwt_algorithm: Literal["HS256"] = "HS256"
    jwt_expire_minutes: int = Field(
        default=60,
        validation_alias=AliasChoices("RTF_JWT_EXPIRE_MINUTES", "JWT_EXPIRE_MINUTES"),
        ge=5,
        le=1440,
    )
    password_min_length: int = Field(
        default=8,
        validation_alias=AliasChoices("RTF_PASSWORD_MIN_LENGTH", "PASSWORD_MIN_LENGTH"),
        ge=8,
        le=128,
    )
    registration_policy: RegistrationPolicy = Field(
        default="open",
        validation_alias=AliasChoices("RTF_REGISTRATION_POLICY", "REGISTRATION_POLICY"),
    )
    bootstrap_admin_username: str = Field(
        default="admin",
        validation_alias=AliasChoices(
            "RTF_BOOTSTRAP_ADMIN_USERNAME", "BOOTSTRAP_ADMIN_USERNAME"
        ),
        min_length=3,
        max_length=32,
    )
    bootstrap_admin_email: str = Field(
        default="admin@repotask.local",
        validation_alias=AliasChoices(
            "RTF_BOOTSTRAP_ADMIN_EMAIL", "BOOTSTRAP_ADMIN_EMAIL"
        ),
        min_length=5,
        max_length=255,
    )
    bootstrap_admin_password: Optional[SecretStr] = Field(
        default=None,
        validation_alias=AliasChoices(
            "RTF_BOOTSTRAP_ADMIN_PASSWORD",
            "BOOTSTRAP_ADMIN_PASSWORD",
            "DEFAULT_ADMIN_PASSWORD",
        ),
    )
    session_cookie_secure: Optional[bool] = Field(
        default=None,
        validation_alias=AliasChoices(
            "RTF_SESSION_COOKIE_SECURE", "SESSION_COOKIE_SECURE"
        ),
    )

    # ── Database ──────────────────────────────────────────────────────────────
    database_url: Optional[SecretStr] = Field(
        default=None,
        validation_alias=AliasChoices("RTF_DATABASE_URL", "DATABASE_URL"),
    )
    db_pool_size: int = Field(
        default=10,
        validation_alias=AliasChoices("RTF_DB_POOL_SIZE", "DB_POOL_SIZE"),
        ge=1,
        le=100,
    )
    db_max_overflow: int = Field(
        default=20,
        validation_alias=AliasChoices("RTF_DB_MAX_OVERFLOW", "DB_MAX_OVERFLOW"),
        ge=0,
        le=200,
    )
    db_pool_timeout: int = Field(
        default=30,
        validation_alias=AliasChoices("RTF_DB_POOL_TIMEOUT", "DB_POOL_TIMEOUT"),
        ge=1,
        le=300,
    )
    db_pool_recycle: int = Field(
        default=1800,
        validation_alias=AliasChoices("RTF_DB_POOL_RECYCLE", "DB_POOL_RECYCLE"),
        ge=30,
        le=86400,
    )
    db_echo: bool = Field(
        default=False,
        validation_alias=AliasChoices("RTF_DB_ECHO", "DB_ECHO"),
    )

    # ── Storage & Workspace Isolation ─────────────────────────────────────────
    data_root: Path = Field(
        default=PROJECT_ROOT / "var",
        validation_alias=AliasChoices("RTF_DATA_ROOT", "DATA_ROOT"),
    )
    workspace_root: Optional[Path] = Field(
        default=None,
        validation_alias=AliasChoices("RTF_WORKSPACE_ROOT", "WORKSPACE_ROOT"),
    )
    artifact_storage_root: Optional[Path] = Field(
        default=None,
        validation_alias=AliasChoices(
            "RTF_ARTIFACT_STORAGE_ROOT",
            "RTF_ARTIFACT_STORAGE_DIR",
            "ARTIFACT_STORAGE_DIR",
        ),
    )
    temp_root: Optional[Path] = Field(
        default=None,
        validation_alias=AliasChoices("RTF_TEMP_ROOT", "TEMP_ROOT"),
    )
    max_artifact_size_bytes: int = Field(
        default=100 * 1024 * 1024,
        validation_alias=AliasChoices(
            "RTF_MAX_ARTIFACT_SIZE_BYTES", "MAX_ARTIFACT_SIZE_BYTES"
        ),
        ge=1024,
        le=2 * 1024 * 1024 * 1024,
    )

    # ── AI Provider ───────────────────────────────────────────────────────────
    ai_provider: AIProviderName = Field(
        default="ollama",
        validation_alias=AliasChoices("RTF_AI_PROVIDER", "RTF_LLM_PROVIDER", "AI_PROVIDER"),
    )
    ai_model: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("RTF_AI_MODEL", "RTF_LLM_MODEL", "AI_MODEL"),
    )
    ai_endpoint: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices(
            "RTF_AI_ENDPOINT", "RTF_LLM_BASE_URL", "AI_ENDPOINT", "OLLAMA_URL"
        ),
    )
    ai_api_key: Optional[SecretStr] = Field(
        default=None,
        validation_alias=AliasChoices(
            "RTF_AI_API_KEY", "RTF_LLM_API_KEY", "AI_API_KEY", "HF_API_KEY"
        ),
    )
    ai_timeout_sec: float = Field(
        default=120.0,
        validation_alias=AliasChoices(
            "RTF_AI_TIMEOUT_SEC", "RTF_LLM_TIMEOUT_SEC", "AI_TIMEOUT_SEC"
        ),
        ge=1.0,
        le=600.0,
    )
    ai_max_retries: int = Field(
        default=3,
        validation_alias=AliasChoices(
            "RTF_AI_MAX_RETRIES", "RTF_LLM_MAX_RETRIES", "AI_MAX_RETRIES"
        ),
        ge=0,
        le=10,
    )
    ai_max_tokens: int = Field(
        default=4096,
        validation_alias=AliasChoices("RTF_AI_MAX_TOKENS", "AI_MAX_TOKENS"),
        ge=64,
        le=131072,
    )
    ai_max_cost_usd_per_job: float = Field(
        default=10.0,
        validation_alias=AliasChoices(
            "RTF_AI_MAX_COST_USD_PER_JOB",
            "RTF_LLM_MAX_COST_USD_PER_JOB",
            "AI_MAX_COST_USD_PER_JOB",
        ),
        gt=0.0,
        le=1000.0,
    )
    demo_mode: bool = Field(
        default=False,
        validation_alias=AliasChoices("RTF_DEMO_MODE", "DEMO_MODE"),
    )

    # ── Repository Allowlist ──────────────────────────────────────────────────
    repo_allowlist_path: Path = Field(
        default=DEFAULT_REPO_ALLOWLIST_PATH,
        validation_alias=AliasChoices("RTF_REPO_CONFIG_PATH", "REPO_ALLOWLIST_PATH"),
    )
    default_repo_slug: str = Field(
        default="pallets/click",
        validation_alias=AliasChoices("RTF_DEFAULT_REPO_SLUG", "DEFAULT_REPO_SLUG"),
    )
    max_repo_size_mb: int = Field(
        default=500,
        validation_alias=AliasChoices("RTF_MAX_REPO_SIZE_MB", "MAX_REPO_SIZE_MB"),
        ge=10,
        le=10240,
    )
    allowed_git_operations: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "clone",
            "fetch",
            "checkout",
            "rev-parse",
            "status",
            "diff",
            "apply",
            "show",
            "remote",
            "fsck",
            "tag",
            "ls-files",
            "submodule",
            "archive",
            "log",
            "bundle",
        ],
        validation_alias=AliasChoices(
            "RTF_ALLOWED_GIT_OPERATIONS", "ALLOWED_GIT_OPERATIONS"
        ),
    )

    # ── Observability ─────────────────────────────────────────────────────────
    log_level: str = Field(
        default="INFO",
        validation_alias=AliasChoices("RTF_LOG_LEVEL", "LOG_LEVEL"),
    )
    log_format: Optional[LogFormat] = Field(
        default=None,
        validation_alias=AliasChoices("RTF_LOG_FORMAT", "LOG_FORMAT"),
    )
    request_id_header: str = Field(
        default="X-Request-ID",
        validation_alias=AliasChoices("RTF_REQUEST_ID_HEADER", "REQUEST_ID_HEADER"),
        min_length=1,
        max_length=64,
    )
    redact_secrets: bool = Field(
        default=True,
        validation_alias=AliasChoices("RTF_REDACT_SECRETS", "REDACT_SECRETS"),
    )
    log_output: LogOutput = Field(
        default="stdout",
        validation_alias=AliasChoices("RTF_LOG_OUTPUT", "LOG_OUTPUT"),
    )

    # ── Legacy GitLab Integration ─────────────────────────────────────────────
    gitlab_mock: bool = Field(
        default=False,
        validation_alias=AliasChoices("RTF_GITLAB_MOCK", "GITLAB_MOCK"),
    )
    gitlab_url: str = Field(
        default="https://gitlab.com",
        validation_alias=AliasChoices("RTF_GITLAB_URL", "GITLAB_URL"),
    )
    gitlab_token: Optional[SecretStr] = Field(
        default=None,
        validation_alias=AliasChoices("RTF_GITLAB_TOKEN", "GITLAB_TOKEN"),
    )
    gitlab_project_id: str = Field(
        default="",
        validation_alias=AliasChoices("RTF_GITLAB_PROJECT_ID", "GITLAB_PROJECT_ID"),
    )

    # ── Redis, Celery & Durable Orchestration (Phase 4) ───────────────────────
    redis_url: Optional[SecretStr] = Field(
        default=None,
        validation_alias=AliasChoices("RTF_REDIS_URL", "REDIS_URL"),
    )
    celery_broker_url: Optional[SecretStr] = Field(
        default=None,
        validation_alias=AliasChoices("RTF_CELERY_BROKER_URL", "CELERY_BROKER_URL"),
    )
    celery_result_backend: Optional[SecretStr] = Field(
        default=None,
        validation_alias=AliasChoices(
            "RTF_CELERY_RESULT_BACKEND", "CELERY_RESULT_BACKEND"
        ),
    )
    celery_default_queue: str = Field(
        default="repotask.jobs",
        validation_alias=AliasChoices(
            "RTF_CELERY_DEFAULT_QUEUE", "CELERY_DEFAULT_QUEUE"
        ),
        min_length=1,
        max_length=64,
    )
    celery_stage_queue: str = Field(
        default="repotask.stages",
        validation_alias=AliasChoices("RTF_CELERY_STAGE_QUEUE", "CELERY_STAGE_QUEUE"),
        min_length=1,
        max_length=64,
    )
    celery_worker_concurrency: int = Field(
        default=2,
        validation_alias=AliasChoices(
            "RTF_CELERY_WORKER_CONCURRENCY", "CELERY_WORKER_CONCURRENCY"
        ),
        ge=1,
        le=64,
    )
    celery_worker_prefetch_multiplier: int = Field(
        default=1,
        validation_alias=AliasChoices(
            "RTF_CELERY_PREFETCH_MULTIPLIER", "CELERY_PREFETCH_MULTIPLIER"
        ),
        ge=1,
        le=16,
    )
    celery_task_soft_time_limit_sec: int = Field(
        default=1800,
        validation_alias=AliasChoices(
            "RTF_CELERY_TASK_SOFT_TIME_LIMIT_SEC", "CELERY_TASK_SOFT_TIME_LIMIT_SEC"
        ),
        ge=30,
        le=86400,
    )
    celery_task_time_limit_sec: int = Field(
        default=2100,
        validation_alias=AliasChoices(
            "RTF_CELERY_TASK_TIME_LIMIT_SEC", "CELERY_TASK_TIME_LIMIT_SEC"
        ),
        ge=60,
        le=86400,
    )
    celery_visibility_timeout_sec: int = Field(
        default=3600,
        validation_alias=AliasChoices(
            "RTF_CELERY_VISIBILITY_TIMEOUT_SEC", "CELERY_VISIBILITY_TIMEOUT_SEC"
        ),
        ge=60,
        le=86400,
    )
    redis_socket_timeout_sec: float = Field(
        default=5.0,
        validation_alias=AliasChoices(
            "RTF_REDIS_SOCKET_TIMEOUT_SEC", "REDIS_SOCKET_TIMEOUT_SEC"
        ),
        ge=0.5,
        le=60.0,
    )
    redis_connect_timeout_sec: float = Field(
        default=5.0,
        validation_alias=AliasChoices(
            "RTF_REDIS_CONNECT_TIMEOUT_SEC", "REDIS_CONNECT_TIMEOUT_SEC"
        ),
        ge=0.5,
        le=60.0,
    )
    redis_cancel_key_prefix: str = Field(
        default="rtf:cancel:job:",
        validation_alias=AliasChoices(
            "RTF_REDIS_CANCEL_KEY_PREFIX", "REDIS_CANCEL_KEY_PREFIX"
        ),
        min_length=1,
        max_length=64,
    )
    redis_cancel_ttl_sec: int = Field(
        default=86400,
        validation_alias=AliasChoices(
            "RTF_REDIS_CANCEL_TTL_SEC", "REDIS_CANCEL_TTL_SEC"
        ),
        ge=60,
        le=604800,
    )
    job_lease_duration_sec: int = Field(
        default=300,
        validation_alias=AliasChoices(
            "RTF_JOB_LEASE_DURATION_SEC", "JOB_LEASE_DURATION_SEC"
        ),
        ge=10,
        le=7200,
    )
    stage_default_timeout_sec: int = Field(
        default=600,
        validation_alias=AliasChoices(
            "RTF_STAGE_DEFAULT_TIMEOUT_SEC", "STAGE_DEFAULT_TIMEOUT_SEC"
        ),
        ge=10,
        le=7200,
    )
    stage_max_retries: int = Field(
        default=2,
        validation_alias=AliasChoices("RTF_STAGE_MAX_RETRIES", "STAGE_MAX_RETRIES"),
        ge=0,
        le=10,
    )
    stage_retry_backoff_sec: float = Field(
        default=2.0,
        validation_alias=AliasChoices(
            "RTF_STAGE_RETRY_BACKOFF_SEC", "STAGE_RETRY_BACKOFF_SEC"
        ),
        ge=0.1,
        le=120.0,
    )
    outbox_max_publish_attempts: int = Field(
        default=5,
        validation_alias=AliasChoices(
            "RTF_OUTBOX_MAX_PUBLISH_ATTEMPTS", "OUTBOX_MAX_PUBLISH_ATTEMPTS"
        ),
        ge=1,
        le=50,
    )
    recovery_reconcile_interval_sec: int = Field(
        default=60,
        validation_alias=AliasChoices(
            "RTF_RECOVERY_RECONCILE_INTERVAL_SEC", "RECOVERY_RECONCILE_INTERVAL_SEC"
        ),
        ge=5,
        le=3600,
    )
    legacy_orchestrator_use_celery: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "RTF_LEGACY_USE_CELERY", "LEGACY_ORCHESTRATOR_USE_CELERY"
        ),
    )

    # ── Git Acquisition & Baseline Runner (Phase 5) ───────────────────────────
    repo_storage_root: Optional[Path] = Field(
        default=None,
        validation_alias=AliasChoices("RTF_REPO_STORAGE_ROOT", "REPO_STORAGE_ROOT"),
    )
    git_executable: str = Field(
        default="git",
        validation_alias=AliasChoices("RTF_GIT_EXECUTABLE", "GIT_EXECUTABLE"),
        min_length=1,
    )
    git_command_timeout_sec: int = Field(
        default=120,
        validation_alias=AliasChoices(
            "RTF_GIT_COMMAND_TIMEOUT_SEC", "GIT_COMMAND_TIMEOUT_SEC"
        ),
        ge=5,
        le=1800,
    )
    git_max_retries: int = Field(
        default=2,
        validation_alias=AliasChoices("RTF_GIT_MAX_RETRIES", "GIT_MAX_RETRIES"),
        ge=0,
        le=5,
    )
    baseline_timeout_sec: int = Field(
        default=600,
        validation_alias=AliasChoices("RTF_BASELINE_TIMEOUT_SEC", "BASELINE_TIMEOUT_SEC"),
        ge=30,
        le=3600,
    )
    allow_prerelease_baseline: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "RTF_ALLOW_PRERELEASE_BASELINE", "ALLOW_PRERELEASE_BASELINE"
        ),
    )

    # ── Isolated Docker Execution Runner (Phase 6) ────────────────────────────
    docker_executable: str = Field(
        default="docker",
        validation_alias=AliasChoices("RTF_DOCKER_EXECUTABLE", "DOCKER_EXECUTABLE"),
        min_length=1,
    )
    docker_endpoint: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("RTF_DOCKER_ENDPOINT", "DOCKER_HOST"),
    )
    runner_click_image: str = Field(
        default="repotask-forge/python-click-runner:3.12",
        validation_alias=AliasChoices("RTF_RUNNER_CLICK_IMAGE", "RUNNER_CLICK_IMAGE"),
        min_length=3,
    )
    runner_default_python_image: str = Field(
        default="python:3.12-slim",
        validation_alias=AliasChoices(
            "RTF_RUNNER_DEFAULT_PYTHON_IMAGE", "RUNNER_DEFAULT_PYTHON_IMAGE"
        ),
        min_length=3,
    )
    runner_uid: int = Field(
        default=10001,
        validation_alias=AliasChoices("RTF_RUNNER_UID", "RUNNER_UID"),
        ge=1,
        le=65534,
    )
    runner_gid: int = Field(
        default=10001,
        validation_alias=AliasChoices("RTF_RUNNER_GID", "RUNNER_GID"),
        ge=1,
        le=65534,
    )
    runner_cpu_limit: float = Field(
        default=2.0,
        validation_alias=AliasChoices("RTF_RUNNER_CPU_LIMIT", "RUNNER_CPU_LIMIT"),
        ge=0.25,
        le=16.0,
    )
    runner_memory_limit: str = Field(
        default="1g",
        validation_alias=AliasChoices("RTF_RUNNER_MEMORY_LIMIT", "RUNNER_MEMORY_LIMIT"),
        min_length=2,
        max_length=16,
    )
    runner_pids_limit: int = Field(
        default=128,
        validation_alias=AliasChoices("RTF_RUNNER_PIDS_LIMIT", "RUNNER_PIDS_LIMIT"),
        ge=16,
        le=4096,
    )
    runner_timeout_sec: int = Field(
        default=300,
        validation_alias=AliasChoices("RTF_RUNNER_TIMEOUT_SEC", "RUNNER_TIMEOUT_SEC"),
        ge=5,
        le=3600,
    )
    runner_network_mode: Literal["none"] = Field(
        default="none",
        validation_alias=AliasChoices("RTF_RUNNER_NETWORK_MODE", "RUNNER_NETWORK_MODE"),
    )
    runner_readonly_rootfs: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "RTF_RUNNER_READONLY_ROOTFS", "RUNNER_READONLY_ROOTFS"
        ),
    )
    runner_tmpfs_size: str = Field(
        default="128m",
        validation_alias=AliasChoices("RTF_RUNNER_TMPFS_SIZE", "RUNNER_TMPFS_SIZE"),
        min_length=2,
        max_length=16,
    )
    runner_max_output_bytes: int = Field(
        default=2 * 1024 * 1024,
        validation_alias=AliasChoices(
            "RTF_RUNNER_MAX_OUTPUT_BYTES", "RUNNER_MAX_OUTPUT_BYTES"
        ),
        ge=1024,
        le=50 * 1024 * 1024,
    )
    runner_container_workdir: str = Field(
        default="/workspace",
        validation_alias=AliasChoices(
            "RTF_RUNNER_CONTAINER_WORKDIR", "RUNNER_CONTAINER_WORKDIR"
        ),
        min_length=2,
    )
    runner_cleanup_interval_sec: int = Field(
        default=300,
        validation_alias=AliasChoices(
            "RTF_RUNNER_CLEANUP_INTERVAL_SEC", "RUNNER_CLEANUP_INTERVAL_SEC"
        ),
        ge=10,
        le=86400,
    )

    # ── Runtime Metadata (non-secret) ─────────────────────────────────────────
    loaded_env_file: Optional[Path] = None

    @field_validator("allowed_origins", "allowed_git_operations", mode="before")
    @classmethod
    def _validate_list_field(cls, v: Any) -> list[str]:
        return _parse_csv_or_list(v)

    @field_validator("log_level")
    @classmethod
    def _validate_log_level(cls, v: str) -> str:
        upper = v.strip().upper()
        if upper not in _VALID_LOG_LEVELS:
            raise ValueError(
                f"Invalid log_level '{v}'. Must be one of {sorted(_VALID_LOG_LEVELS)}."
            )
        return upper

    @field_validator(
        "jwt_secret_key",
        "bootstrap_admin_password",
        "database_url",
        "ai_api_key",
        "gitlab_token",
        "redis_url",
        "celery_broker_url",
        "celery_result_backend",
        mode="before",
    )
    @classmethod
    def _empty_string_to_none(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @model_validator(mode="after")
    def _validate_cross_field_and_environment(self) -> "Settings":
        # Derive storage roots cleanly from data_root if omitted
        resolved_data = self.data_root.expanduser().resolve(strict=False)
        self.data_root = resolved_data
        if self.workspace_root is None:
            self.workspace_root = (resolved_data / "workspaces").resolve(strict=False)
        else:
            self.workspace_root = self.workspace_root.expanduser().resolve(strict=False)

        if self.artifact_storage_root is None:
            self.artifact_storage_root = (resolved_data / "artifacts").resolve(strict=False)
        else:
            self.artifact_storage_root = self.artifact_storage_root.expanduser().resolve(strict=False)

        if self.temp_root is None:
            self.temp_root = (resolved_data / "tmp").resolve(strict=False)
        else:
            self.temp_root = self.temp_root.expanduser().resolve(strict=False)

        if self.repo_storage_root is None:
            self.repo_storage_root = (resolved_data / "repos").resolve(strict=False)
        else:
            self.repo_storage_root = self.repo_storage_root.expanduser().resolve(strict=False)

        # Reject root filesystem paths like "/" or "C:\\"
        for label, path in (
            ("data_root", self.data_root),
            ("workspace_root", self.workspace_root),
            ("artifact_storage_root", self.artifact_storage_root),
            ("temp_root", self.temp_root),
            ("repo_storage_root", self.repo_storage_root),
        ):
            if path == Path(path.anchor):
                raise ValueError(f"{label} cannot point to filesystem root '{path}'.")

        if self.celery_task_time_limit_sec < self.celery_task_soft_time_limit_sec:
            raise ValueError(
                "celery_task_time_limit_sec must be >= celery_task_soft_time_limit_sec."
            )

        self.repo_allowlist_path = self.repo_allowlist_path.expanduser().resolve(strict=False)

        # Derive environment-specific safe defaults for non-secret settings
        if self.log_format is None:
            self.log_format = "json" if self.app_env == "production" else "console"
        if self.session_cookie_secure is None:
            self.session_cookie_secure = self.app_env == "production"

        # ── Production strict checks ──────────────────────────────────────────
        if self.app_env == "production":
            if self.debug:
                raise ValueError("DEBUG cannot be enabled in production.")
            if self.demo_mode or self.ai_provider == "demo":
                raise ValueError("Demo mode and demo AI provider are forbidden in production.")
            if self.gitlab_mock:
                raise ValueError("GITLAB_MOCK cannot be enabled in production.")
            if not self.jwt_secret_key:
                raise ValueError("JWT_SECRET_KEY is required in production.")
            raw_jwt = self.jwt_secret_key.get_secret_value()
            if _is_weak_secret(raw_jwt):
                raise ValueError(
                    "JWT_SECRET_KEY in production must be at least 32 characters and "
                    "must not use weak or placeholder values."
                )
            if not self.database_url:
                raise ValueError("DATABASE_URL is required in production.")
            raw_db = self.database_url.get_secret_value()
            if not raw_db.startswith(_POSTGRES_SCHEMES):
                raise ValueError(
                    "DATABASE_URL in production must use a PostgreSQL DSN "
                    f"({', '.join(_POSTGRES_SCHEMES)})."
                )
            if any(origin == "*" for origin in self.allowed_origins):
                raise ValueError("Wildcard '*' in ALLOWED_ORIGINS is forbidden in production.")
        else:
            # Development / Test safe defaults (ephemeral random JWT secret if unset; never a hardcoded string)
            if self.jwt_secret_key is None:
                self.jwt_secret_key = SecretStr(secrets.token_urlsafe(48))
            if self.database_url is None:
                default_db = (
                    "sqlite:///./test_autodev.db"
                    if self.app_env == "test"
                    else "sqlite:///./autodev_guardian.db"
                )
                self.database_url = SecretStr(default_db)
            if self.redis_url is None:
                self.redis_url = SecretStr("redis://localhost:6379/0")

        return self

    def get_jwt_secret(self) -> str:
        assert self.jwt_secret_key is not None
        return self.jwt_secret_key.get_secret_value()

    def get_database_url(self) -> str:
        assert self.database_url is not None
        return self.database_url.get_secret_value()

    def get_redis_url(self) -> Optional[str]:
        return self.redis_url.get_secret_value() if self.redis_url else None

    def require_redis_url(self) -> str:
        url = self.get_redis_url()
        if not url:
            raise ConfigurationError(
                "REDIS_URL must be configured for durable queue / cancellation operations."
            )
        return url

    def get_celery_broker_url(self) -> str:
        if self.celery_broker_url:
            return self.celery_broker_url.get_secret_value()
        return self.require_redis_url()

    def get_celery_result_backend(self) -> str:
        if self.celery_result_backend:
            return self.celery_result_backend.get_secret_value()
        return self.get_celery_broker_url()

    def get_ai_api_key(self) -> Optional[str]:
        return self.ai_api_key.get_secret_value() if self.ai_api_key else None

    def get_bootstrap_admin_password(self) -> Optional[str]:
        return (
            self.bootstrap_admin_password.get_secret_value()
            if self.bootstrap_admin_password
            else None
        )

    def get_gitlab_token(self) -> Optional[str]:
        return self.gitlab_token.get_secret_value() if self.gitlab_token else None

    def safe_summary(self) -> dict[str, Any]:
        """Return a redacted, log-safe configuration summary."""
        redis_val = self.get_redis_url()
        broker_val = (
            self.celery_broker_url.get_secret_value()
            if self.celery_broker_url
            else redis_val
        )
        return {
            "app_env": self.app_env,
            "app_name": self.app_name,
            "app_version": self.app_version,
            "debug": self.debug,
            "host": self.host,
            "port": self.port,
            "allowed_origins": self.allowed_origins,
            "max_request_size_bytes": self.max_request_size_bytes,
            "jwt_secret_key": REDACTED,
            "jwt_expire_minutes": self.jwt_expire_minutes,
            "registration_policy": self.registration_policy,
            "database_url": redact_url_credentials(self.get_database_url()),
            "redis_url": redact_url_credentials(redis_val) if redis_val else None,
            "celery_broker_url": (
                redact_url_credentials(broker_val) if broker_val else None
            ),
            "celery_default_queue": self.celery_default_queue,
            "celery_stage_queue": self.celery_stage_queue,
            "data_root": str(self.data_root),
            "workspace_root": str(self.workspace_root),
            "artifact_storage_root": str(self.artifact_storage_root),
            "temp_root": str(self.temp_root),
            "repo_storage_root": str(self.repo_storage_root),
            "ai_provider": self.ai_provider,
            "ai_model": self.ai_model,
            "ai_endpoint": self.ai_endpoint,
            "ai_api_key": REDACTED if self.ai_api_key else None,
            "demo_mode": self.demo_mode,
            "default_repo_slug": self.default_repo_slug,
            "repo_allowlist_path": str(self.repo_allowlist_path),
            "runner_click_image": self.runner_click_image,
            "runner_network_mode": self.runner_network_mode,
            "runner_cpu_limit": self.runner_cpu_limit,
            "runner_memory_limit": self.runner_memory_limit,
            "runner_pids_limit": self.runner_pids_limit,
            "log_level": self.log_level,
            "log_format": self.log_format,
            "loaded_env_file": str(self.loaded_env_file) if self.loaded_env_file else None,
        }


def load_settings(
    env_file: Optional[Path | str] = None,
    overrides: Optional[dict[str, Any]] = None,
) -> Settings:
    """
    Load and validate Settings from an explicit `.env` file (optional) merged with
    process environment variables (`os.environ` takes precedence over `.env`),
    without mutating global `os.environ`.
    """
    resolved_file, file_values = load_explicit_env_values(env_file=env_file)
    # Process environment takes precedence over .env file values; overrides take highest precedence.
    merged: dict[str, Any] = {**file_values, **os.environ}
    if overrides:
        for k, v in overrides.items():
            if v is None:
                merged.pop(str(k), None)
            else:
                merged[str(k)] = v

    token = _ENV_MAPPING_CTX.set(merged)
    try:
        settings = Settings(loaded_env_file=resolved_file)
    except Exception as exc:
        raise ConfigurationError(
            f"Configuration validation failed: {redact_string(str(exc))}"
        ) from exc
    finally:
        _ENV_MAPPING_CTX.reset(token)

    return settings


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the singleton validated Settings instance."""
    return load_settings()


def reset_settings_cache() -> Settings:
    """Clear cached settings and reload from current environment/config."""
    get_settings.cache_clear()
    return get_settings()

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

    # ── Phase 7: Repository Intelligence ──────────────────────────────────────
    repo_intel_parser_version: str = Field(
        default="1.0.0",
        validation_alias=AliasChoices("RTF_REPO_INTEL_PARSER_VERSION", "REPO_INTEL_PARSER_VERSION"),
    )
    repo_intel_chunking_version: str = Field(
        default="1.0.0",
        validation_alias=AliasChoices(
            "RTF_REPO_INTEL_CHUNKING_VERSION", "REPO_INTEL_CHUNKING_VERSION"
        ),
    )
    repo_intel_max_file_bytes: int = Field(
        default=1_048_576,
        validation_alias=AliasChoices("RTF_REPO_INTEL_MAX_FILE_BYTES", "REPO_INTEL_MAX_FILE_BYTES"),
        ge=1024,
        le=52_428_800,
    )
    repo_intel_max_repo_files: int = Field(
        default=10_000,
        validation_alias=AliasChoices("RTF_REPO_INTEL_MAX_REPO_FILES", "REPO_INTEL_MAX_REPO_FILES"),
        ge=10,
        le=200_000,
    )
    repo_intel_max_chunks: int = Field(
        default=20_000,
        validation_alias=AliasChoices("RTF_REPO_INTEL_MAX_CHUNKS", "REPO_INTEL_MAX_CHUNKS"),
        ge=10,
        le=500_000,
    )
    repo_intel_chunk_max_chars: int = Field(
        default=2_000,
        validation_alias=AliasChoices("RTF_REPO_INTEL_CHUNK_MAX_CHARS", "REPO_INTEL_CHUNK_MAX_CHARS"),
        ge=200,
        le=32_000,
    )
    repo_intel_chunk_overlap_chars: int = Field(
        default=200,
        validation_alias=AliasChoices(
            "RTF_REPO_INTEL_CHUNK_OVERLAP_CHARS", "REPO_INTEL_CHUNK_OVERLAP_CHARS"
        ),
        ge=0,
        le=4_000,
    )
    repo_intel_bm25_k1: float = Field(
        default=1.5,
        validation_alias=AliasChoices("RTF_REPO_INTEL_BM25_K1", "REPO_INTEL_BM25_K1"),
        ge=0.1,
        le=5.0,
    )
    repo_intel_bm25_b: float = Field(
        default=0.75,
        validation_alias=AliasChoices("RTF_REPO_INTEL_BM25_B", "REPO_INTEL_BM25_B"),
        ge=0.0,
        le=1.0,
    )
    repo_intel_hybrid_lexical_weight: float = Field(
        default=0.55,
        validation_alias=AliasChoices(
            "RTF_REPO_INTEL_HYBRID_LEXICAL_WEIGHT", "REPO_INTEL_HYBRID_LEXICAL_WEIGHT"
        ),
        ge=0.0,
        le=1.0,
    )
    repo_intel_hybrid_semantic_weight: float = Field(
        default=0.45,
        validation_alias=AliasChoices(
            "RTF_REPO_INTEL_HYBRID_SEMANTIC_WEIGHT", "REPO_INTEL_HYBRID_SEMANTIC_WEIGHT"
        ),
        ge=0.0,
        le=1.0,
    )
    repo_intel_rrf_k: int = Field(
        default=60,
        validation_alias=AliasChoices("RTF_REPO_INTEL_RRF_K", "REPO_INTEL_RRF_K"),
        ge=1,
        le=1000,
    )
    repo_intel_ignored_dirs: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            ".git",
            ".hg",
            ".svn",
            "__pycache__",
            ".pytest_cache",
            ".mypy_cache",
            ".ruff_cache",
            "node_modules",
            ".venv",
            "venv",
            "dist",
            "build",
            ".tox",
            ".eggs",
        ],
        validation_alias=AliasChoices("RTF_REPO_INTEL_IGNORED_DIRS", "REPO_INTEL_IGNORED_DIRS"),
    )
    repo_intel_embedding_provider: str = Field(
        default="none",
        validation_alias=AliasChoices(
            "RTF_REPO_INTEL_EMBEDDING_PROVIDER", "REPO_INTEL_EMBEDDING_PROVIDER"
        ),
    )
    repo_intel_embedding_model: str = Field(
        default="",
        validation_alias=AliasChoices(
            "RTF_REPO_INTEL_EMBEDDING_MODEL", "REPO_INTEL_EMBEDDING_MODEL"
        ),
    )
    repo_intel_embedding_batch_size: int = Field(
        default=32,
        validation_alias=AliasChoices(
            "RTF_REPO_INTEL_EMBEDDING_BATCH_SIZE", "REPO_INTEL_EMBEDDING_BATCH_SIZE"
        ),
        ge=1,
        le=512,
    )
    repo_intel_embedding_dimensions: int = Field(
        default=0,
        validation_alias=AliasChoices(
            "RTF_REPO_INTEL_EMBEDDING_DIMENSIONS", "REPO_INTEL_EMBEDDING_DIMENSIONS"
        ),
        ge=0,
        le=8192,
    )

    # ── Phase 8: AI Gateway Controls ──────────────────────────────────────────
    llm_pricing_path: Path = Field(
        default_factory=lambda: PROJECT_ROOT / "config" / "llm_pricing.yaml",
        validation_alias=AliasChoices("RTF_LLM_PRICING_PATH", "LLM_PRICING_PATH"),
    )
    llm_prompts_dir: Path = Field(
        default_factory=lambda: BACKEND_DIR / "services" / "llm" / "prompts",
        validation_alias=AliasChoices("RTF_LLM_PROMPTS_DIR", "LLM_PROMPTS_DIR"),
    )
    llm_max_concurrent_calls: int = Field(
        default=4,
        validation_alias=AliasChoices(
            "RTF_LLM_MAX_CONCURRENT_CALLS", "LLM_MAX_CONCURRENT_CALLS"
        ),
        ge=1,
        le=128,
    )
    llm_rate_limit_rpm: int = Field(
        default=60,
        validation_alias=AliasChoices("RTF_LLM_RATE_LIMIT_RPM", "LLM_RATE_LIMIT_RPM"),
        ge=1,
        le=100_000,
    )
    llm_rate_limit_tpm: int = Field(
        default=200_000,
        validation_alias=AliasChoices("RTF_LLM_RATE_LIMIT_TPM", "LLM_RATE_LIMIT_TPM"),
        ge=100,
        le=100_000_000,
    )
    llm_max_repair_attempts: int = Field(
        default=2,
        validation_alias=AliasChoices(
            "RTF_LLM_MAX_REPAIR_ATTEMPTS", "LLM_MAX_REPAIR_ATTEMPTS"
        ),
        ge=0,
        le=5,
    )
    llm_retry_base_delay_sec: float = Field(
        default=0.25,
        validation_alias=AliasChoices(
            "RTF_LLM_RETRY_BASE_DELAY_SEC", "LLM_RETRY_BASE_DELAY_SEC"
        ),
        ge=0.0,
        le=30.0,
    )
    llm_retry_max_delay_sec: float = Field(
        default=8.0,
        validation_alias=AliasChoices(
            "RTF_LLM_RETRY_MAX_DELAY_SEC", "LLM_RETRY_MAX_DELAY_SEC"
        ),
        ge=0.0,
        le=120.0,
    )
    llm_openai_base_url: str = Field(
        default="https://api.openai.com/v1",
        validation_alias=AliasChoices("RTF_LLM_OPENAI_BASE_URL", "LLM_OPENAI_BASE_URL"),
    )
    llm_anthropic_base_url: str = Field(
        default="https://api.anthropic.com/v1",
        validation_alias=AliasChoices("RTF_LLM_ANTHROPIC_BASE_URL", "LLM_ANTHROPIC_BASE_URL"),
    )
    llm_gemini_base_url: str = Field(
        default="https://generativelanguage.googleapis.com/v1beta",
        validation_alias=AliasChoices("RTF_LLM_GEMINI_BASE_URL", "LLM_GEMINI_BASE_URL"),
    )
    llm_max_response_bytes: int = Field(
        default=2_097_152,
        validation_alias=AliasChoices("RTF_LLM_MAX_RESPONSE_BYTES", "LLM_MAX_RESPONSE_BYTES"),
        ge=1024,
        le=52_428_800,
    )

    # ── Phase 9: Feature Discovery & Novelty Verification ─────────────────────
    discovery_target_task_count: int = Field(
        default=5,
        validation_alias=AliasChoices(
            "RTF_DISCOVERY_TARGET_TASK_COUNT", "DISCOVERY_TARGET_TASK_COUNT"
        ),
        ge=5,
        le=20,
    )
    discovery_candidate_oversample_count: int = Field(
        default=10,
        validation_alias=AliasChoices(
            "RTF_DISCOVERY_CANDIDATE_OVERSAMPLE_COUNT",
            "DISCOVERY_CANDIDATE_OVERSAMPLE_COUNT",
        ),
        ge=5,
        le=30,
    )
    discovery_min_candidates: int = Field(
        default=8,
        validation_alias=AliasChoices(
            "RTF_DISCOVERY_MIN_CANDIDATES", "DISCOVERY_MIN_CANDIDATES"
        ),
        ge=5,
        le=25,
    )
    discovery_max_subsystems_per_prompt: int = Field(
        default=12,
        validation_alias=AliasChoices(
            "RTF_DISCOVERY_MAX_SUBSYSTEMS_PER_PROMPT",
            "DISCOVERY_MAX_SUBSYSTEMS_PER_PROMPT",
        ),
        ge=1,
        le=50,
    )
    discovery_max_retrieved_chunks: int = Field(
        default=24,
        validation_alias=AliasChoices(
            "RTF_DISCOVERY_MAX_RETRIEVED_CHUNKS", "DISCOVERY_MAX_RETRIEVED_CHUNKS"
        ),
        ge=4,
        le=100,
    )
    discovery_weight_utility: float = Field(default=0.25, ge=0.0, le=1.0)
    discovery_weight_novelty: float = Field(default=0.25, ge=0.0, le=1.0)
    discovery_weight_testability: float = Field(default=0.20, ge=0.0, le=1.0)
    discovery_weight_feasibility: float = Field(default=0.15, ge=0.0, le=1.0)
    discovery_weight_diversity: float = Field(default=0.15, ge=0.0, le=1.0)
    novelty_duplicate_similarity_threshold: float = Field(
        default=0.68,
        validation_alias=AliasChoices(
            "RTF_NOVELTY_DUPLICATE_SIMILARITY_THRESHOLD",
            "NOVELTY_DUPLICATE_SIMILARITY_THRESHOLD",
        ),
        ge=0.2,
        le=0.99,
    )
    novelty_upstream_post_baseline_check: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "RTF_NOVELTY_UPSTREAM_POST_BASELINE_CHECK",
            "NOVELTY_UPSTREAM_POST_BASELINE_CHECK",
        ),
    )
    novelty_max_upstream_commits_scan: int = Field(
        default=200,
        validation_alias=AliasChoices(
            "RTF_NOVELTY_MAX_UPSTREAM_COMMITS_SCAN",
            "NOVELTY_MAX_UPSTREAM_COMMITS_SCAN",
        ),
        ge=1,
        le=2000,
    )

    # ── Phase 10: Feature Specification Generation & Anti-Leakage Linter ──────
    spec_min_clarity_score: float = Field(
        default=0.70,
        validation_alias=AliasChoices("RTF_SPEC_MIN_CLARITY_SCORE", "SPEC_MIN_CLARITY_SCORE"),
        ge=0.1,
        le=1.0,
    )
    spec_max_repair_attempts: int = Field(
        default=2,
        validation_alias=AliasChoices("RTF_SPEC_MAX_REPAIR_ATTEMPTS", "SPEC_MAX_REPAIR_ATTEMPTS"),
        ge=0,
        le=5,
    )
    spec_min_acceptance_criteria: int = Field(
        default=3,
        validation_alias=AliasChoices(
            "RTF_SPEC_MIN_ACCEPTANCE_CRITERIA", "SPEC_MIN_ACCEPTANCE_CRITERIA"
        ),
        ge=1,
        le=20,
    )
    spec_min_edge_cases: int = Field(
        default=2,
        validation_alias=AliasChoices("RTF_SPEC_MIN_EDGE_CASES", "SPEC_MIN_EDGE_CASES"),
        ge=0,
        le=20,
    )
    spec_max_instruction_chars: int = Field(
        default=24_000,
        validation_alias=AliasChoices(
            "RTF_SPEC_MAX_INSTRUCTION_CHARS", "SPEC_MAX_INSTRUCTION_CHARS"
        ),
        ge=1000,
        le=100_000,
    )
    spec_forbidden_path_markers: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "/logs/verifier",
            "reward.txt",
            "fail_to_pass.json",
            "pass_to_pass.json",
            "solution.patch",
            "reference.patch",
            "solution/solve.sh",
            "tests/test.sh",
        ],
        validation_alias=AliasChoices(
            "RTF_SPEC_FORBIDDEN_PATH_MARKERS", "SPEC_FORBIDDEN_PATH_MARKERS"
        ),
    )

    # ── Phase 11: Reference Patch Generation & Verification ──────────────────
    patch_max_repair_attempts: int = Field(
        default=3,
        validation_alias=AliasChoices(
            "RTF_PATCH_MAX_REPAIR_ATTEMPTS", "PATCH_MAX_REPAIR_ATTEMPTS"
        ),
        ge=1,
        le=10,
    )
    patch_max_bytes: int = Field(
        default=524_288,
        validation_alias=AliasChoices("RTF_PATCH_MAX_BYTES", "PATCH_MAX_BYTES"),
        ge=4096,
        le=5_242_880,
    )
    patch_max_files: int = Field(
        default=25,
        validation_alias=AliasChoices("RTF_PATCH_MAX_FILES", "PATCH_MAX_FILES"),
        ge=1,
        le=200,
    )
    patch_max_diff_lines: int = Field(
        default=2500,
        validation_alias=AliasChoices("RTF_PATCH_MAX_DIFF_LINES", "PATCH_MAX_DIFF_LINES"),
        ge=20,
        le=50_000,
    )
    patch_context_top_k: int = Field(
        default=8,
        validation_alias=AliasChoices("RTF_PATCH_CONTEXT_TOP_K", "PATCH_CONTEXT_TOP_K"),
        ge=1,
        le=30,
    )
    patch_context_max_file_bytes: int = Field(
        default=32_768,
        validation_alias=AliasChoices(
            "RTF_PATCH_CONTEXT_MAX_FILE_BYTES", "PATCH_CONTEXT_MAX_FILE_BYTES"
        ),
        ge=2048,
        le=262_144,
    )
    patch_syntax_check_timeout_sec: int = Field(
        default=120,
        validation_alias=AliasChoices(
            "RTF_PATCH_SYNTAX_CHECK_TIMEOUT_SEC", "PATCH_SYNTAX_CHECK_TIMEOUT_SEC"
        ),
        ge=10,
        le=900,
    )
    patch_require_clean_git_apply: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "RTF_PATCH_REQUIRE_CLEAN_GIT_APPLY", "PATCH_REQUIRE_CLEAN_GIT_APPLY"
        ),
    )
    patch_forbidden_path_prefixes: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            ".git/",
            "tests/",
            "test/",
            ".github/",
            "solution/",
            "environment/",
            ".env",
        ],
        validation_alias=AliasChoices(
            "RTF_PATCH_FORBIDDEN_PATH_PREFIXES", "PATCH_FORBIDDEN_PATH_PREFIXES"
        ),
    )
    patch_forbidden_imports: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "socket",
            "urllib",
            "urllib3",
            "requests",
            "httpx",
            "aiohttp",
            "ftplib",
            "poplib",
            "imaplib",
            "smtplib",
            "telnetlib",
            "xmlrpc",
            "ctypes",
            "cffi",
            "pty",
            "paramiko",
        ],
        validation_alias=AliasChoices(
            "RTF_PATCH_FORBIDDEN_IMPORTS", "PATCH_FORBIDDEN_IMPORTS"
        ),
    )
    patch_forbidden_calls: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "eval",
            "exec",
            "compile",
            "__import__",
            "os.system",
            "os.popen",
            "subprocess.run",
            "subprocess.Popen",
            "subprocess.call",
            "subprocess.check_call",
            "subprocess.check_output",
            "webbrowser.open",
        ],
        validation_alias=AliasChoices(
            "RTF_PATCH_FORBIDDEN_CALLS", "PATCH_FORBIDDEN_CALLS"
        ),
    )

    # ── Phase 12: Feature Test Generation, Regression & Differential Validation ──
    testgen_max_repair_attempts: int = Field(
        default=3,
        validation_alias=AliasChoices(
            "RTF_TESTGEN_MAX_REPAIR_ATTEMPTS", "TESTGEN_MAX_REPAIR_ATTEMPTS"
        ),
        ge=1,
        le=10,
    )
    testgen_max_file_bytes: int = Field(
        default=262_144,
        validation_alias=AliasChoices(
            "RTF_TESTGEN_MAX_FILE_BYTES", "TESTGEN_MAX_FILE_BYTES"
        ),
        ge=4096,
        le=2_097_152,
    )
    testgen_execution_timeout_sec: int = Field(
        default=180,
        validation_alias=AliasChoices(
            "RTF_TESTGEN_EXECUTION_TIMEOUT_SEC", "TESTGEN_EXECUTION_TIMEOUT_SEC"
        ),
        ge=15,
        le=1800,
    )
    testgen_context_top_k: int = Field(
        default=6,
        validation_alias=AliasChoices(
            "RTF_TESTGEN_CONTEXT_TOP_K", "TESTGEN_CONTEXT_TOP_K"
        ),
        ge=1,
        le=20,
    )
    testgen_min_test_functions: int = Field(
        default=3,
        validation_alias=AliasChoices(
            "RTF_TESTGEN_MIN_TEST_FUNCTIONS", "TESTGEN_MIN_TEST_FUNCTIONS"
        ),
        ge=1,
        le=50,
    )
    testgen_forbidden_imports: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "socket",
            "urllib",
            "urllib3",
            "requests",
            "httpx",
            "aiohttp",
            "ftplib",
            "smtplib",
            "ctypes",
            "cffi",
            "pty",
            "paramiko",
            "pip",
        ],
        validation_alias=AliasChoices(
            "RTF_TESTGEN_FORBIDDEN_IMPORTS", "TESTGEN_FORBIDDEN_IMPORTS"
        ),
    )
    testgen_forbidden_calls: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "eval",
            "exec",
            "compile",
            "__import__",
            "os.system",
            "os.popen",
            "subprocess.run",
            "subprocess.Popen",
            "subprocess.call",
            "subprocess.check_call",
            "subprocess.check_output",
            "webbrowser.open",
        ],
        validation_alias=AliasChoices(
            "RTF_TESTGEN_FORBIDDEN_CALLS", "TESTGEN_FORBIDDEN_CALLS"
        ),
    )
    regression_min_tests: int = Field(
        default=5,
        validation_alias=AliasChoices("RTF_REGRESSION_MIN_TESTS", "REGRESSION_MIN_TESTS"),
        ge=1,
        le=500,
    )
    regression_max_tests: int = Field(
        default=30,
        validation_alias=AliasChoices("RTF_REGRESSION_MAX_TESTS", "REGRESSION_MAX_TESTS"),
        ge=1,
        le=500,
    )
    regression_timeout_sec: int = Field(
        default=240,
        validation_alias=AliasChoices("RTF_REGRESSION_TIMEOUT_SEC", "REGRESSION_TIMEOUT_SEC"),
        ge=15,
        le=1800,
    )

    # ── Phase 13: Harbor Packaging & Lint ────────────────────────────────────
    harbor_output_root: Optional[Path] = Field(
        default=None,
        validation_alias=AliasChoices("RTF_HARBOR_OUTPUT_ROOT", "HARBOR_OUTPUT_ROOT"),
    )
    harbor_cli_executable: str = Field(
        default="harbor",
        validation_alias=AliasChoices(
            "RTF_HARBOR_CLI_EXECUTABLE", "HARBOR_CLI_EXECUTABLE"
        ),
    )
    harbor_schema_version: str = Field(
        default="1.4",
        validation_alias=AliasChoices(
            "RTF_HARBOR_SCHEMA_VERSION", "HARBOR_SCHEMA_VERSION"
        ),
    )
    harbor_expected_cli_version_prefix: str = Field(
        default="0.25",
        validation_alias=AliasChoices(
            "RTF_HARBOR_EXPECTED_CLI_VERSION_PREFIX", "HARBOR_EXPECTED_CLI_VERSION_PREFIX"
        ),
    )
    harbor_base_docker_image: str = Field(
        default="python:3.12-slim@sha256:423ed6ab25b1921a477529254bfeeabf5855151dc2c3141699a1bfc852199fbf",
        validation_alias=AliasChoices(
            "RTF_HARBOR_BASE_DOCKER_IMAGE", "HARBOR_BASE_DOCKER_IMAGE"
        ),
    )
    harbor_runner_dockerfile_user: str = Field(
        default="rtf",
        validation_alias=AliasChoices(
            "RTF_HARBOR_RUNNER_DOCKERFILE_USER", "HARBOR_RUNNER_DOCKERFILE_USER"
        ),
    )
    harbor_runner_uid: int = Field(
        default=10001,
        validation_alias=AliasChoices("RTF_HARBOR_RUNNER_UID", "HARBOR_RUNNER_UID"),
        ge=1000,
        le=65534,
    )
    harbor_runner_gid: int = Field(
        default=10001,
        validation_alias=AliasChoices("RTF_HARBOR_RUNNER_GID", "HARBOR_RUNNER_GID"),
        ge=1000,
        le=65534,
    )
    harbor_pip_pin: str = Field(
        default="26.3",
        validation_alias=AliasChoices("RTF_HARBOR_PIP_PIN", "HARBOR_PIP_PIN"),
    )
    harbor_setuptools_pin: str = Field(
        default="84.2.1",
        validation_alias=AliasChoices("RTF_HARBOR_SETUPTOOLS_PIN", "HARBOR_SETUPTOOLS_PIN"),
    )
    harbor_wheel_pin: str = Field(
        default="0.48.0",
        validation_alias=AliasChoices("RTF_HARBOR_WHEEL_PIN", "HARBOR_WHEEL_PIN"),
    )
    harbor_pytest_pin: str = Field(
        default="9.2.0",
        validation_alias=AliasChoices("RTF_HARBOR_PYTEST_PIN", "HARBOR_PYTEST_PIN"),
    )
    harbor_flit_core_pin: str = Field(
        default="4.2.0",
        validation_alias=AliasChoices("RTF_HARBOR_FLIT_CORE_PIN", "HARBOR_FLIT_CORE_PIN"),
    )
    harbor_packaging_pin: str = Field(
        default="26.4",
        validation_alias=AliasChoices("RTF_HARBOR_PACKAGING_PIN", "HARBOR_PACKAGING_PIN"),
    )
    harbor_agent_timeout_sec: float = Field(
        default=900.0,
        validation_alias=AliasChoices(
            "RTF_HARBOR_AGENT_TIMEOUT_SEC", "HARBOR_AGENT_TIMEOUT_SEC"
        ),
        ge=30.0,
        le=7200.0,
    )
    harbor_verifier_timeout_sec: float = Field(
        default=900.0,
        validation_alias=AliasChoices(
            "RTF_HARBOR_VERIFIER_TIMEOUT_SEC", "HARBOR_VERIFIER_TIMEOUT_SEC"
        ),
        ge=30.0,
        le=7200.0,
    )
    harbor_env_build_timeout_sec: float = Field(
        default=600.0,
        validation_alias=AliasChoices(
            "RTF_HARBOR_ENV_BUILD_TIMEOUT_SEC", "HARBOR_ENV_BUILD_TIMEOUT_SEC"
        ),
        ge=30.0,
        le=3600.0,
    )
    harbor_env_cpus: int = Field(
        default=2,
        validation_alias=AliasChoices("RTF_HARBOR_ENV_CPUS", "HARBOR_ENV_CPUS"),
        ge=1,
        le=32,
    )
    harbor_env_memory_mb: int = Field(
        default=4096,
        validation_alias=AliasChoices("RTF_HARBOR_ENV_MEMORY_MB", "HARBOR_ENV_MEMORY_MB"),
        ge=256,
        le=65536,
    )
    harbor_env_storage_mb: int = Field(
        default=10240,
        validation_alias=AliasChoices(
            "RTF_HARBOR_ENV_STORAGE_MB", "HARBOR_ENV_STORAGE_MB"
        ),
        ge=512,
        le=131072,
    )
    harbor_verifier_environment_mode: str = Field(
        default="shared",
        validation_alias=AliasChoices(
            "RTF_HARBOR_VERIFIER_ENVIRONMENT_MODE", "HARBOR_VERIFIER_ENVIRONMENT_MODE"
        ),
    )
    harbor_lint_ignored_rules: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["shared-verifier"],
        validation_alias=AliasChoices(
            "RTF_HARBOR_LINT_IGNORED_RULES", "HARBOR_LINT_IGNORED_RULES"
        ),
    )
    harbor_lint_timeout_sec: int = Field(
        default=60,
        validation_alias=AliasChoices(
            "RTF_HARBOR_LINT_TIMEOUT_SEC", "HARBOR_LINT_TIMEOUT_SEC"
        ),
        ge=5,
        le=300,
    )
    harbor_max_tasks_per_job: int = Field(
        default=5,
        validation_alias=AliasChoices(
            "RTF_HARBOR_MAX_TASKS_PER_JOB", "HARBOR_MAX_TASKS_PER_JOB"
        ),
        ge=1,
        le=20,
    )

    # ── Phase 14: Harbor NOP & ORACLE Validation Engine ─────────────────────
    harbor_validation_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "RTF_HARBOR_VALIDATION_ENABLED", "HARBOR_VALIDATION_ENABLED"
        ),
    )
    harbor_validation_output_root: Optional[Path] = Field(
        default=None,
        validation_alias=AliasChoices(
            "RTF_HARBOR_VALIDATION_OUTPUT_ROOT", "HARBOR_VALIDATION_OUTPUT_ROOT"
        ),
    )
    harbor_nop_timeout_sec: int = Field(
        default=900,
        validation_alias=AliasChoices(
            "RTF_HARBOR_NOP_TIMEOUT_SEC", "HARBOR_NOP_TIMEOUT_SEC"
        ),
        ge=30,
        le=7200,
    )
    harbor_oracle_timeout_sec: int = Field(
        default=900,
        validation_alias=AliasChoices(
            "RTF_HARBOR_ORACLE_TIMEOUT_SEC", "HARBOR_ORACLE_TIMEOUT_SEC"
        ),
        ge=30,
        le=7200,
    )
    harbor_validation_max_concurrency: int = Field(
        default=1,
        validation_alias=AliasChoices(
            "RTF_HARBOR_VALIDATION_MAX_CONCURRENCY", "HARBOR_VALIDATION_MAX_CONCURRENCY"
        ),
        ge=1,
        le=8,
    )
    harbor_validation_retry_limit: int = Field(
        default=1,
        validation_alias=AliasChoices(
            "RTF_HARBOR_VALIDATION_RETRY_LIMIT", "HARBOR_VALIDATION_RETRY_LIMIT"
        ),
        ge=0,
        le=5,
    )
    harbor_oracle_max_repair_attempts: int = Field(
        default=2,
        validation_alias=AliasChoices(
            "RTF_HARBOR_ORACLE_MAX_REPAIR_ATTEMPTS", "HARBOR_ORACLE_MAX_REPAIR_ATTEMPTS"
        ),
        ge=0,
        le=5,
    )
    harbor_cleanup_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "RTF_HARBOR_CLEANUP_ENABLED", "HARBOR_CLEANUP_ENABLED"
        ),
    )
    harbor_cleanup_graceful_timeout_sec: int = Field(
        default=15,
        validation_alias=AliasChoices(
            "RTF_HARBOR_CLEANUP_GRACEFUL_TIMEOUT_SEC", "HARBOR_CLEANUP_GRACEFUL_TIMEOUT_SEC"
        ),
        ge=1,
        le=120,
    )
    harbor_cleanup_force_timeout_sec: int = Field(
        default=10,
        validation_alias=AliasChoices(
            "RTF_HARBOR_CLEANUP_FORCE_TIMEOUT_SEC", "HARBOR_CLEANUP_FORCE_TIMEOUT_SEC"
        ),
        ge=1,
        le=60,
    )
    harbor_cleanup_retry_limit: int = Field(
        default=2,
        validation_alias=AliasChoices(
            "RTF_HARBOR_CLEANUP_RETRY_LIMIT", "HARBOR_CLEANUP_RETRY_LIMIT"
        ),
        ge=0,
        le=5,
    )
    harbor_max_log_bytes: int = Field(
        default=2_097_152,
        validation_alias=AliasChoices(
            "RTF_HARBOR_MAX_LOG_BYTES", "HARBOR_MAX_LOG_BYTES"
        ),
        ge=4096,
        le=52_428_800,
    )
    harbor_max_result_json_bytes: int = Field(
        default=1_048_576,
        validation_alias=AliasChoices(
            "RTF_HARBOR_MAX_RESULT_JSON_BYTES", "HARBOR_MAX_RESULT_JSON_BYTES"
        ),
        ge=4096,
        le=20_971_520,
    )
    celery_validation_queue: str = Field(
        default="repotask.validation",
        validation_alias=AliasChoices(
            "RTF_CELERY_VALIDATION_QUEUE", "CELERY_VALIDATION_QUEUE"
        ),
        min_length=1,
        max_length=64,
    )

    # ── Phase 15: Mutation Testing, Quality Rubric & Diversity Verification ────
    mutation_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("RTF_MUTATION_ENABLED", "MUTATION_ENABLED"),
    )
    mutation_operators: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "bool_invert",
            "cmp_reverse",
            "branch_swap",
            "return_none",
            "return_default",
            "const_tweak",
            "guard_remove",
        ],
        validation_alias=AliasChoices("RTF_MUTATION_OPERATORS", "MUTATION_OPERATORS"),
    )
    mutation_max_attempts_per_task: int = Field(
        default=8,
        validation_alias=AliasChoices(
            "RTF_MUTATION_MAX_ATTEMPTS_PER_TASK", "MUTATION_MAX_ATTEMPTS_PER_TASK"
        ),
        ge=1,
        le=50,
    )
    mutation_timeout_sec: int = Field(
        default=120,
        validation_alias=AliasChoices("RTF_MUTATION_TIMEOUT_SEC", "MUTATION_TIMEOUT_SEC"),
        ge=10,
        le=900,
    )
    mutation_memory_limit: str = Field(
        default="1g",
        validation_alias=AliasChoices(
            "RTF_MUTATION_MEMORY_LIMIT", "MUTATION_MEMORY_LIMIT"
        ),
        min_length=2,
        max_length=16,
    )
    mutation_min_kill_rate: float = Field(
        default=0.60,
        validation_alias=AliasChoices(
            "RTF_MUTATION_MIN_KILL_RATE", "MUTATION_MIN_KILL_RATE"
        ),
        ge=0.0,
        le=1.0,
    )
    mutation_seed: int = Field(
        default=20261202,
        validation_alias=AliasChoices("RTF_MUTATION_SEED", "MUTATION_SEED"),
        ge=0,
    )
    mutation_engine_version: str = Field(
        default="1.0.0",
        validation_alias=AliasChoices(
            "RTF_MUTATION_ENGINE_VERSION", "MUTATION_ENGINE_VERSION"
        ),
    )
    mutation_operator_version: str = Field(
        default="1.0.0",
        validation_alias=AliasChoices(
            "RTF_MUTATION_OPERATOR_VERSION", "MUTATION_OPERATOR_VERSION"
        ),
    )
    mutation_threshold_version: str = Field(
        default="project-calibrated-v1",
        validation_alias=AliasChoices(
            "RTF_MUTATION_THRESHOLD_VERSION", "MUTATION_THRESHOLD_VERSION"
        ),
    )
    mutation_max_output_bytes: int = Field(
        default=524_288,
        validation_alias=AliasChoices(
            "RTF_MUTATION_MAX_OUTPUT_BYTES", "MUTATION_MAX_OUTPUT_BYTES"
        ),
        ge=4096,
        le=10_485_760,
    )
    quality_rubric_version: str = Field(
        default="project-rubric-v1",
        validation_alias=AliasChoices(
            "RTF_QUALITY_RUBRIC_VERSION", "QUALITY_RUBRIC_VERSION"
        ),
    )
    quality_min_acceptance_score: float = Field(
        default=0.70,
        validation_alias=AliasChoices(
            "RTF_QUALITY_MIN_ACCEPTANCE_SCORE", "QUALITY_MIN_ACCEPTANCE_SCORE"
        ),
        ge=0.0,
        le=1.0,
    )
    quality_weight_novelty: float = Field(
        default=0.15,
        validation_alias=AliasChoices(
            "RTF_QUALITY_WEIGHT_NOVELTY", "QUALITY_WEIGHT_NOVELTY"
        ),
        ge=0.0,
        le=1.0,
    )
    quality_weight_specification: float = Field(
        default=0.15,
        validation_alias=AliasChoices(
            "RTF_QUALITY_WEIGHT_SPECIFICATION", "QUALITY_WEIGHT_SPECIFICATION"
        ),
        ge=0.0,
        le=1.0,
    )
    quality_weight_implementation: float = Field(
        default=0.15,
        validation_alias=AliasChoices(
            "RTF_QUALITY_WEIGHT_IMPLEMENTATION", "QUALITY_WEIGHT_IMPLEMENTATION"
        ),
        ge=0.0,
        le=1.0,
    )
    quality_weight_test_quality: float = Field(
        default=0.20,
        validation_alias=AliasChoices(
            "RTF_QUALITY_WEIGHT_TEST_QUALITY", "QUALITY_WEIGHT_TEST_QUALITY"
        ),
        ge=0.0,
        le=1.0,
    )
    quality_weight_mutation: float = Field(
        default=0.15,
        validation_alias=AliasChoices(
            "RTF_QUALITY_WEIGHT_MUTATION", "QUALITY_WEIGHT_MUTATION"
        ),
        ge=0.0,
        le=1.0,
    )
    quality_weight_realism: float = Field(
        default=0.10,
        validation_alias=AliasChoices(
            "RTF_QUALITY_WEIGHT_REALISM", "QUALITY_WEIGHT_REALISM"
        ),
        ge=0.0,
        le=1.0,
    )
    quality_weight_reproducibility: float = Field(
        default=0.10,
        validation_alias=AliasChoices(
            "RTF_QUALITY_WEIGHT_REPRODUCIBILITY", "QUALITY_WEIGHT_REPRODUCIBILITY"
        ),
        ge=0.0,
        le=1.0,
    )
    diversity_similarity_max: float = Field(
        default=0.55,
        validation_alias=AliasChoices(
            "RTF_DIVERSITY_SIMILARITY_MAX", "DIVERSITY_SIMILARITY_MAX"
        ),
        ge=0.1,
        le=1.0,
    )
    diversity_behavioral_overlap_max: float = Field(
        default=0.50,
        validation_alias=AliasChoices(
            "RTF_DIVERSITY_BEHAVIORAL_OVERLAP_MAX", "DIVERSITY_BEHAVIORAL_OVERLAP_MAX"
        ),
        ge=0.1,
        le=1.0,
    )
    diversity_min_subsystems: int = Field(
        default=3,
        validation_alias=AliasChoices(
            "RTF_DIVERSITY_MIN_SUBSYSTEMS", "DIVERSITY_MIN_SUBSYSTEMS"
        ),
        ge=1,
        le=5,
    )
    diversity_selection_strategy: Literal["mmr_greedy", "exhaustive_optimal"] = Field(
        default="exhaustive_optimal",
        validation_alias=AliasChoices(
            "RTF_DIVERSITY_SELECTION_STRATEGY", "DIVERSITY_SELECTION_STRATEGY"
        ),
    )
    diversity_candidate_pool_limit: int = Field(
        default=20,
        validation_alias=AliasChoices(
            "RTF_DIVERSITY_CANDIDATE_POOL_LIMIT", "DIVERSITY_CANDIDATE_POOL_LIMIT"
        ),
        ge=5,
        le=100,
    )

    # ── Phase 16: Evidence Bundling, Secret Scanning & ZIP Export ────────────
    evidence_export_root: Optional[Path] = Field(
        default=None,
        validation_alias=AliasChoices(
            "RTF_EVIDENCE_EXPORT_ROOT", "EVIDENCE_EXPORT_ROOT"
        ),
    )
    evidence_schema_version: str = Field(
        default="1.0",
        validation_alias=AliasChoices(
            "RTF_EVIDENCE_SCHEMA_VERSION", "EVIDENCE_SCHEMA_VERSION"
        ),
    )
    evidence_exporter_version: str = Field(
        default="1.0.0",
        validation_alias=AliasChoices(
            "RTF_EVIDENCE_EXPORTER_VERSION", "EVIDENCE_EXPORTER_VERSION"
        ),
    )
    evidence_retention_days: int = Field(
        default=90,
        validation_alias=AliasChoices(
            "RTF_EVIDENCE_RETENTION_DAYS", "EVIDENCE_RETENTION_DAYS"
        ),
        ge=1,
        le=3650,
    )
    evidence_max_file_count: int = Field(
        default=500,
        validation_alias=AliasChoices(
            "RTF_EVIDENCE_MAX_FILE_COUNT", "EVIDENCE_MAX_FILE_COUNT"
        ),
        ge=10,
        le=10000,
    )
    evidence_max_artifact_bytes: int = Field(
        default=33_554_432,
        validation_alias=AliasChoices(
            "RTF_EVIDENCE_MAX_ARTIFACT_BYTES", "EVIDENCE_MAX_ARTIFACT_BYTES"
        ),
        ge=4096,
        le=268_435_456,
    )
    evidence_max_archive_bytes: int = Field(
        default=268_435_456,
        validation_alias=AliasChoices(
            "RTF_EVIDENCE_MAX_ARCHIVE_BYTES", "EVIDENCE_MAX_ARCHIVE_BYTES"
        ),
        ge=65_536,
        le=2_147_483_648,
    )
    evidence_max_path_length: int = Field(
        default=240,
        validation_alias=AliasChoices(
            "RTF_EVIDENCE_MAX_PATH_LENGTH", "EVIDENCE_MAX_PATH_LENGTH"
        ),
        ge=32,
        le=1024,
    )
    evidence_max_nesting_depth: int = Field(
        default=8,
        validation_alias=AliasChoices(
            "RTF_EVIDENCE_MAX_NESTING_DEPTH", "EVIDENCE_MAX_NESTING_DEPTH"
        ),
        ge=2,
        le=32,
    )
    evidence_zip_compress_level: int = Field(
        default=6,
        validation_alias=AliasChoices(
            "RTF_EVIDENCE_ZIP_COMPRESS_LEVEL", "EVIDENCE_ZIP_COMPRESS_LEVEL"
        ),
        ge=0,
        le=9,
    )
    evidence_export_profile: Literal["reviewer", "public", "internal"] = Field(
        default="reviewer",
        validation_alias=AliasChoices(
            "RTF_EVIDENCE_EXPORT_PROFILE", "EVIDENCE_EXPORT_PROFILE"
        ),
    )
    evidence_extra_secret_patterns: Annotated[list[str], NoDecode] = Field(
        default_factory=list,
        validation_alias=AliasChoices(
            "RTF_EVIDENCE_EXTRA_SECRET_PATTERNS", "EVIDENCE_EXTRA_SECRET_PATTERNS"
        ),
    )

    # ── Phase 17: API Surface, SSE Observability, Health & Metrics ───────────
    api_default_page_limit: int = Field(
        default=50,
        validation_alias=AliasChoices(
            "RTF_API_DEFAULT_PAGE_LIMIT", "API_DEFAULT_PAGE_LIMIT"
        ),
        ge=1,
        le=500,
    )
    api_max_page_limit: int = Field(
        default=200,
        validation_alias=AliasChoices("RTF_API_MAX_PAGE_LIMIT", "API_MAX_PAGE_LIMIT"),
        ge=10,
        le=1000,
    )
    sse_heartbeat_interval_sec: float = Field(
        default=10.0,
        validation_alias=AliasChoices(
            "RTF_SSE_HEARTBEAT_INTERVAL_SEC", "SSE_HEARTBEAT_INTERVAL_SEC"
        ),
        ge=0.5,
        le=120.0,
    )
    sse_max_connection_duration_sec: float = Field(
        default=300.0,
        validation_alias=AliasChoices(
            "RTF_SSE_MAX_CONNECTION_DURATION_SEC", "SSE_MAX_CONNECTION_DURATION_SEC"
        ),
        ge=5.0,
        le=3600.0,
    )
    sse_replay_window: int = Field(
        default=200,
        validation_alias=AliasChoices("RTF_SSE_REPLAY_WINDOW", "SSE_REPLAY_WINDOW"),
        ge=10,
        le=5000,
    )
    sse_max_concurrent_clients: int = Field(
        default=50,
        validation_alias=AliasChoices(
            "RTF_SSE_MAX_CONCURRENT_CLIENTS", "SSE_MAX_CONCURRENT_CLIENTS"
        ),
        ge=1,
        le=1000,
    )
    sse_event_retention_hours: int = Field(
        default=72,
        validation_alias=AliasChoices(
            "RTF_SSE_EVENT_RETENTION_HOURS", "SSE_EVENT_RETENTION_HOURS"
        ),
        ge=1,
        le=720,
    )
    sse_redis_channel_prefix: str = Field(
        default="repotask:job_events",
        validation_alias=AliasChoices(
            "RTF_SSE_REDIS_CHANNEL_PREFIX", "SSE_REDIS_CHANNEL_PREFIX"
        ),
        min_length=3,
        max_length=64,
    )
    metrics_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("RTF_METRICS_ENABLED", "METRICS_ENABLED"),
    )
    metrics_auth_required: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "RTF_METRICS_AUTH_REQUIRED", "METRICS_AUTH_REQUIRED"
        ),
    )
    metrics_duration_buckets: Annotated[list[float], NoDecode] = Field(
        default_factory=lambda: [0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 15.0, 60.0],
        validation_alias=AliasChoices(
            "RTF_METRICS_DURATION_BUCKETS", "METRICS_DURATION_BUCKETS"
        ),
    )
    health_check_timeout_sec: float = Field(
        default=3.0,
        validation_alias=AliasChoices(
            "RTF_HEALTH_CHECK_TIMEOUT_SEC", "HEALTH_CHECK_TIMEOUT_SEC"
        ),
        ge=0.5,
        le=30.0,
    )
    rate_limit_job_create: str = Field(
        default="20/minute",
        validation_alias=AliasChoices(
            "RTF_RATE_LIMIT_JOB_CREATE", "RATE_LIMIT_JOB_CREATE"
        ),
    )
    rate_limit_repo_acquire: str = Field(
        default="15/minute",
        validation_alias=AliasChoices(
            "RTF_RATE_LIMIT_REPO_ACQUIRE", "RATE_LIMIT_REPO_ACQUIRE"
        ),
    )
    rate_limit_harbor_validate: str = Field(
        default="20/minute",
        validation_alias=AliasChoices(
            "RTF_RATE_LIMIT_HARBOR_VALIDATE", "RATE_LIMIT_HARBOR_VALIDATE"
        ),
    )
    rate_limit_evidence_export: str = Field(
        default="20/minute",
        validation_alias=AliasChoices(
            "RTF_RATE_LIMIT_EVIDENCE_EXPORT", "RATE_LIMIT_EVIDENCE_EXPORT"
        ),
    )
    rate_limit_sse_connect: str = Field(
        default="30/minute",
        validation_alias=AliasChoices(
            "RTF_RATE_LIMIT_SSE_CONNECT", "RATE_LIMIT_SSE_CONNECT"
        ),
    )

    # ── Runtime Metadata (non-secret) ─────────────────────────────────────────
    loaded_env_file: Optional[Path] = None

    @field_validator(
        "allowed_origins",
        "allowed_git_operations",
        "repo_intel_ignored_dirs",
        "spec_forbidden_path_markers",
        "patch_forbidden_path_prefixes",
        "patch_forbidden_imports",
        "patch_forbidden_calls",
        "testgen_forbidden_imports",
        "testgen_forbidden_calls",
        "harbor_lint_ignored_rules",
        "mutation_operators",
        "evidence_extra_secret_patterns",
        mode="before",
    )
    @classmethod
    def _validate_list_field(cls, v: Any) -> list[str]:
        return _parse_csv_or_list(v)

    @field_validator("metrics_duration_buckets", mode="before")
    @classmethod
    def _validate_float_buckets(cls, v: Any) -> list[float]:
        if isinstance(v, str):
            raw_parts = json.loads(v) if v.strip().startswith("[") else [p.strip() for p in v.split(",") if p.strip()]
            return [float(x) for x in raw_parts]
        if isinstance(v, (list, tuple)):
            return [float(x) for x in v]
        return list(v)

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
        "harbor_output_root",
        "harbor_validation_output_root",
        "evidence_export_root",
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

        if self.harbor_output_root is None:
            self.harbor_output_root = (resolved_data / "generated_tasks").resolve(strict=False)
        else:
            self.harbor_output_root = self.harbor_output_root.expanduser().resolve(strict=False)

        if self.harbor_validation_output_root is None:
            self.harbor_validation_output_root = (resolved_data / "harbor_validations").resolve(strict=False)
        else:
            self.harbor_validation_output_root = self.harbor_validation_output_root.expanduser().resolve(strict=False)

        if self.evidence_export_root is None:
            self.evidence_export_root = (resolved_data / "evidence_exports").resolve(strict=False)
        else:
            self.evidence_export_root = self.evidence_export_root.expanduser().resolve(strict=False)

        # Reject root filesystem paths like "/" or "C:\\"
        for label, path in (
            ("data_root", self.data_root),
            ("workspace_root", self.workspace_root),
            ("artifact_storage_root", self.artifact_storage_root),
            ("temp_root", self.temp_root),
            ("repo_storage_root", self.repo_storage_root),
            ("harbor_output_root", self.harbor_output_root),
            ("harbor_validation_output_root", self.harbor_validation_output_root),
            ("evidence_export_root", self.evidence_export_root),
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

    def resolve_llm_endpoint(self, provider: Optional[str] = None) -> Optional[str]:
        if self.ai_endpoint and str(self.ai_endpoint).strip():
            return str(self.ai_endpoint).strip()
        p = (provider or self.ai_provider or "").lower().strip()
        if p == "openai":
            return self.llm_openai_base_url
        if p == "anthropic":
            return self.llm_anthropic_base_url
        if p == "gemini":
            return self.llm_gemini_base_url
        return None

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

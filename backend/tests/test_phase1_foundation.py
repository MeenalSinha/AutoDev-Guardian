"""
Phase 1 Verification Suite — Configuration, Secret Hygiene, Repo Allowlist,
Workspace Isolation, Structured Logging, and AI/GitLab Non-Fallback Policy.
"""
from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import requests
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from core.config import (
    ConfigurationError,
    load_settings,
)
from core.logging_config import setup_logging
from core.mistral_client import (
    AIAuthenticationError,
    AIConfigurationError,
    AIProviderError,
    AITimeoutError,
    call_mistral,
)
from core.path_manager import PathManager, PathSecurityError, validate_filename
from core.redaction import (
    REDACTED,
    redact_exception,
    redact_mapping,
    redact_string,
    redact_url_credentials,
)
from core.repo_allowlist import (
    AllowlistError,
    load_repository_allowlist,
    validate_repository_identity,
)
from main import create_app


# ── 1. Settings & Environment Profiles ────────────────────────────────────────

def test_settings_development_and_test_profiles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("DEMO_MODE", raising=False)
    monkeypatch.delenv("RTF_DEMO_MODE", raising=False)
    dev = load_settings(
        overrides={
            "APP_ENV": "development",
            "DATA_ROOT": str(tmp_path / "dev_data"),
        }
    )
    assert dev.app_env == "development"
    assert dev.log_format == "console"
    assert dev.demo_mode is False
    assert dev.session_cookie_secure is False
    assert len(dev.get_jwt_secret()) >= 32

    test_cfg = load_settings(
        overrides={
            "APP_ENV": "test",
            "DATA_ROOT": str(tmp_path / "test_data"),
        }
    )
    assert test_cfg.app_env == "test"
    assert "test_autodev.db" in test_cfg.get_database_url()


def test_settings_invalid_environment_rejected():
    with pytest.raises(ConfigurationError):
        load_settings(overrides={"APP_ENV": "staging"})


def test_settings_invalid_timeout_or_limits_rejected():
    with pytest.raises(ConfigurationError):
        load_settings(overrides={"AI_TIMEOUT_SEC": "0"})
    with pytest.raises(ConfigurationError):
        load_settings(overrides={"MAX_REQUEST_SIZE_BYTES": "100"})


def test_production_startup_requires_strong_secrets_and_postgres(tmp_path: Path):
    strong_jwt = "a9f3b8c2d1e4f5061728394a5b6c7d8e9f0a1b2c3d4e5f60"
    pg_dsn = "postgresql+psycopg://appuser:s3cur3p4ss@db.internal:5432/repotask"

    # Missing JWT secret
    with pytest.raises(ConfigurationError):
        load_settings(
            overrides={
                "APP_ENV": "production",
                "JWT_SECRET_KEY": "",
                "DATABASE_URL": pg_dsn,
                "DEMO_MODE": "false",
                "GITLAB_MOCK": "false",
            }
        )

    # Weak placeholder JWT secret
    with pytest.raises(ConfigurationError):
        load_settings(
            overrides={
                "APP_ENV": "production",
                "JWT_SECRET_KEY": "CHANGE_ME_IN_PRODUCTION_use_openssl_rand_hex_32",
                "DATABASE_URL": pg_dsn,
                "DEMO_MODE": "false",
                "GITLAB_MOCK": "false",
            }
        )

    # SQLite forbidden in production
    with pytest.raises(ConfigurationError):
        load_settings(
            overrides={
                "APP_ENV": "production",
                "JWT_SECRET_KEY": strong_jwt,
                "DATABASE_URL": "sqlite:///./prod.db",
                "DEMO_MODE": "false",
                "GITLAB_MOCK": "false",
            }
        )

    # Wildcard CORS forbidden in production
    with pytest.raises(ConfigurationError):
        load_settings(
            overrides={
                "APP_ENV": "production",
                "JWT_SECRET_KEY": strong_jwt,
                "DATABASE_URL": pg_dsn,
                "ALLOWED_ORIGINS": "*",
                "DEMO_MODE": "false",
                "GITLAB_MOCK": "false",
            }
        )

    # Valid production configuration succeeds & redacts secrets in summary
    prod = load_settings(
        overrides={
            "APP_ENV": "production",
            "JWT_SECRET_KEY": strong_jwt,
            "DATABASE_URL": pg_dsn,
            "DEMO_MODE": "false",
            "GITLAB_MOCK": "false",
            "DEBUG": "false",
            "ALLOWED_ORIGINS": "https://forge.example.com",
            "DATA_ROOT": str(tmp_path / "prod_data"),
        }
    )
    assert prod.app_env == "production"
    assert prod.log_format == "json"
    summary_text = json.dumps(prod.safe_summary())
    assert strong_jwt not in summary_text
    assert "s3cur3p4ss" not in summary_text


def test_production_error_never_leaks_secret_values():
    secret = "super-secret-value-never-to-be-printed-99999"
    with pytest.raises(ConfigurationError) as exc_info:
        load_settings(
            overrides={
                "APP_ENV": "production",
                "JWT_SECRET_KEY": secret,
                "DATABASE_URL": "sqlite:///./bad.db",
            }
        )
    assert secret not in str(exc_info.value)


# ── 2. Explicit Dotenv Loading & Parent Directory Isolation ───────────────────

def test_explicit_dotenv_loading_and_process_env_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    env_file = tmp_path / "custom.env"
    env_file.write_text(
        "APP_NAME=EnvFileForge\nPORT=9123\nAI_MODEL=from-dotenv\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PORT", "9456")

    cfg = load_settings(env_file=env_file)
    assert cfg.app_name == "EnvFileForge"
    assert cfg.ai_model == "from-dotenv"
    # Process environment variable wins over .env file
    assert cfg.port == 9456


def test_missing_explicit_env_file_raises():
    with pytest.raises(ConfigurationError):
        load_settings(env_file=Path("/nonexistent/path/does_not_exist.env"))


def test_parent_directory_dotenv_cannot_alter_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # Create an unrelated .env in a parent directory and cd into a child subdir
    parent_env = tmp_path / ".env"
    parent_env.write_text(
        "APP_NAME=HijackedFromParent\nAI_MODEL=evil-model\n",
        encoding="utf-8",
    )
    child_dir = tmp_path / "nested" / "app"
    child_dir.mkdir(parents=True)
    monkeypatch.chdir(child_dir)
    monkeypatch.delenv("APP_NAME", raising=False)
    monkeypatch.delenv("AI_MODEL", raising=False)
    monkeypatch.delenv("RTF_ENV_FILE", raising=False)

    cfg = load_settings()
    assert cfg.app_name != "HijackedFromParent"
    assert cfg.ai_model != "evil-model"


# ── 3. Secret Redaction ───────────────────────────────────────────────────────

def test_secret_redaction_covers_all_sensitive_patterns():
    raw = (
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload12345.sig67890 "
        "api_key=sk-1234567890abcdef1234 "
        "Cookie: sessionid=abc123xyz "
        "postgres://dbuser:MyDbPass99@db.internal:5432/repotask "
        "request_id=req-42"
    )
    cleaned = redact_string(raw)
    assert "eyJhbGciOiJIUzI1NiJ9" not in cleaned
    assert "sk-1234567890abcdef1234" not in cleaned
    assert "sessionid=abc123xyz" not in cleaned
    assert "MyDbPass99" not in cleaned
    # Diagnostic info remains intact
    assert "db.internal:5432/repotask" in cleaned
    assert "request_id=req-42" in cleaned

    nested = redact_mapping(
        {
            "password": "my-secret-password",
            "jwt_secret_key": "x" * 40,
            "database_url": "postgresql+psycopg://u:TopSecret!@localhost:5432/app",
            "headers": {"Authorization": "Bearer abcdef123456"},
            "request_id": "req-99",
        }
    )
    assert nested["password"] == REDACTED
    assert nested["jwt_secret_key"] == REDACTED
    assert "TopSecret!" not in nested["database_url"]
    assert "localhost:5432/app" in nested["database_url"]
    assert nested["headers"]["Authorization"] == REDACTED
    assert nested["request_id"] == "req-99"

    exc_msg = redact_exception(RuntimeError("Failed with Bearer token_secret_123456"))
    assert "token_secret_123456" not in exc_msg
    assert "RuntimeError" in exc_msg
    assert redact_url_credentials("postgresql://user:pass123@host:5432/db") == (
        "postgresql://user:***@host:5432/db"
    )


# ── 4. Demo Mode & Provider Fallback Policy ───────────────────────────────────

def test_demo_mode_rejected_in_production():
    strong_jwt = "b8e2c3d4f5061728394a5b6c7d8e9f0a1b2c3d4e5f607182"
    pg_dsn = "postgresql+psycopg://appuser:s3cur3p4ss@db.internal:5432/repotask"
    with pytest.raises(ConfigurationError):
        load_settings(
            overrides={
                "APP_ENV": "production",
                "JWT_SECRET_KEY": strong_jwt,
                "DATABASE_URL": pg_dsn,
                "DEMO_MODE": "true",
            }
        )
    with pytest.raises(ConfigurationError):
        load_settings(
            overrides={
                "APP_ENV": "production",
                "JWT_SECRET_KEY": strong_jwt,
                "DATABASE_URL": pg_dsn,
                "AI_PROVIDER": "demo",
            }
        )


def test_missing_provider_credentials_and_errors_never_fallback_to_demo():
    # Missing API key for HuggingFace raises AIConfigurationError (no silent demo!)
    hf_missing = load_settings(
        overrides={
            "APP_ENV": "development",
            "DEMO_MODE": "false",
            "AI_PROVIDER": "huggingface",
            "AI_MODEL": "mistralai/Mistral-7B-Instruct-v0.3",
            "AI_API_KEY": "",
        }
    )
    with pytest.raises(AIConfigurationError):
        call_mistral("system", "hello", settings=hf_missing)

    # Ollama timeout raises AITimeoutError
    ollama_cfg = load_settings(
        overrides={
            "APP_ENV": "development",
            "DEMO_MODE": "false",
            "AI_PROVIDER": "ollama",
            "AI_ENDPOINT": "http://localhost:11434",
            "AI_MODEL": "mistral",
        }
    )
    with patch("core.mistral_client.requests.post", side_effect=requests.exceptions.Timeout("timed out")):
        with pytest.raises(AITimeoutError):
            call_mistral("system", "hello", settings=ollama_cfg)

    # HuggingFace 401 raises AIAuthenticationError
    hf_cfg = load_settings(
        overrides={
            "APP_ENV": "development",
            "DEMO_MODE": "false",
            "AI_PROVIDER": "huggingface",
            "AI_MODEL": "mistralai/Mistral-7B-Instruct-v0.3",
            "AI_API_KEY": "hf_valid_looking_key_123456",
        }
    )
    bad_auth_resp = Mock(status_code=401)
    with patch("core.mistral_client.requests.post", return_value=bad_auth_resp):
        with pytest.raises(AIAuthenticationError):
            call_mistral("system", "hello", settings=hf_cfg)

    # Invalid JSON payload raises AIProviderError
    bad_json_resp = Mock(status_code=200)
    bad_json_resp.json.return_value = {"unexpected": "shape"}
    with patch("core.mistral_client.requests.post", return_value=bad_json_resp):
        with pytest.raises(AIProviderError):
            call_mistral("system", "hello", settings=ollama_cfg)


# ── 5. Repository Allowlist Validation ────────────────────────────────────────

def test_repository_allowlist_valid_and_rejected_identities():
    allowlist = load_repository_allowlist()
    assert set(allowlist.by_slug().keys()) == {
        "pallets/click",
        "colinhacks/zod",
        "open-source-parsers/jsoncpp",
    }

    click_cfg = validate_repository_identity("pallets/click", allowlist=allowlist)
    assert click_cfg.canonical_url == "https://github.com/pallets/click.git"
    assert click_cfg.language == "python"

    zod_cfg = validate_repository_identity(
        "https://github.com/colinhacks/zod.git", allowlist=allowlist
    )
    assert zod_cfg.slug == "colinhacks/zod"

    jsoncpp_cfg = validate_repository_identity(
        "https://github.com/open-source-parsers/jsoncpp", allowlist=allowlist
    )
    assert jsoncpp_cfg.language == "cpp"

    # Reject arbitrary or deceptive URLs
    rejected_inputs = [
        "pallets/flask",
        "django/django",
        "https://github.com/attacker/click.git",
        "https://evil.example.com/pallets/click.git",
        "http://github.com/pallets/click.git",
        "https://user@github.com/pallets/click.git",
        "https://github.com/pallets/click/extra",
        "ssh://git@github.com/pallets/click.git",
        "",
    ]
    for bad in rejected_inputs:
        with pytest.raises(AllowlistError):
            validate_repository_identity(bad, allowlist=allowlist)


# ── 6. Workspace Isolation, Path Traversal & Symlink Rejection ────────────────

def test_path_manager_containment_traversal_and_symlinks(tmp_path: Path):
    pm = PathManager(
        data_root=tmp_path / "data",
        workspace_root=tmp_path / "data" / "workspaces",
        artifact_storage_root=tmp_path / "data" / "artifacts",
        temp_root=tmp_path / "data" / "tmp",
    )
    pm.ensure_base_directories()

    proj_dir = pm.get_project_workspace("proj-123", create=True)
    assert proj_dir.is_dir()
    assert proj_dir.is_relative_to(pm.workspace_root)

    # Path traversal rejections
    for bad_rel in (
        "../outside",
        "sub/../../outside",
        "/etc/passwd",
        "C:\\Windows\\System32",
        "bad\x00name",
        "..",
    ):
        with pytest.raises(PathSecurityError):
            pm.resolve_within(pm.workspace_root, bad_rel)

    with pytest.raises(PathSecurityError):
        validate_filename("CON.txt")
    with pytest.raises(PathSecurityError):
        validate_filename("../evil.py")

    # Symlink / junction escape test (real OS symlink when permitted, plus deterministic boundary check)
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    outside_file = outside_dir / "outside_secret.txt"
    outside_file.write_text("secret", encoding="utf-8")
    escape_link = proj_dir / "escape_link"
    try:
        escape_link.symlink_to(outside_file)
        with pytest.raises(PathSecurityError):
            pm.resolve_within(pm.workspace_root, "projects", "proj-123", "escape_link")
        with pytest.raises(PathSecurityError):
            pm.resolve_within(
                pm.workspace_root,
                "projects",
                "proj-123",
                "escape_link",
                allow_symlinks=True,
            )
    except OSError:
        pass

    # Deterministic symlink escape detection boundary tests (run on all OS/sandbox profiles)
    fake_link_path = proj_dir / "simulated_symlink"
    fake_link_path.write_text("x", encoding="utf-8")
    with patch.object(Path, "is_symlink", return_value=True):
        with pytest.raises(PathSecurityError):
            pm.resolve_within(pm.workspace_root, "projects", "proj-123", "simulated_symlink")
    orig_resolve = Path.resolve

    def _mock_resolve(self: Path, strict: bool = False) -> Path:
        if self == fake_link_path:
            return outside_file.resolve(strict=False)
        return orig_resolve(self, strict=strict)

    with (
        patch.object(Path, "is_symlink", autospec=True, side_effect=lambda p: p == fake_link_path),
        patch.object(Path, "resolve", autospec=True, side_effect=_mock_resolve),
    ):
        with pytest.raises(PathSecurityError, match="Symlink escape"):
            pm.resolve_within(
                pm.workspace_root,
                "projects",
                "proj-123",
                "simulated_symlink",
                allow_symlinks=True,
            )

    # Temp cleanup boundary enforcement
    temp_job = pm.get_temp_dir("job-1", create=True)
    assert pm.cleanup_temp_dir(temp_job) is True
    with pytest.raises(PathSecurityError):
        pm.cleanup_temp_dir(pm.temp_root)
    with pytest.raises(PathSecurityError):
        pm.cleanup_temp_dir(tmp_path)


# ── 7. Structured Logging & Request-ID Correlation Middleware ─────────────────

def test_request_id_middleware_and_log_correlation(tmp_path: Path, capsys):
    cfg = load_settings(
        overrides={
            "APP_ENV": "test",
            "DEMO_MODE": "true",
            "GITLAB_MOCK": "true",
            "LOG_FORMAT": "json",
            "LOG_LEVEL": "INFO",
            "DATA_ROOT": str(tmp_path / "app_data"),
            "DATABASE_URL": f"sqlite:///{(tmp_path / 'test_reqid.db').as_posix()}",
        }
    )
    setup_logging(cfg)
    app = create_app(cfg)

    from core.config import get_settings
    from core.database import configure_database

    try:
        with TestClient(app) as client:
            # Provided valid X-Request-ID is echoed back
            r1 = client.get("/health", headers={"X-Request-ID": "req-corr-001"})
            assert r1.status_code == 200
            assert r1.headers["X-Request-ID"] == "req-corr-001"

            # Invalid X-Request-ID is replaced with a fresh generated UUID hex
            r2 = client.get("/health", headers={"X-Request-ID": "bad id with spaces!!"})
            assert r2.status_code == 200
            assert r2.headers["X-Request-ID"] != "bad id with spaces!!"
            assert len(r2.headers["X-Request-ID"]) == 32

            # Sensitive log message emitted inside logger gets redacted
            logging.getLogger("phase1.test").info(
                "Testing header Authorization: Bearer secret_token_xyz_123456"
            )
    finally:
        base_cfg = get_settings()
        configure_database(base_cfg)
        setup_logging(base_cfg)

    captured = capsys.readouterr().out
    assert "secret_token_xyz_123456" not in captured
    assert REDACTED in captured

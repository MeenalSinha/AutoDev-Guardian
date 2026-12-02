"""Tests for Phase 16 SecretScanner (THR-06) copy-only redaction and blocking."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.config import load_settings, reset_settings_cache
from services.secret_scanner import SecretScanner


def test_secret_scanner_copy_redaction_and_blocking(tmp_path: Path) -> None:
    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{(tmp_path / 's.db').as_posix()}",
            "data_root": (tmp_path / "data").as_posix(),
            "jwt_secret_key": "phase16-secret-scanner-test-key-32chars!",
            "evidence_extra_secret_patterns": [r"CUSTOM_TOKEN_[A-Z0-9]{8}"],
        }
    )
    try:
        staging = tmp_path / "staging"
        staging.mkdir()

        (staging / "changelog.md").write_text(
            "- Added basic support for bash completion.\n",
            encoding="utf-8",
        )
        # Copy containing API keys, JWT, DSN credentials, Authorization header, custom token
        (staging / "log.txt").write_text(
            "postgres://admin:supersecretpw@db.internal:5432/rtf\n"
            "Authorization: Bearer abcdefghijklmnop123456\n"
            "ghp_0123456789abcdef0123456789abcdef\n"
            "CUSTOM_TOKEN_ABCD1234\n",
            encoding="utf-8",
        )
        (staging / "config.json").write_text(
            json.dumps(
                {
                    "database_url": "postgresql://u:mypassword@host/db",
                    "api_key": "sk-testsecretvalue1234567890",
                    "safe_key": "ok",
                }
            ),
            encoding="utf-8",
        )

        scanner = SecretScanner(settings=cfg)
        rep = scanner.scan_and_redact_directory(staging)
        assert rep.blocked is False
        assert rep.passed is True
        assert rep.redacted_files == 2
        assert rep.extra_patterns_count == 1

        scrubbed_log = (staging / "log.txt").read_text(encoding="utf-8")
        assert "supersecretpw" not in scrubbed_log
        assert "abcdefghijklmnop123456" not in scrubbed_log
        assert "ghp_" not in scrubbed_log
        assert "CUSTOM_TOKEN_ABCD1234" not in scrubbed_log
        assert "[REDACTED]" in scrubbed_log
        assert (staging / "changelog.md").read_text(encoding="utf-8") == "- Added basic support for bash completion.\n"

        scrubbed_json = json.loads((staging / "config.json").read_text(encoding="utf-8"))
        assert scrubbed_json["database_url"] == "postgresql://u:***@host/db"
        assert scrubbed_json["api_key"] == "[REDACTED]"
        assert scrubbed_json["safe_key"] == "ok"

        # Idempotent second pass detects zero leftover secrets
        rep2 = scanner.scan_and_redact_directory(staging)
        assert rep2.passed is True
        assert rep2.redacted_files == 0

        # Forbidden filename (.pem / .env) must BLOCK export
        (staging / "deploy.pem").write_text("dummy", encoding="utf-8")
        rep_blocked = scanner.scan_and_redact_directory(staging)
        assert rep_blocked.blocked is True
        assert rep_blocked.passed is False
        assert "deploy.pem" in rep_blocked.blocked_files
    finally:
        reset_settings_cache()

"""Unit tests for Phase 14 HarborCommandBuilder, HarborVersionChecker, and HarborTrialExecutor."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.config import Settings
from services.harbor_validator import (
    HarborCommandBuilder,
    HarborTrialExecutor,
    HarborValidationError,
    HarborVersionChecker,
)


def _make_min_task_dir(tmp_path: Path) -> Path:
    tdir = tmp_path / "task_pkg"
    tdir.mkdir(parents=True)
    (tdir / "task.toml").write_text('version = "1.4"\n', encoding="utf-8")
    return tdir


def test_command_builder_constructs_strict_nop_and_oracle_argv(tmp_path: Path) -> None:
    tdir = _make_min_task_dir(tmp_path)
    out_dir = tmp_path / "out_attempt_1"
    builder = HarborCommandBuilder(settings=Settings())

    for mode in ("nop", "oracle"):
        spec = builder.build_run_command(
            cli_executable="harbor",
            task_dir=tdir,
            mode=mode,
            out_base_dir=out_dir,
            run_name=f"rtf_job_{mode}_a1",
        )
        assert spec.argv[0] == "harbor"
        assert spec.argv[1] == "run"
        assert "-p" in spec.argv and str(tdir.resolve()) in spec.argv
        assert "-a" in spec.argv and spec.argv[spec.argv.index("-a") + 1] == mode
        assert "-k" in spec.argv and spec.argv[spec.argv.index("-k") + 1] == "1"
        assert "--no-delete" in spec.argv
        assert "-y" in spec.argv
        assert "--job-name" in spec.argv


def test_command_builder_strips_sensitive_env_vars_and_blocks_bad_inputs(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("JWT_SECRET_KEY", "super-secret-jwt")
    monkeypatch.setenv("AI_API_KEY", "sk-secret-ai")
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@host/db")
    monkeypatch.setenv("REDIS_URL", "redis://:secret@redis:6379/0")

    monkeypatch.setenv("RTF_DOCKER_ENDPOINT", "tcp://harbor-docker-proxy:2375")

    tdir = _make_min_task_dir(tmp_path)
    builder = HarborCommandBuilder(settings=Settings())
    env = builder.build_allowlisted_env()
    assert "JWT_SECRET_KEY" not in env
    assert "AI_API_KEY" not in env
    assert "DATABASE_URL" not in env
    assert "REDIS_URL" not in env
    assert env.get("DOCKER_HOST") == "tcp://harbor-docker-proxy:2375"

    with pytest.raises(HarborValidationError):
        builder.build_run_command(
            cli_executable="harbor",
            task_dir=tdir,
            mode="codex",
            out_base_dir=tmp_path / "out",
            run_name="valid_name",
        )
    with pytest.raises(HarborValidationError):
        builder.build_run_command(
            cli_executable="harbor",
            task_dir=tmp_path / "missing_dir",
            mode="nop",
            out_base_dir=tmp_path / "out",
            run_name="valid_name",
        )
    with pytest.raises(HarborValidationError):
        builder.build_run_command(
            cli_executable="harbor",
            task_dir=tdir,
            mode="nop",
            out_base_dir=tmp_path / "out",
            run_name="bad;rm -rf /",
        )


def test_version_checker_rejects_unsupported_cli_version(tmp_path: Path) -> None:
    checker = HarborVersionChecker(settings=Settings(harbor_expected_cli_version_prefix="0.25"))
    with patch("shutil.which", return_value="/usr/bin/harbor"), patch(
        "subprocess.run"
    ) as mock_run:
        mock_run.return_value.returncode = 0
        mock_run.return_value.stdout = "0.99.0\n"
        mock_run.return_value.stderr = ""
        info = checker.check(require_docker=False)
        assert info.compatible is False
        assert any("0.99.0" in e for e in info.errors)


def test_executor_enforces_timeout_and_cancellation_with_shell_false(tmp_path: Path) -> None:
    tdir = _make_min_task_dir(tmp_path)
    out_dir = tmp_path / "exec_out"
    builder = HarborCommandBuilder(settings=Settings())
    spec = builder.build_run_command(
        cli_executable=sys.executable,
        task_dir=tdir,
        mode="nop",
        out_base_dir=out_dir,
        run_name="exec_test_run",
    )
    # Replace argv with a tiny Python sleep script to deterministically test timeout + cancellation without shell
    spec.argv = [sys.executable, "-c", "import time; time.sleep(5)"]

    executor = HarborTrialExecutor(settings=Settings())
    timed = executor.execute(spec, timeout_sec=1)
    assert timed.timed_out is True
    assert timed.cancelled is False

    calls = {"n": 0}

    def _cancel_after_tick() -> bool:
        calls["n"] += 1
        return calls["n"] >= 2

    cancelled = executor.execute(spec, timeout_sec=10, cancel_check=_cancel_after_tick)
    assert cancelled.cancelled is True

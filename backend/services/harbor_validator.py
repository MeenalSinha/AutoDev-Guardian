"""Automated Harbor 0.25.x NOP & ORACLE Validation Engine (Phase 14 / Stages 13-14)."""
from __future__ import annotations

import importlib.metadata as importlib_meta
import json
import math
import os
import re
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import docker
import harbor as _harbor_sdk
from harbor.models.task.config import TaskConfig
from harbor.models.task.task import Task as HarborSDKTask
from sqlalchemy.orm import Session

from core.artifacts import ArtifactStore
from core.config import Settings, get_settings
from core.models import HarborTask, ValidationRun
from core.path_manager import PathManager
from core.repo_allowlist import validate_repository_identity
from core.repositories import TaskRepository
from services.harbor_container_cleanup import (
    CLEANUP_PENDING,
    ContainerCleanupReport,
    HarborContainerCleanup,
)

_SAFE_ENV_KEYS = (
    "PATH",
    "HOME",
    "USERPROFILE",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "WINDIR",
    "PROGRAMDATA",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "PROGRAMW6432",
    "COMSPEC",
    "PATHEXT",
    "TMPDIR",
    "TEMP",
    "TMP",
    "LOCALAPPDATA",
    "APPDATA",
    "DOCKER_HOST",
    "DOCKER_CERT_PATH",
    "DOCKER_TLS_VERIFY",
    "DOCKER_CONFIG",
    "DOCKER_CONTEXT",
    "HARBOR_CACHE_DIR",
    "LANG",
    "LC_ALL",
)

_COLLECTION_ERROR_RE = re.compile(
    r"(?:ERROR collecting|Interrupted:\s+\d+\s+errors?\s+during collection|collected 0 items)",
    re.IGNORECASE,
)


class HarborValidationError(RuntimeError):
    """Raised when Harbor preflight, execution, or validation fails."""


@dataclass
class HarborEnvironmentInfo:
    dist_version: str
    sdk_version: str
    cli_executable: str
    cli_version: str
    docker_available: bool
    docker_version: str = ""
    compatible: bool = False
    errors: list[str] = field(default_factory=list)


@dataclass
class HarborCommandSpec:
    argv: list[str]
    sanitized_command: str
    cwd: Path
    env: dict[str, str]
    task_dir: Path
    out_base_dir: Path
    run_name: str
    mode: str


@dataclass
class HarborSubprocessOutcome:
    exit_code: int
    timed_out: bool
    cancelled: bool
    duration_sec: float
    stdout_path: Path
    stderr_path: Path
    stdout_bytes: bytes
    stderr_bytes: bytes
    infrastructure_error: bool = False
    error_message: Optional[str] = None


@dataclass
class ParsedHarborTrial:
    valid_json: bool
    trial_dir: Optional[Path] = None
    trial_name: Optional[str] = None
    harbor_trial_id: Optional[str] = None
    reward: Optional[float] = None
    reward_raw: Any = None
    exception_type: Optional[str] = None
    exception_message: Optional[str] = None
    result_json_bytes: bytes = b""
    test_stdout_bytes: bytes = b""
    test_stderr_bytes: bytes = b""
    trial_log_bytes: bytes = b""
    verifier_details: dict[str, Any] = field(default_factory=dict)
    parse_errors: list[str] = field(default_factory=list)


@dataclass
class RewardVerdict:
    status: str  # passed | failed | crashed
    passed: bool
    reward: Optional[float]
    failure_case: Optional[str] = None
    reason: Optional[str] = None


@dataclass
class HarborTaskValidationOutcome:
    harbor_task_id: str
    task_slug: str
    task_version: int
    mode: str
    status: str
    passed: bool
    reward: Optional[float]
    exception_type: Optional[str]
    failure_case: Optional[str]
    reason: Optional[str]
    validation_run_id: str
    harbor_run_id: str
    harbor_trial_id: Optional[str]
    cleanup_report: ContainerCleanupReport
    output_dir: Path


class HarborVersionChecker:
    """Checks installed Harbor CLI/SDK 0.25.x versions, TaskConfig schema, and Docker daemon."""

    def __init__(self, *, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()

    def check(self, *, require_docker: bool = True) -> HarborEnvironmentInfo:
        errors: list[str] = []
        prefix = str(self.settings.harbor_expected_cli_version_prefix).strip()
        if not prefix.endswith("."):
            dot_prefix = f"{prefix}."
        else:
            dot_prefix = prefix

        try:
            dist_version = importlib_meta.version("harbor")
        except Exception as exc:
            dist_version = "missing"
            errors.append(f"Harbor package distribution missing: {exc}")

        sdk_version = str(getattr(_harbor_sdk, "__version__", "unknown"))
        if not (dist_version.startswith(dot_prefix) or dist_version == prefix):
            errors.append(f"Harbor distribution version '{dist_version}' is outside expected '{prefix}.x'.")
        if not (sdk_version.startswith(dot_prefix) or sdk_version == prefix):
            errors.append(f"Harbor SDK version '{sdk_version}' is outside expected '{prefix}.x'.")
        if dist_version != sdk_version and dist_version != "missing":
            errors.append(f"Harbor distribution '{dist_version}' != SDK '{sdk_version}'.")

        cli_req = self.settings.harbor_cli_executable
        cli_resolved = shutil.which(cli_req) if not Path(cli_req).is_absolute() else (cli_req if Path(cli_req).is_file() else None)
        cli_version = "missing"
        if not cli_resolved:
            errors.append(f"Harbor CLI executable '{cli_req}' not found on PATH.")
        else:
            try:
                proc = subprocess.run(
                    [cli_resolved, "--version"],
                    capture_output=True,
                    text=True,
                    timeout=self.settings.harbor_lint_timeout_sec,
                    shell=False,
                    check=False,
                )
                cli_version = (proc.stdout or proc.stderr or "").strip() or "unknown"
                if proc.returncode != 0:
                    errors.append(f"Harbor CLI --version exited with {proc.returncode}: {cli_version}")
                elif not (cli_version.startswith(dot_prefix) or cli_version == prefix):
                    errors.append(f"Harbor CLI version '{cli_version}' does not match expected '{prefix}.x'.")
                elif sdk_version != "unknown" and cli_version != sdk_version:
                    errors.append(f"Harbor CLI version '{cli_version}' != SDK '{sdk_version}'.")
            except Exception as exc:
                errors.append(f"Failed executing '{cli_resolved} --version': {exc}")

        docker_ok = False
        docker_ver = ""
        if require_docker:
            try:
                client = (
                    docker.DockerClient(base_url=self.settings.docker_endpoint)
                    if self.settings.docker_endpoint
                    else docker.from_env()
                )
                try:
                    info = client.version()
                    docker_ver = str(info.get("Version") or "")
                    docker_ok = bool(client.ping())
                finally:
                    client.close()
            except Exception as exc:
                errors.append(f"Docker daemon unreachable for Harbor validation: {exc}")

        compatible = len(errors) == 0 and (docker_ok or not require_docker)
        return HarborEnvironmentInfo(
            dist_version=dist_version,
            sdk_version=sdk_version,
            cli_executable=str(cli_resolved or cli_req),
            cli_version=cli_version,
            docker_available=docker_ok,
            docker_version=docker_ver,
            compatible=compatible,
            errors=errors,
        )


class HarborCommandBuilder:
    """Builds strict, non-shell Harbor `run` commands with allowlisted environment isolation."""

    def __init__(self, *, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()

    def build_allowlisted_env(self) -> dict[str, str]:
        env: dict[str, str] = {}
        for key in _SAFE_ENV_KEYS:
            val = os.environ.get(key)
            if val is not None:
                env[key] = val
        if self.settings.docker_endpoint:
            env["DOCKER_HOST"] = str(self.settings.docker_endpoint)
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["NO_COLOR"] = "1"
        return env

    def build_run_command(
        self,
        *,
        cli_executable: str,
        task_dir: Path,
        mode: str,
        out_base_dir: Path,
        run_name: str,
    ) -> HarborCommandSpec:
        if mode not in ("nop", "oracle"):
            raise HarborValidationError(f"Unsupported Harbor validation mode '{mode}'; expected 'nop' or 'oracle'.")
        if "\x00" in str(task_dir) or "\x00" in str(out_base_dir):
            raise HarborValidationError("NUL byte prohibited in Harbor paths.")
        resolved_task = task_dir.resolve(strict=False)
        if not resolved_task.is_dir() or not (resolved_task / "task.toml").is_file():
            raise HarborValidationError(f"Invalid Harbor task directory '{task_dir}': missing directory or task.toml.")
        if not re.fullmatch(r"[A-Za-z0-9._-]{3,96}", run_name):
            raise HarborValidationError(f"Unsafe Harbor run_name '{run_name}'.")

        resolved_out = out_base_dir.resolve(strict=False)
        argv = [
            cli_executable,
            "run",
            "-p",
            str(resolved_task),
            "-a",
            mode,
            "-k",
            "1",
            "-o",
            str(resolved_out),
            "--job-name",
            run_name,
            "--no-delete",
            "-y",
        ]
        return HarborCommandSpec(
            argv=argv,
            sanitized_command=" ".join(argv),
            cwd=resolved_out,
            env=self.build_allowlisted_env(),
            task_dir=resolved_task,
            out_base_dir=resolved_out,
            run_name=run_name,
            mode=mode,
        )


class HarborTrialExecutor:
    """Executes a Harbor CLI trial with bounded file output, timeouts, and cancellation."""

    def __init__(self, *, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()

    def execute(
        self,
        spec: HarborCommandSpec,
        *,
        timeout_sec: int,
        cancel_check: Optional[Callable[[], bool]] = None,
        heartbeat_callback: Optional[Callable[[], None]] = None,
    ) -> HarborSubprocessOutcome:
        spec.out_base_dir.mkdir(parents=True, exist_ok=True)
        stdout_path = spec.out_base_dir / "cli_stdout.log"
        stderr_path = spec.out_base_dir / "cli_stderr.log"

        start = time.monotonic()
        timed_out = False
        cancelled = False
        infra_err = False
        err_msg: Optional[str] = None
        exit_code = -1

        try:
            with stdout_path.open("wb") as out_f, stderr_path.open("wb") as err_f:
                popen_kwargs: dict[str, Any] = {
                    "cwd": str(spec.cwd),
                    "env": spec.env,
                    "stdout": out_f,
                    "stderr": err_f,
                    "shell": False,
                }
                if os.name == "nt":
                    popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                else:
                    popen_kwargs["start_new_session"] = True

                proc = subprocess.Popen(spec.argv, **popen_kwargs)
                last_hb = start
                while True:
                    rc = proc.poll()
                    now = time.monotonic()
                    if rc is not None:
                        exit_code = int(rc)
                        break
                    if cancel_check and cancel_check():
                        cancelled = True
                        self._terminate_proc(proc)
                        exit_code = -15
                        err_msg = "Cancelled during Harbor trial execution."
                        break
                    if now - start > float(timeout_sec):
                        timed_out = True
                        infra_err = True
                        self._terminate_proc(proc)
                        exit_code = -9
                        err_msg = f"Harbor {spec.mode} trial timed out after {timeout_sec}s."
                        break
                    if heartbeat_callback and (now - last_hb >= 15.0):
                        heartbeat_callback()
                        last_hb = now
                    time.sleep(0.5)
        except OSError as exc:
            infra_err = True
            err_msg = f"Failed spawning Harbor CLI '{spec.argv[0]}': {exc}"

        max_bytes = int(self.settings.harbor_max_log_bytes)
        stdout_bytes = stdout_path.read_bytes()[:max_bytes] if stdout_path.is_file() else b""
        stderr_bytes = stderr_path.read_bytes()[:max_bytes] if stderr_path.is_file() else b""

        return HarborSubprocessOutcome(
            exit_code=exit_code,
            timed_out=timed_out,
            cancelled=cancelled,
            duration_sec=round(time.monotonic() - start, 3),
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            stdout_bytes=stdout_bytes,
            stderr_bytes=stderr_bytes,
            infrastructure_error=infra_err,
            error_message=err_msg,
        )

    @staticmethod
    def _terminate_proc(proc: subprocess.Popen[Any]) -> None:
        try:
            if os.name != "nt":
                import signal

                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            else:
                proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                if os.name != "nt":
                    import signal

                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                else:
                    proc.kill()
            except Exception:
                pass


class HarborResultParser:
    """Strictly parses Harbor `result.json` + trial verifier outputs from a unique run directory."""

    def __init__(self, *, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()

    @staticmethod
    def _extract_numeric_reward(rewards_map: Any) -> tuple[Optional[float], Any, list[str]]:
        errs: list[str] = []
        if not isinstance(rewards_map, dict) or not rewards_map:
            return None, rewards_map, ["Missing or empty verifier_result.rewards."]
        if "reward" in rewards_map:
            raw_val = rewards_map["reward"]
        else:
            raw_val = next(iter(rewards_map.values()))
        if raw_val is None:
            return None, raw_val, ["Reward value is null."]
        if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
            return None, raw_val, [f"Non-numeric reward value: {raw_val!r}."]
        fval = float(raw_val)
        if not math.isfinite(fval):
            return None, raw_val, [f"Non-finite reward value: {raw_val!r}."]
        return fval, raw_val, errs

    def parse_run_output(self, *, out_base_dir: Path, run_name: str) -> ParsedHarborTrial:
        run_dir = out_base_dir / run_name
        if not run_dir.is_dir():
            return ParsedHarborTrial(
                valid_json=False,
                parse_errors=[f"Expected Harbor run output directory missing: '{run_dir}'."],
            )

        # Locate trial directories under run_dir that contain trial result.json (not top-level job result.json)
        trial_results: list[Path] = []
        for child in sorted(run_dir.iterdir()):
            if child.is_dir():
                cand = child / "result.json"
                if cand.is_file():
                    trial_results.append(cand)

        if len(trial_results) > 1:
            return ParsedHarborTrial(
                valid_json=False,
                parse_errors=[
                    f"Expected exactly 1 trial result for -k 1 under '{run_dir}', found {len(trial_results)}."
                ],
            )

        if len(trial_results) == 0:
            # Check if top-level job result.json recorded an environment/job error
            job_res_path = run_dir / "result.json"
            if job_res_path.is_file():
                raw_bytes = job_res_path.read_bytes()[: int(self.settings.harbor_max_result_json_bytes)]
                return ParsedHarborTrial(
                    valid_json=False,
                    result_json_bytes=raw_bytes,
                    parse_errors=[f"No trial result.json produced inside '{run_dir}' (job-level error only)."],
                )
            return ParsedHarborTrial(
                valid_json=False,
                parse_errors=[f"No trial result.json found inside '{run_dir}'."],
            )

        res_path = trial_results[0]
        trial_dir = res_path.parent
        raw_bytes = res_path.read_bytes()
        max_res_bytes = int(self.settings.harbor_max_result_json_bytes)
        if len(raw_bytes) > max_res_bytes:
            return ParsedHarborTrial(
                valid_json=False,
                trial_dir=trial_dir,
                trial_name=trial_dir.name,
                result_json_bytes=raw_bytes[:max_res_bytes],
                parse_errors=[f"result.json exceeds harbor_max_result_json_bytes ({max_res_bytes})."],
            )
        if not raw_bytes.strip():
            return ParsedHarborTrial(
                valid_json=False,
                trial_dir=trial_dir,
                trial_name=trial_dir.name,
                parse_errors=["Trial result.json is empty."],
            )

        try:
            data = json.loads(
                raw_bytes.decode("utf-8"),
                parse_constant=lambda c: (_ for _ in ()).throw(ValueError(f"Invalid JSON constant {c}")),
            )
        except Exception as exc:
            return ParsedHarborTrial(
                valid_json=False,
                trial_dir=trial_dir,
                trial_name=trial_dir.name,
                result_json_bytes=raw_bytes,
                parse_errors=[f"Malformed trial result.json: {exc}"],
            )

        if not isinstance(data, dict):
            return ParsedHarborTrial(
                valid_json=False,
                trial_dir=trial_dir,
                trial_name=trial_dir.name,
                result_json_bytes=raw_bytes,
                parse_errors=["Trial result.json root must be a JSON object."],
            )

        trial_name = str(data.get("trial_name") or trial_dir.name)
        trial_id = str(data.get("id") or trial_name)

        max_log = int(self.settings.harbor_max_log_bytes)
        test_stdout_path = trial_dir / "verifier" / "test-stdout.txt"
        test_stderr_path = trial_dir / "verifier" / "test-stderr.txt"
        trial_log_path = trial_dir / "trial.log"
        details_path = trial_dir / "verifier" / "verifier_details.json"

        test_stdout_bytes = test_stdout_path.read_bytes()[:max_log] if test_stdout_path.is_file() else b""
        test_stderr_bytes = test_stderr_path.read_bytes()[:max_log] if test_stderr_path.is_file() else b""
        trial_log_bytes = trial_log_path.read_bytes()[:max_log] if trial_log_path.is_file() else b""
        verifier_details: dict[str, Any] = {}
        if details_path.is_file():
            try:
                verifier_details = json.loads(details_path.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                verifier_details = {}

        exc_info = data.get("exception_info")
        exc_type: Optional[str] = None
        exc_msg: Optional[str] = None
        if isinstance(exc_info, dict):
            exc_type = str(exc_info.get("exception_type") or "HarborTrialException")
            exc_msg = str(exc_info.get("exception_message") or "")

        v_res = data.get("verifier_result")
        reward: Optional[float] = None
        reward_raw: Any = None
        parse_errs: list[str] = []
        if v_res is None:
            if exc_type is None:
                parse_errs.append("Missing verifier_result in trial result.json.")
        elif not isinstance(v_res, dict):
            parse_errs.append("Invalid verifier_result type in trial result.json.")
        else:
            reward, reward_raw, r_errs = self._extract_numeric_reward(v_res.get("rewards"))
            parse_errs.extend(r_errs)

        if not test_stdout_path.is_file():
            parse_errs.append("Missing verifier/test-stdout.txt in Harbor trial output.")

        return ParsedHarborTrial(
            valid_json=True,
            trial_dir=trial_dir,
            trial_name=trial_name,
            harbor_trial_id=trial_id,
            reward=reward,
            reward_raw=reward_raw,
            exception_type=exc_type,
            exception_message=exc_msg,
            result_json_bytes=raw_bytes,
            test_stdout_bytes=test_stdout_bytes,
            test_stderr_bytes=test_stderr_bytes,
            trial_log_bytes=trial_log_bytes,
            verifier_details=verifier_details,
            parse_errors=parse_errs,
        )


class HarborRewardValidator:
    """Evaluates parsed Harbor NOP / ORACLE outcomes strictly against benchmark rules."""

    @staticmethod
    def evaluate(
        *,
        mode: str,
        subproc: HarborSubprocessOutcome,
        parsed: ParsedHarborTrial,
    ) -> RewardVerdict:
        if subproc.cancelled:
            return RewardVerdict(
                status="crashed",
                passed=False,
                reward=None,
                failure_case="cancelled",
                reason=subproc.error_message or "Harbor trial cancelled.",
            )
        if subproc.infrastructure_error or subproc.timed_out:
            return RewardVerdict(
                status="crashed",
                passed=False,
                reward=None,
                failure_case="infrastructure_crash",
                reason=subproc.error_message or "Harbor subprocess infrastructure/timeout error.",
            )
        if not parsed.valid_json or parsed.exception_type is not None:
            return RewardVerdict(
                status="crashed",
                passed=False,
                reward=None,
                failure_case="harbor_exception",
                reason=(
                    f"{parsed.exception_type}: {parsed.exception_message}"
                    if parsed.exception_type
                    else "; ".join(parsed.parse_errors)
                ),
            )
        if parsed.verifier_details.get("crashed") is True or parsed.reward is None:
            return RewardVerdict(
                status="crashed",
                passed=False,
                reward=None,
                failure_case="verifier_crash",
                reason="; ".join(parsed.parse_errors) or "Verifier reported crash / null reward.",
            )

        stdout_text = parsed.test_stdout_bytes.decode("utf-8", errors="replace")
        if _COLLECTION_ERROR_RE.search(stdout_text):
            return RewardVerdict(
                status="crashed",
                passed=False,
                reward=None,
                failure_case="test_collection_error",
                reason="Pytest collection error detected in test-stdout.txt.",
            )

        reward = float(parsed.reward)
        f2p_rc = parsed.verifier_details.get("f2p_exit_code")
        p2p_rc = parsed.verifier_details.get("p2p_exit_code")

        if mode == "nop":
            # Must verify BOTH reward == 0.0 AND regression tests passed while feature tests failed cleanly
            if p2p_rc is not None and int(p2p_rc) != 0:
                if int(p2p_rc) >= 2:
                    return RewardVerdict(
                        status="crashed",
                        passed=False,
                        reward=None,
                        failure_case="regression_collection_crash",
                        reason=f"Baseline regression suite exited with error rc={p2p_rc} during NOP.",
                    )
                return RewardVerdict(
                    status="failed",
                    passed=False,
                    reward=reward,
                    failure_case="Case_C_regression_failed",
                    reason=f"Baseline regression tests failed during NOP (p2p_exit_code={p2p_rc}).",
                )
            if reward == 0.0:
                if parsed.parse_errors:
                    return RewardVerdict(
                        status="crashed",
                        passed=False,
                        reward=None,
                        failure_case="missing_verifier_evidence",
                        reason="; ".join(parsed.parse_errors),
                    )
                return RewardVerdict(status="passed", passed=True, reward=0.0)
            if reward > 0.0:
                return RewardVerdict(
                    status="failed",
                    passed=False,
                    reward=reward,
                    failure_case="Case_A_feature_already_exists_or_weak_tests",
                    reason=f"Expected NOP reward == 0.0, got {reward}.",
                )
            return RewardVerdict(
                status="failed",
                passed=False,
                reward=reward,
                failure_case="Case_B_invalid_nop_reward",
                reason=f"Unexpected NOP reward {reward}.",
            )

        # ORACLE mode: exact 1.0 required, zero regression failures, clean stdout
        if p2p_rc is not None and int(p2p_rc) != 0:
            if int(p2p_rc) >= 2:
                return RewardVerdict(
                    status="crashed",
                    passed=False,
                    reward=None,
                    failure_case="regression_collection_crash",
                    reason=f"Regression suite exited with error rc={p2p_rc} during ORACLE.",
                )
            return RewardVerdict(
                status="failed",
                passed=False,
                reward=0.0,
                failure_case="regression_failed",
                reason=f"ORACLE regression tests failed (p2p_exit_code={p2p_rc}).",
            )
        if reward == 1.0 and (f2p_rc is None or int(f2p_rc) == 0):
            if parsed.parse_errors:
                return RewardVerdict(
                    status="crashed",
                    passed=False,
                    reward=None,
                    failure_case="missing_verifier_evidence",
                    reason="; ".join(parsed.parse_errors),
                )
            return RewardVerdict(status="passed", passed=True, reward=1.0)
        return RewardVerdict(
            status="failed",
            passed=False,
            reward=reward,
            failure_case="oracle_feature_failure",
            reason=f"Expected ORACLE reward == 1.0, got {reward} (f2p_rc={f2p_rc}).",
        )


class HarborValidator:
    """Orchestrates genuine Harbor 0.25.x NOP & ORACLE execution, artifacts, cleanup & persistence."""

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        version_checker: Optional[HarborVersionChecker] = None,
        command_builder: Optional[HarborCommandBuilder] = None,
        executor: Optional[HarborTrialExecutor] = None,
        parser: Optional[HarborResultParser] = None,
        cleanup: Optional[HarborContainerCleanup] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.version_checker = version_checker or HarborVersionChecker(settings=self.settings)
        self.command_builder = command_builder or HarborCommandBuilder(settings=self.settings)
        self.executor = executor or HarborTrialExecutor(settings=self.settings)
        self.parser = parser or HarborResultParser(settings=self.settings)
        self.cleanup = cleanup or HarborContainerCleanup(settings=self.settings)

    def _preflight_task(self, task: HarborTask) -> tuple[Path, dict[str, Any]]:
        if not task.lint_passed or task.status != "packaged":
            raise HarborValidationError(
                f"HarborTask '{task.task_slug}' is not lint_passed/packaged (status={task.status})."
            )
        if not task.package_dir:
            raise HarborValidationError(f"HarborTask '{task.task_slug}' has no package_dir.")
        task_dir = Path(task.package_dir)
        if not task_dir.is_dir():
            raise HarborValidationError(f"HarborTask directory missing: '{task_dir}'.")
        if not HarborSDKTask.is_valid_dir(task_dir, disable_verification=False):
            raise HarborValidationError(f"Harbor SDK validation failed for '{task_dir}'.")
        cfg = TaskConfig.model_validate_toml((task_dir / "task.toml").read_text(encoding="utf-8"))
        meta = dict(cfg.metadata or {})
        repo_slug = str(meta.get("repository") or "").strip()
        base_commit = str(meta.get("base_commit") or "").strip()
        validate_repository_identity(repo_slug)
        if base_commit != task.base_commit:
            raise HarborValidationError(
                f"task.toml base_commit '{base_commit}' != HarborTask.base_commit '{task.base_commit}'."
            )
        return task_dir, meta

    def validate_task(
        self,
        *,
        db_session_factory: Callable[[], Session],
        harbor_task: HarborTask,
        job_id: str,
        project_id: str,
        owner_id: str,
        repo_slug: str,
        mode: str,
        attempt_number: int = 1,
        cancel_check: Optional[Callable[[], bool]] = None,
        heartbeat_callback: Optional[Callable[[], None]] = None,
        env_info: Optional[HarborEnvironmentInfo] = None,
    ) -> HarborTaskValidationOutcome:
        if not self.settings.harbor_validation_enabled:
            raise HarborValidationError("Harbor validation is disabled via settings.")

        info = env_info or self.version_checker.check(require_docker=True)
        if not info.compatible:
            raise HarborValidationError(f"Harbor environment preflight failed: {'; '.join(info.errors)}")

        # Copy scalar identifiers before any long-running subprocess (no open DB write lock!)
        task_id = str(harbor_task.id)
        task_slug = str(harbor_task.task_slug)
        task_version = int(harbor_task.task_version)
        task_dir, task_meta = self._preflight_task(harbor_task)

        run_name = f"rtf_{job_id[:8]}_{task_slug[:24]}_v{task_version}_{mode}_a{attempt_number}_{uuid.uuid4().hex[:6]}"
        run_name = re.sub(r"[^A-Za-z0-9._-]", "_", run_name)[:96]
        out_base_dir = (
            self.settings.harbor_validation_output_root
            / job_id
            / f"{task_slug}_v{task_version}"
            / f"{mode}_attempt_{attempt_number}_{uuid.uuid4().hex[:8]}"
        )
        cmd_spec = self.command_builder.build_run_command(
            cli_executable=info.cli_executable,
            task_dir=task_dir,
            mode=mode,
            out_base_dir=out_base_dir,
            run_name=run_name,
        )

        timeout_sec = (
            int(self.settings.harbor_nop_timeout_sec)
            if mode == "nop"
            else int(self.settings.harbor_oracle_timeout_sec)
        )
        subproc = self.executor.execute(
            cmd_spec,
            timeout_sec=timeout_sec,
            cancel_check=cancel_check,
            heartbeat_callback=heartbeat_callback,
        )

        parsed = self.parser.parse_run_output(out_base_dir=out_base_dir, run_name=run_name)
        verdict = HarborRewardValidator.evaluate(mode=mode, subproc=subproc, parsed=parsed)

        # Persist trial artifacts BEFORE cleaning up containers so no evidence is ever lost
        store = ArtifactStore.from_settings(self.settings)
        with db_session_factory() as db:
            stdout_art = store.store_bytes(
                db,
                owner_id=owner_id,
                artifact_type="validation_log",
                logical_name=f"{task_slug}_v{task_version}_{mode}_a{attempt_number}_cli_stdout.log",
                data=subproc.stdout_bytes or b"(empty)",
                media_type="text/plain; charset=utf-8",
                project_id=project_id,
                job_id=job_id,
            )
            stderr_art = store.store_bytes(
                db,
                owner_id=owner_id,
                artifact_type="validation_log",
                logical_name=f"{task_slug}_v{task_version}_{mode}_a{attempt_number}_cli_stderr.log",
                data=subproc.stderr_bytes or b"(empty)",
                media_type="text/plain; charset=utf-8",
                project_id=project_id,
                job_id=job_id,
            )
            result_art = None
            if parsed.result_json_bytes:
                result_art = store.store_bytes(
                    db,
                    owner_id=owner_id,
                    artifact_type="validation_log",
                    logical_name=f"{task_slug}_v{task_version}_{mode}_a{attempt_number}_result.json",
                    data=parsed.result_json_bytes,
                    media_type="application/json",
                    project_id=project_id,
                    job_id=job_id,
                )
            test_stdout_art = None
            if parsed.test_stdout_bytes:
                test_stdout_art = store.store_bytes(
                    db,
                    owner_id=owner_id,
                    artifact_type="validation_log",
                    logical_name=f"{task_slug}_v{task_version}_{mode}_a{attempt_number}_test_stdout.txt",
                    data=parsed.test_stdout_bytes,
                    media_type="text/plain; charset=utf-8",
                    project_id=project_id,
                    job_id=job_id,
                )

            vrun = TaskRepository.record_validation_run(
                db,
                harbor_task_id=task_id,
                job_id=job_id,
                mode=mode,
                harbor_version=info.cli_version,
                harbor_run_id=run_name,
                harbor_trial_id=parsed.harbor_trial_id,
                attempt_number=attempt_number,
                cli_command=cmd_spec.sanitized_command,
                exit_code=subproc.exit_code,
                status=verdict.status,
                reward=verdict.reward,
                exception_type=verdict.failure_case if not verdict.passed else None,
                cleanup_status=CLEANUP_PENDING,
                output_dir=str(out_base_dir),
                duration_sec=subproc.duration_sec,
                result_json_artifact_id=str(result_art.id) if result_art else None,
                stdout_artifact_id=str(stdout_art.id),
                stderr_artifact_id=str(stderr_art.id),
                test_stdout_artifact_id=str(test_stdout_art.id) if test_stdout_art else None,
                validation_metadata_json={
                    "trial_name": parsed.trial_name,
                    "compose_project_prefixes": HarborContainerCleanup.expected_compose_projects_for_trial(
                        parsed.trial_name or ""
                    ),
                    "failure_case": verdict.failure_case,
                    "reason": verdict.reason,
                    "repo_slug": repo_slug,
                    "base_commit": task_meta.get("base_commit"),
                    "parse_errors": parsed.parse_errors,
                    "verifier_details": parsed.verifier_details,
                },
            )
            db.commit()
            vrun_id = str(vrun.id)

        # Clean up ONLY containers owned by this trial AFTER evidence is persisted
        cleanup_report = self.cleanup.cleanup_trial_containers(
            trial_name=parsed.trial_name,
            allowed_project_prefixes=(
                HarborContainerCleanup.expected_compose_projects_for_trial(parsed.trial_name)
                if parsed.trial_name
                else []
            ),
        )
        with db_session_factory() as db:
            TaskRepository.update_validation_run_cleanup(
                db,
                vrun_id,
                cleanup_status=cleanup_report.status,
                container_ids_json=cleanup_report.identified_container_ids,
                cleanup_report=cleanup_report.to_dict(),
            )
            db.commit()

        return HarborTaskValidationOutcome(
            harbor_task_id=task_id,
            task_slug=task_slug,
            task_version=task_version,
            mode=mode,
            status=verdict.status,
            passed=verdict.passed,
            reward=verdict.reward,
            exception_type=parsed.exception_type or verdict.failure_case,
            failure_case=verdict.failure_case,
            reason=verdict.reason,
            validation_run_id=vrun_id,
            harbor_run_id=run_name,
            harbor_trial_id=parsed.harbor_trial_id,
            cleanup_report=cleanup_report,
            output_dir=out_base_dir,
        )

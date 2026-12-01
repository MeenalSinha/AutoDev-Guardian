"""
Isolated Docker Execution Runner (Phase 6).

Enforces defense-in-depth container sandboxing for untrusted repository builds and tests:
- Non-root UID/GID (`RUNNER_UID:RUNNER_GID`, never root / 0).
- All Linux capabilities dropped (`--cap-drop=ALL`).
- Privilege escalation blocked (`--security-opt=no-new-privileges:true`).
- Network disabled by default (`--network=none`).
- Read-only root filesystem with bounded tmpfs (`/tmp`).
- Strict CPU (`nano_cpus`), memory (`mem_limit`, `memswap_limit`), and PID (`pids_limit`) quotas.
- Strict environment allowlist stripping all host/application/DB/Redis/AI secrets.
- Hard timeout enforcement, cooperative cancellation container kill, bounded log capture,
  guaranteed `try/finally` container cleanup, and label-scoped orphan reconciliation.
- Fails closed with explicit `INFRASTRUCTURE_ERROR`/`BLOCKED` when Docker is unavailable;
  never falls back to executing untrusted commands on the host.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import shlex
import shutil
import time
from typing import Any, Callable, Optional
import uuid

import docker
from docker.errors import DockerException, ImageNotFound, NotFound
from sqlalchemy.orm import Session

from core.artifacts import ArtifactStore
from core.config import Settings, get_settings
from core.path_manager import PathManager
from core.redaction import redact_string
from core.repo_allowlist import AllowedRepositoryConfig
from core.repositories import ExecutionRunRepository
from worker.cancellation import (
    is_job_cancelled,
    register_active_container,
    unregister_active_container,
)

RTF_MANAGED_LABEL = "repotask_forge.managed"
RTF_JOB_ID_LABEL = "repotask_forge.job_id"
RTF_RUN_ID_LABEL = "repotask_forge.execution_run_id"
RTF_PROFILE_LABEL = "repotask_forge.profile"

_FORBIDDEN_ENV_FRAGMENTS = (
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "TOKEN",
    "API_KEY",
    "DATABASE_URL",
    "REDIS_URL",
    "CELERY_",
    "JWT_",
    "AWS_",
    "GCP_",
    "GITLAB_",
    "AI_",
    "OPENAI_",
)
# Container-internal environment paths pointing strictly to the container's ephemeral tmpfs mount.
_SAFE_BASE_ENV: dict[str, str] = {
    "HOME": "/tmp",  # nosec B108 — ephemeral container tmpfs mount only, never host filesystem
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONUNBUFFERED": "1",
    "PIP_DISABLE_PIP_VERSION_CHECK": "1",
    "PIP_NO_CACHE_DIR": "1",
    "PYTHONUSERBASE": "/tmp/pybase",  # nosec B108 — ephemeral container tmpfs mount only
    "PATH": "/tmp/pybase/bin:/usr/local/bin:/usr/bin:/bin",  # nosec B108 — ephemeral container tmpfs mount
    "LC_ALL": "C.UTF-8",
    "LANG": "C.UTF-8",
}


class ExecutionSecurityError(RuntimeError):
    """Raised when container security constraints cannot be satisfied."""


@dataclass(frozen=True)
class ContainerExecutionResult:
    classification: str  # SUCCESS | FAILED | TIMED_OUT | CANCELLED | INFRASTRUCTURE_ERROR | BLOCKED
    exit_code: Optional[int]
    stdout: str
    stderr: str
    duration_sec: float
    execution_run_id: Optional[str] = None
    container_id: Optional[str] = None
    error_message: Optional[str] = None
    resource_profile: dict[str, Any] = field(default_factory=dict)
    environment_metadata: dict[str, Any] = field(default_factory=dict)
    log_artifact_id: Optional[str] = None
    truncated: bool = False


def build_safe_container_env(extra_env: Optional[dict[str, str]] = None) -> dict[str, str]:
    """Build strictly allowlisted non-secret environment variables for runner containers."""
    env = dict(_SAFE_BASE_ENV)
    if extra_env:
        for key, value in extra_env.items():
            upper = key.upper()
            if any(frag in upper for frag in _FORBIDDEN_ENV_FRAGMENTS):
                raise ExecutionSecurityError(
                    f"Refusing to pass potentially sensitive environment variable '{key}' into container."
                )
            env[key] = str(value)
    return env


def _truncate_utf8(raw: bytes, limit: int) -> tuple[str, bool]:
    if len(raw) <= limit:
        return raw.decode("utf-8", errors="replace"), False
    return (
        raw[:limit].decode("utf-8", errors="replace")
        + f"\n...[TRUNCATED {len(raw) - limit} bytes]...",
        True,
    )


def _extract_effective_security_profile(container_attrs: dict[str, Any]) -> dict[str, Any]:
    """Read actual enforced kernel/Docker limits from `container.attrs`."""
    host_cfg = container_attrs.get("HostConfig") or {}
    cfg = container_attrs.get("Config") or {}
    return {
        "user": cfg.get("User"),
        "network_mode": host_cfg.get("NetworkMode"),
        "readonly_rootfs": bool(host_cfg.get("ReadonlyRootfs")),
        "cap_drop": list(host_cfg.get("CapDrop") or []),
        "security_opt": list(host_cfg.get("SecurityOpt") or []),
        "nano_cpus": host_cfg.get("NanoCpus"),
        "memory_bytes": host_cfg.get("Memory"),
        "memory_swap_bytes": host_cfg.get("MemorySwap"),
        "pids_limit": host_cfg.get("PidsLimit"),
        "tmpfs": dict(host_cfg.get("Tmpfs") or {}),
    }


def _copy_isolated_workspace(src: Path, dst: Path) -> None:
    """Copy verified workspace tree to ephemeral per-run directory cleanly."""
    if dst.exists():
        shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(
        src,
        dst,
        symlinks=False,
        ignore=shutil.ignore_patterns(".git"),
    )


class ExecutionRunner:
    """Hardened Docker container execution service."""

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        path_manager: Optional[PathManager] = None,
        artifact_store: Optional[ArtifactStore] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.path_manager = path_manager or PathManager.from_settings(self.settings)
        self.artifact_store = artifact_store or ArtifactStore.from_settings(self.settings)

    def _client(self) -> docker.DockerClient:
        if self.settings.docker_endpoint:
            client = docker.DockerClient(base_url=self.settings.docker_endpoint)
        else:
            client = docker.from_env()
        client.ping()
        return client

    def _allowed_images(self) -> set[str]:
        return {
            self.settings.runner_click_image,
            self.settings.runner_default_python_image,
        }

    def validate_security_settings(self, image_ref: str) -> None:
        if image_ref not in self._allowed_images():
            raise ExecutionSecurityError(
                f"Runner image '{image_ref}' is not in configured allowed runner images."
            )
        if int(self.settings.runner_uid) == 0 or int(self.settings.runner_gid) == 0:
            raise ExecutionSecurityError("RUNNER_UID and RUNNER_GID must never be 0 (root).")
        if self.settings.runner_network_mode != "none":
            raise ExecutionSecurityError("RUNNER_NETWORK_MODE must remain 'none'.")

    def run_command(
        self,
        *,
        command: list[str],
        image_ref: Optional[str] = None,
        profile_name: str = "isolated_runner",
        workspace_src: Optional[Path] = None,
        db: Optional[Session] = None,
        job_id: Optional[str] = None,
        snapshot_id: Optional[str] = None,
        owner_id: Optional[str] = None,
        timeout_sec: Optional[int] = None,
        extra_env: Optional[dict[str, str]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        copy_out_relpaths: Optional[list[str]] = None,
    ) -> tuple[ContainerExecutionResult, dict[str, bytes]]:
        """
        Run `command` inside an ephemeral, non-root, `--network=none` Docker container
        with dropped capabilities, CPU/RAM/PID limits, bounded output, and guaranteed cleanup.
        """
        chosen_image = image_ref or self.settings.runner_click_image
        self.validate_security_settings(chosen_image)
        if not command or not isinstance(command, list):
            raise ValueError("Container command must be a non-empty argument list.")

        env = build_safe_container_env(extra_env)
        effective_timeout = int(timeout_sec or self.settings.runner_timeout_sec)

        run_record = None
        if db is not None:
            run_record = ExecutionRunRepository.create(
                db,
                image_ref=chosen_image,
                profile_name=profile_name,
                command_json=command,
                job_id=job_id,
                snapshot_id=snapshot_id,
                owner_id=owner_id,
                resource_profile_json={
                    "requested_uid": self.settings.runner_uid,
                    "requested_gid": self.settings.runner_gid,
                    "requested_cpu_limit": self.settings.runner_cpu_limit,
                    "requested_memory_limit": self.settings.runner_memory_limit,
                    "requested_pids_limit": self.settings.runner_pids_limit,
                    "requested_network_mode": self.settings.runner_network_mode,
                    "requested_readonly_rootfs": self.settings.runner_readonly_rootfs,
                },
            )
            db.commit()

        # Connect Docker client (fail transparently if Docker daemon unreachable)
        try:
            client = self._client()
        except DockerException as exc:
            msg = f"Docker daemon unavailable: {redact_string(str(exc))}"
            if db is not None and run_record is not None:
                ExecutionRunRepository.update_result(
                    db,
                    run_record.id,
                    status="infrastructure_error",
                    cleanup_status="cleaned",
                    failure_classification="INFRASTRUCTURE_ERROR",
                    environment_metadata_json={"error_message": msg},
                )
                db.commit()
            return (
                ContainerExecutionResult(
                    classification="INFRASTRUCTURE_ERROR",
                    exit_code=None,
                    stdout="",
                    stderr="",
                    duration_sec=0.0,
                    execution_run_id=run_record.id if run_record else None,
                    error_message=msg,
                ),
                {},
            )

        self.path_manager.ensure_base_directories()
        temp_scope = f"exec_{uuid.uuid4().hex[:12]}"
        ephemeral_work = self.path_manager.get_temp_dir(temp_scope, create=True)
        if workspace_src is not None:
            _copy_isolated_workspace(Path(workspace_src), ephemeral_work)

        container = None
        started = time.monotonic()
        classification = "FAILED"
        exit_code: Optional[int] = None
        error_message: Optional[str] = None
        stdout_text = ""
        stderr_text = ""
        truncated = False
        effective_profile: dict[str, Any] = {}
        env_meta: dict[str, Any] = {}
        copied_files: dict[str, bytes] = {}
        cleanup_status = "cleaned"

        try:
            labels = {
                RTF_MANAGED_LABEL: "true",
                RTF_PROFILE_LABEL: profile_name,
            }
            if job_id:
                labels[RTF_JOB_ID_LABEL] = job_id
            if run_record:
                labels[RTF_RUN_ID_LABEL] = run_record.id

            container = client.containers.create(
                image=chosen_image,
                command=command,
                user=f"{self.settings.runner_uid}:{self.settings.runner_gid}",
                working_dir=self.settings.runner_container_workdir,
                environment=env,
                labels=labels,
                network_mode=self.settings.runner_network_mode,
                network_disabled=True,
                read_only=self.settings.runner_readonly_rootfs,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                nano_cpus=int(round(self.settings.runner_cpu_limit * 1_000_000_000)),
                mem_limit=self.settings.runner_memory_limit,
                memswap_limit=self.settings.runner_memory_limit,
                pids_limit=self.settings.runner_pids_limit,
                tmpfs={"/tmp": f"rw,nosuid,nodev,size={self.settings.runner_tmpfs_size}"},  # nosec B108 — isolated in-container tmpfs
                volumes={
                    str(ephemeral_work.resolve()): {
                        "bind": self.settings.runner_container_workdir,
                        "mode": "rw",
                    }
                },
                detach=True,
            )

            if job_id:
                register_active_container(job_id, container.id, settings=self.settings)

            container.start()
            container.reload()
            effective_profile = _extract_effective_security_profile(container.attrs)
            env_meta = {
                "image_id": container.attrs.get("Image"),
                "container_id": container.id[:12],
                "env_keys": sorted(env.keys()),
            }

            if db is not None and run_record is not None:
                ExecutionRunRepository.update_result(
                    db,
                    run_record.id,
                    status="running",
                    cleanup_status="pending",
                    container_id=container.id,
                    resource_profile_json=effective_profile,
                    environment_metadata_json=env_meta,
                )
                db.commit()

            while True:
                container.reload()
                state = container.attrs.get("State") or {}
                if not state.get("Running", False):
                    exit_code = int(state.get("ExitCode", 1))
                    classification = "SUCCESS" if exit_code == 0 else "FAILED"
                    if exit_code != 0:
                        error_message = f"Container exited with code {exit_code}."
                    break

                # Cooperative cancellation check
                cancelled_now = False
                if cancel_check is not None and cancel_check():
                    cancelled_now = True
                elif db is not None and job_id is not None:
                    cancelled_now = is_job_cancelled(db, job_id, settings=self.settings)

                if cancelled_now:
                    classification = "CANCELLED"
                    error_message = "Execution terminated due to cooperative cancellation."
                    try:
                        container.kill()
                    except DockerException:
                        pass
                    break

                if (time.monotonic() - started) > effective_timeout:
                    classification = "TIMED_OUT"
                    error_message = f"Execution timed out after {effective_timeout}s and container was killed."
                    try:
                        container.kill()
                    except DockerException:
                        pass
                    break

                time.sleep(0.25)

            max_bytes = int(self.settings.runner_max_output_bytes)
            raw_stdout = container.logs(stdout=True, stderr=False)
            raw_stderr = container.logs(stdout=False, stderr=True)
            stdout_text, trunc_out = _truncate_utf8(raw_stdout, max_bytes)
            stderr_text, trunc_err = _truncate_utf8(raw_stderr, max_bytes)
            truncated = trunc_out or trunc_err

            if copy_out_relpaths:
                for rel in copy_out_relpaths:
                    safe_target = self.path_manager.resolve_within(ephemeral_work, rel)
                    if safe_target.is_file():
                        copied_files[rel] = safe_target.read_bytes()

        except ImageNotFound as exc:
            classification = "BLOCKED"
            error_message = f"Runner image '{chosen_image}' not built or unavailable: {redact_string(str(exc))}"
        except DockerException as exc:
            classification = "INFRASTRUCTURE_ERROR"
            error_message = f"Docker execution error: {redact_string(str(exc))}"
        finally:
            if container is not None:
                if job_id:
                    unregister_active_container(job_id, container.id, settings=self.settings)
                try:
                    container.remove(force=True)
                except NotFound:
                    pass
                except DockerException:
                    cleanup_status = "cleanup_failed"
            try:
                self.path_manager.cleanup_temp_dir(ephemeral_work)
            except Exception:
                pass
            try:
                client.close()
            except Exception:
                pass

        duration = round(time.monotonic() - started, 3)

        stdout_artifact_id: Optional[str] = None
        stderr_artifact_id: Optional[str] = None
        if db is not None and owner_id:
            stdout_bytes = stdout_text.encode("utf-8", errors="replace")
            if stdout_bytes and len(stdout_bytes) <= self.artifact_store.max_artifact_size_bytes:
                art_out = self.artifact_store.store_bytes(
                    db,
                    data=stdout_bytes,
                    logical_name=f"exec_{uuid.uuid4().hex[:10]}_stdout.log",
                    artifact_type="validation_log",
                    owner_id=owner_id,
                    media_type="text/plain",
                    job_id=job_id,
                )
                stdout_artifact_id = art_out.id
            stderr_bytes = stderr_text.encode("utf-8", errors="replace")
            if stderr_bytes and len(stderr_bytes) <= self.artifact_store.max_artifact_size_bytes:
                art_err = self.artifact_store.store_bytes(
                    db,
                    data=stderr_bytes,
                    logical_name=f"exec_{uuid.uuid4().hex[:10]}_stderr.log",
                    artifact_type="validation_log",
                    owner_id=owner_id,
                    media_type="text/plain",
                    job_id=job_id,
                )
                stderr_artifact_id = art_err.id

        if error_message:
            env_meta = {**env_meta, "error_message": error_message}

        db_status_map = {
            "SUCCESS": "succeeded",
            "FAILED": "failed",
            "TIMED_OUT": "timed_out",
            "CANCELLED": "cancelled",
            "BLOCKED": "blocked",
            "INFRASTRUCTURE_ERROR": "infrastructure_error",
        }
        if db is not None and run_record is not None:
            ExecutionRunRepository.update_result(
                db,
                run_record.id,
                status=db_status_map.get(classification, "failed"),
                container_id=container.id if container else None,
                cleanup_status=cleanup_status,
                exit_code=exit_code,
                timed_out=(classification == "TIMED_OUT"),
                duration_sec=duration,
                failure_classification=None if classification == "SUCCESS" else classification,
                stdout_artifact_id=stdout_artifact_id,
                stderr_artifact_id=stderr_artifact_id,
                resource_profile_json=effective_profile,
                environment_metadata_json=env_meta,
            )
            db.commit()

        log_artifact_id = stdout_artifact_id or stderr_artifact_id

        return (
            ContainerExecutionResult(
                classification=classification,
                exit_code=exit_code,
                stdout=stdout_text,
                stderr=stderr_text,
                duration_sec=duration,
                execution_run_id=run_record.id if run_record else None,
                container_id=container.id if container else None,
                error_message=error_message,
                resource_profile=effective_profile,
                environment_metadata=env_meta,
                log_artifact_id=log_artifact_id,
                truncated=truncated,
            ),
            copied_files,
        )

    def execute_baseline(
        self,
        *,
        db: Session,
        repo_path: Path,
        allowed_cfg: AllowedRepositoryConfig,
        install_cmd: str,
        test_cmd: str,
        job_id: Optional[str] = None,
        snapshot_id: Optional[str] = None,
        owner_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """
        Execute baseline verification completely inside an isolated offline container:
        1) Install editable package into bounded `/tmp/pybase` (`--no-build-isolation --no-deps`).
        2) Collect tests via `pytest --collect-only -q`.
        3) Run full pytest suite writing JUnit XML to `.rtf_junit.xml`.
        """
        junit_rel = ".rtf_junit.xml"
        collect_rel = ".rtf_collect.txt"

        if allowed_cfg.language == "python":
            shell_script = (
                "set -eu; "
                "mkdir -p /tmp/pybase .rtf_tmp; "
                "python -m pip install --user --no-build-isolation --no-deps --no-index -e . >/tmp/install.log 2>&1 || "
                "(cat /tmp/install.log >&2; exit 2); "
                f"{test_cmd} --basetemp=.rtf_tmp --collect-only -q > {shlex.quote(collect_rel)} || true; "
                f"{test_cmd} --basetemp=.rtf_tmp -q --junitxml={shlex.quote(junit_rel)}"
            )
            cmd = ["/bin/sh", "-c", shell_script]
            image_ref = self.settings.runner_click_image
        else:
            cmd = ["/bin/sh", "-c", f"set -eu; {install_cmd} && {test_cmd}"]
            image_ref = self.settings.runner_default_python_image

        res, files = self.run_command(
            command=cmd,
            image_ref=image_ref,
            profile_name=f"baseline_{allowed_cfg.language}",
            workspace_src=repo_path,
            db=db,
            job_id=job_id,
            snapshot_id=snapshot_id,
            owner_id=owner_id,
            timeout_sec=self.settings.baseline_timeout_sec,
            copy_out_relpaths=[junit_rel, collect_rel],
        )

        collect_stdout = files.get(collect_rel, b"").decode("utf-8", errors="replace")
        junit_xml = files.get(junit_rel, b"").decode("utf-8", errors="replace")

        return {
            "classification": res.classification,
            "exit_code": res.exit_code,
            "stdout": res.stdout,
            "stderr": res.stderr,
            "collect_stdout": collect_stdout,
            "junit_xml": junit_xml,
            "duration_sec": res.duration_sec,
            "execution_run_id": res.execution_run_id,
            "error_message": res.error_message,
            "environment": {
                **res.environment_metadata,
                "security_profile": res.resource_profile,
                "log_artifact_id": res.log_artifact_id,
            },
        }

    def reconcile_orphan_containers(self) -> int:
        """Remove exited or orphaned containers tagged with RepoTask Forge managed labels."""
        try:
            client = self._client()
        except DockerException:
            return 0
        removed = 0
        try:
            containers = client.containers.list(
                all=True,
                filters={"label": f"{RTF_MANAGED_LABEL}=true"},
            )
            for ctr in containers:
                try:
                    ctr.remove(force=True)
                    removed += 1
                except DockerException:
                    continue
        finally:
            try:
                client.close()
            except Exception:
                pass
        return removed

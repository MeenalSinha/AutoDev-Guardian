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
import io
import os
from pathlib import Path
import re
import shlex
import shutil
import tarfile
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

_ALLOWED_EXTRA_ENV_KEYS = frozenset(
    {
        "COLUMNS",
        "LINES",
        "TERM",
        "NO_COLOR",
        "FORCE_COLOR",
        "PYTEST_ADDOPTS",
        "CI",
    }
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
    """
    Build container environment using a strict explicit allowlist.

    Any variable not explicitly listed in `_ALLOWED_EXTRA_ENV_KEYS` (and any attempt
    to override reserved base variables) raises `ExecutionSecurityError`.
    """
    env = dict(_SAFE_BASE_ENV)
    if extra_env:
        for key, value in extra_env.items():
            if key not in _ALLOWED_EXTRA_ENV_KEYS or key in _SAFE_BASE_ENV:
                raise ExecutionSecurityError(
                    f"Environment variable '{key}' is not in the container environment allowlist."
                )
            env[key] = str(value)
    return env


def _stream_bounded_logs(
    container: Any,
    *,
    max_bytes: int,
    stdout: bool,
    stderr: bool,
) -> tuple[str, bool]:
    """Stream container logs incrementally stopping at `max_bytes` to bound host memory."""
    buf = bytearray()
    truncated = False
    stream = container.logs(stdout=stdout, stderr=stderr, stream=True)
    try:
        for chunk in stream:
            if not chunk:
                continue
            remaining = max_bytes - len(buf)
            if remaining <= 0:
                truncated = True
                break
            if len(chunk) > remaining:
                buf.extend(chunk[:remaining])
                truncated = True
                break
            buf.extend(chunk)
    finally:
        close_fn = getattr(stream, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                pass
    text = bytes(buf).decode("utf-8", errors="replace")
    if truncated:
        text += f"\n...[TRUNCATED at {max_bytes} bytes]..."
    return text, truncated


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
    """
    Copy verified workspace tree to ephemeral per-run directory without following
    symlinks. Rejects any symlink or Windows junction found inside `src`.
    """
    src_root = Path(src).resolve(strict=True)
    if dst.exists():
        shutil.rmtree(dst, ignore_errors=True)
    dst.mkdir(parents=True, exist_ok=True)

    for dirpath, dirnames, filenames in os.walk(src_root, followlinks=False):
        dp = Path(dirpath)
        rel_dir = dp.relative_to(src_root)
        # Never copy .git metadata into untrusted execution workspace
        if ".git" in dirnames:
            dirnames.remove(".git")

        for dname in dirnames:
            cand_dir = dp / dname
            is_junc = hasattr(cand_dir, "is_junction") and cand_dir.is_junction()
            if cand_dir.is_symlink() or is_junc:
                raise ExecutionSecurityError(
                    f"Symlink/junction directory rejected in workspace copy: '{cand_dir.relative_to(src_root)}'."
                )
            (dst / rel_dir / dname).mkdir(parents=True, exist_ok=True)

        for fname in filenames:
            cand_file = dp / fname
            is_junc = hasattr(cand_file, "is_junction") and cand_file.is_junction()
            if cand_file.is_symlink() or is_junc:
                raise ExecutionSecurityError(
                    f"Symlink/junction file rejected in workspace copy: '{cand_file.relative_to(src_root)}'."
                )
            shutil.copy2(cand_file, dst / rel_dir / fname, follow_symlinks=False)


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
        heartbeat_callback: Optional[Callable[[], None]] = None,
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
        ephemeral_work: Optional[Path] = None
        remote_volume = None
        use_archive_transfer = bool(
            self.settings.docker_endpoint
            and self.settings.docker_endpoint.startswith(("tcp://", "http://", "https://", "ssh://"))
        )

        container = None
        started = time.monotonic()
        last_heartbeat = started
        heartbeat_interval = max(5.0, float(self.settings.job_lease_duration_sec) / 4.0)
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
            ephemeral_work = self.path_manager.get_temp_dir(temp_scope, create=True)
            if workspace_src is not None:
                _copy_isolated_workspace(Path(workspace_src), ephemeral_work)
            labels = {
                RTF_MANAGED_LABEL: "true",
                RTF_PROFILE_LABEL: profile_name,
            }
            if job_id:
                labels[RTF_JOB_ID_LABEL] = job_id
            if run_record:
                labels[RTF_RUN_ID_LABEL] = run_record.id

            if use_archive_transfer:
                remote_volume = client.volumes.create(
                    name=f"rtf_ws_{temp_scope}",
                    labels={RTF_MANAGED_LABEL: "true"},
                )
                mount_spec = {
                    remote_volume.name: {
                        "bind": self.settings.runner_container_workdir,
                        "mode": "rw",
                    }
                }
            else:
                mount_spec = {
                    str(ephemeral_work.resolve()): {
                        "bind": self.settings.runner_container_workdir,
                        "mode": "rw",
                    }
                }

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
                volumes=mount_spec,
                detach=True,
            )

            if use_archive_transfer and workspace_src is not None:
                tar_buf = io.BytesIO()
                with tarfile.open(fileobj=tar_buf, mode="w") as tf:
                    for item in ephemeral_work.rglob("*"):
                        rel_item = item.relative_to(ephemeral_work)
                        tinfo = tf.gettarinfo(str(item), arcname=str(rel_item).replace("\\", "/"))
                        tinfo.uid = int(self.settings.runner_uid)
                        tinfo.gid = int(self.settings.runner_gid)
                        if item.is_file():
                            with item.open("rb") as fh:
                                tf.addfile(tinfo, fh)
                        else:
                            tf.addfile(tinfo)
                tar_buf.seek(0)
                container.put_archive(self.settings.runner_container_workdir, tar_buf.getvalue())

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

                if heartbeat_callback is not None and (time.monotonic() - last_heartbeat) >= heartbeat_interval:
                    heartbeat_callback()
                    last_heartbeat = time.monotonic()

                time.sleep(0.25)

            max_bytes = int(self.settings.runner_max_output_bytes)
            stdout_text, trunc_out = _stream_bounded_logs(
                container, max_bytes=max_bytes, stdout=True, stderr=False
            )
            stderr_text, trunc_err = _stream_bounded_logs(
                container, max_bytes=max_bytes, stdout=False, stderr=True
            )
            truncated = trunc_out or trunc_err

            if copy_out_relpaths:
                if len(copy_out_relpaths) > 16:
                    raise ExecutionSecurityError("Exceeded maximum copy_out_relpaths count (16).")
                max_copy_bytes = min(int(self.artifact_store.max_artifact_size_bytes), 32 * 1024 * 1024)
                for rel in copy_out_relpaths:
                    if len(Path(rel).parts) > 4:
                        raise ExecutionSecurityError(f"Output path depth exceeded for '{rel}'.")
                    if use_archive_transfer:
                        remote_path = f"{self.settings.runner_container_workdir.rstrip('/')}/{rel.replace(chr(92), '/')}"
                        try:
                            bits, _stat = container.get_archive(remote_path)
                            raw_tar = bytearray()
                            for chunk in bits:
                                raw_tar.extend(chunk)
                                if len(raw_tar) > max_copy_bytes + 65536:
                                    raise ExecutionSecurityError(
                                        f"Container output archive '{rel}' exceeded limit {max_copy_bytes}."
                                    )
                            with tarfile.open(fileobj=io.BytesIO(bytes(raw_tar)), mode="r:*") as tf:
                                members = [m for m in tf.getmembers() if m.isfile()]
                                if members:
                                    m0 = members[0]
                                    if m0.size > max_copy_bytes:
                                        raise ExecutionSecurityError(
                                            f"Container output file '{rel}' size {m0.size} exceeds limit {max_copy_bytes}."
                                        )
                                    extracted = tf.extractfile(m0)
                                    if extracted is not None:
                                        copied_files[rel] = extracted.read()
                        except NotFound:
                            continue
                    else:
                        safe_target = self.path_manager.resolve_within(ephemeral_work, rel, allow_symlinks=False)
                        if safe_target.is_file() and not safe_target.is_symlink():
                            fsize = safe_target.lstat().st_size
                            if fsize > max_copy_bytes:
                                raise ExecutionSecurityError(
                                    f"Container output file '{rel}' size {fsize} exceeds limit {max_copy_bytes}."
                                )
                            copied_files[rel] = safe_target.read_bytes()

        except ImageNotFound as exc:
            classification = "BLOCKED"
            error_message = f"Runner image '{chosen_image}' not built or unavailable: {redact_string(str(exc))}"
        except ExecutionSecurityError:
            raise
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
            if remote_volume is not None:
                try:
                    remote_volume.remove(force=True)
                except Exception:
                    if cleanup_status == "cleaned":
                        cleanup_status = "cleanup_failed"
            if ephemeral_work is not None:
                try:
                    self.path_manager.cleanup_temp_dir(ephemeral_work)
                except Exception:
                    if cleanup_status == "cleaned":
                        cleanup_status = "cleanup_failed"
            try:
                client.close()
            except Exception:
                pass

        duration = round(time.monotonic() - started, 3)

        stdout_artifact_id: Optional[str] = None
        stderr_artifact_id: Optional[str] = None
        if db is not None and owner_id:
            try:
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
            except Exception as art_exc:
                env_meta = {
                    **env_meta,
                    "artifact_persistence_error": redact_string(str(art_exc)),
                }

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
        heartbeat_callback: Optional[Callable[[], None]] = None,
    ) -> dict[str, Any]:
        """
        Execute baseline verification completely inside an isolated offline container:
        1) Install editable package into bounded `/tmp/pybase` (`--no-build-isolation --no-deps`).
        2) Collect tests via `pytest --collect-only -q` (never swallows collection errors).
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
                f"{test_cmd} --basetemp=.rtf_tmp --collect-only -q > {shlex.quote(collect_rel)}; "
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
            heartbeat_callback=heartbeat_callback,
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

    def reconcile_orphan_containers(self, *, db: Optional[Session] = None) -> int:
        """
        Safely remove ONLY exited or proven-orphaned RepoTask Forge containers.

        Never terminates active running containers owned by live workers/jobs.
        """
        try:
            client = self._client()
        except DockerException:
            return 0
        removed = 0
        now_utc = datetime.now(timezone.utc)
        try:
            containers = client.containers.list(
                all=True,
                filters={"label": f"{RTF_MANAGED_LABEL}=true"},
            )
            for ctr in containers:
                try:
                    ctr.reload()
                    attrs = ctr.attrs or {}
                    state = attrs.get("State") or {}
                    is_running = bool(state.get("Running", False))
                    labels = (attrs.get("Config") or {}).get("Labels") or {}
                    run_id = labels.get(RTF_RUN_ID_LABEL)
                    job_id = labels.get(RTF_JOB_ID_LABEL)

                    should_remove = not is_running
                    if is_running:
                        if db is not None and run_id:
                            run_row = ExecutionRunRepository.get(db, run_id)
                            if run_row is not None and run_row.status in (
                                "cancelled",
                                "timed_out",
                                "failed",
                                "succeeded",
                                "blocked",
                                "infrastructure_error",
                            ):
                                should_remove = True
                            elif job_id:
                                from core.repositories import JobRepository

                                job_row = JobRepository.get(db, job_id)
                                if job_row is not None and job_row.status in (
                                    "cancelled",
                                    "failed",
                                    "completed",
                                    "timed_out",
                                ):
                                    should_remove = True
                                elif (
                                    job_row is not None
                                    and job_row.lease_expires_at is not None
                                    and job_row.lease_expires_at < now_utc
                                ):
                                    should_remove = True
                        elif db is None:
                            created_raw = attrs.get("Created")
                            if isinstance(created_raw, str):
                                try:
                                    # Docker ISO timestamp often has nanoseconds; truncate to seconds
                                    ts = datetime.fromisoformat(created_raw[:19].replace("Z", "")).replace(
                                        tzinfo=timezone.utc
                                    )
                                    if (now_utc - ts).total_seconds() > (self.settings.runner_timeout_sec * 2):
                                        should_remove = True
                                except ValueError:
                                    pass

                    if not should_remove:
                        continue

                    ctr.remove(force=True)
                    removed += 1
                    if db is not None and run_id:
                        run_row = ExecutionRunRepository.get(db, run_id)
                        if run_row is not None:
                            run_row.cleanup_status = "orphan_cleaned"
                            db.flush()
                except DockerException:
                    continue
        finally:
            try:
                client.close()
            except Exception:
                pass
        return removed

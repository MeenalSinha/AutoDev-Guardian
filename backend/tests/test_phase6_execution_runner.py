"""
Phase 6 ExecutionRunner & Sandbox Container Security Tests.

Tests run real hardened Docker containers (when Docker daemon is available) to
verify non-root UID, capability dropping, `no-new-privileges`, `--network=none`,
read-only rootfs, CPU/memory/PID quotas, host secret canary exclusion, hard
timeouts, cooperative cancellation, bounded output, guaranteed cleanup, and
label-scoped orphan reconciliation.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import time

import docker
from docker.errors import DockerException
import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.auth import hash_password
from core.config import load_settings, reset_settings_cache
from core.database import configure_database, create_tables, get_db
from core.models import ExecutionRun
from core.repositories import UserRepository
from services.execution_runner import (
    RTF_MANAGED_LABEL,
    RTF_RUN_ID_LABEL,
    ContainerExecutionResult,
    ExecutionRunner,
    ExecutionSecurityError,
    _copy_isolated_workspace,
    build_safe_container_env,
)


def _docker_available(image_ref: str) -> bool:
    try:
        client = docker.from_env()
        client.ping()
        client.images.get(image_ref)
        client.close()
        return True
    except DockerException:
        return False


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "phase6_test.db"
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("JWT_SECRET_KEY", "CANARY-JWT-DO-NOT-LEAK-IN-CONTAINER-123456")
    monkeypatch.setenv("AI_API_KEY", "CANARY-AI-KEY-DO-NOT-LEAK-987654")
    monkeypatch.setenv("REDIS_URL", "redis://:CANARY-REDIS-PASS@localhost:56379/0")
    monkeypatch.setenv("DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path / "data" / "workspaces"))
    monkeypatch.setenv("ARTIFACT_STORAGE_ROOT", str(tmp_path / "data" / "artifacts"))
    monkeypatch.setenv("TEMP_ROOT", str(tmp_path / "data" / "temp"))
    monkeypatch.setenv("REPO_STORAGE_ROOT", str(tmp_path / "data" / "repos"))
    reset_settings_cache()
    cfg = load_settings()
    configure_database(cfg)
    create_tables()
    yield cfg
    reset_settings_cache()


def test_security_policies_reject_secrets_root_network_and_unknown_image(isolated_env, tmp_path: Path):
    with pytest.raises(ExecutionSecurityError):
        build_safe_container_env({"JWT_SECRET_KEY": "oops"})
    with pytest.raises(ExecutionSecurityError):
        build_safe_container_env({"DATABASE_URL": "postgresql://..."})
    with pytest.raises(ExecutionSecurityError):
        build_safe_container_env({"ARBITRARY_UNLISTED_VAR": "should-fail"})
    with pytest.raises(ExecutionSecurityError):
        build_safe_container_env({"HOME": "/evil"})
    allowed_env = build_safe_container_env({"COLUMNS": "120"})
    assert allowed_env["COLUMNS"] == "120"

    # Symlink rejection during workspace copy
    src_sym = tmp_path / "sym_src"
    src_sym.mkdir()
    secret_target = tmp_path / "host_secret.txt"
    secret_target.write_text("TOP_SECRET", encoding="utf-8")
    try:
        (src_sym / "leak.txt").symlink_to(secret_target)
    except OSError:
        pass
    else:
        with pytest.raises(ExecutionSecurityError):
            _copy_isolated_workspace(src_sym, tmp_path / "sym_dst")

    runner = ExecutionRunner(settings=isolated_env)
    with pytest.raises(ExecutionSecurityError):
        runner.validate_security_settings("ubuntu:latest")

    isolated_env.runner_uid = 0
    with pytest.raises(ExecutionSecurityError):
        runner.validate_security_settings(isolated_env.runner_click_image)


def test_docker_unavailable_fails_closed_without_host_execution(isolated_env, tmp_path: Path):
    isolated_env.docker_endpoint = "tcp://127.0.0.1:1"
    runner = ExecutionRunner(settings=isolated_env)
    marker = tmp_path / "host_should_not_exist.txt"

    with get_db() as db:
        res, _ = runner.run_command(
            command=["/bin/sh", "-c", f"touch {marker}"],
            image_ref=isolated_env.runner_click_image,
            db=db,
            timeout_sec=5,
        )
        assert res.classification == "INFRASTRUCTURE_ERROR"
        assert res.execution_run_id is not None
        rec = db.get(ExecutionRun, res.execution_run_id)
        assert rec is not None
        assert rec.status == "infrastructure_error"
        assert rec.failure_classification == "INFRASTRUCTURE_ERROR"

    assert not marker.exists()


def test_live_docker_nonroot_caps_network_readonly_limits_and_canary_exclusion(
    isolated_env, tmp_path: Path
):
    if not _docker_available(isolated_env.runner_click_image):
        pytest.skip(f"Docker or image '{isolated_env.runner_click_image}' not available.")

    runner = ExecutionRunner(settings=isolated_env)
    src_ws = tmp_path / "sample_ws"
    src_ws.mkdir()
    (src_ws / "hello.txt").write_text("isolated-workspace-ok", encoding="utf-8")

    probe_script = (
        "import os, pathlib, socket\n"
        "print('UID:', os.getuid(), 'GID:', os.getgid())\n"
        "status = pathlib.Path('/proc/self/status').read_text()\n"
        "for line in status.splitlines():\n"
        "    if line.startswith(('CapEff:', 'NoNewPrivs:')):\n"
        "        print(line)\n"
        "try:\n"
        "    pathlib.Path('/usr/local/escape_test').write_text('fail')\n"
        "    print('ROOTFS_WRITABLE_BUG')\n"
        "except OSError as e:\n"
        "    print('ROOTFS_RO:', type(e).__name__)\n"
        "try:\n"
        "    s = socket.create_connection(('1.1.1.1', 443), timeout=1.5)\n"
        "    s.close()\n"
        "    print('NET_OPEN_BUG')\n"
        "except OSError as e:\n"
        "    print('NET_BLOCKED:', type(e).__name__)\n"
        "print('ENV_DUMP:', sorted(os.environ.keys()))\n"
        "print('ALL_ENV_VALUES:', '|'.join(os.environ.values()))\n"
        "print('WS_FILE:', pathlib.Path('/workspace/hello.txt').read_text())\n"
    )

    with get_db() as db:
        user = UserRepository.create(
            db,
            username="p6sec",
            email="p6sec@example.com",
            hashed_password=hash_password("StrongPass123!"),
            role="operator",
        )
        res, _ = runner.run_command(
            command=["python", "-c", probe_script],
            image_ref=isolated_env.runner_click_image,
            profile_name="security_probe",
            workspace_src=src_ws,
            db=db,
            owner_id=user.id,
            timeout_sec=30,
        )

        assert res.classification == "SUCCESS", f"stderr={res.stderr} err={res.error_message}"
        assert res.exit_code == 0
        assert "UID: 10001 GID: 10001" in res.stdout
        assert "CapEff:\t0000000000000000" in res.stdout
        assert "NoNewPrivs:\t1" in res.stdout
        assert "ROOTFS_RO:" in res.stdout
        assert "ROOTFS_WRITABLE_BUG" not in res.stdout
        assert "NET_BLOCKED:" in res.stdout
        assert "NET_OPEN_BUG" not in res.stdout
        assert "WS_FILE: isolated-workspace-ok" in res.stdout

        # Zero secret canary leakage into container
        for canary in (
            "CANARY-JWT-DO-NOT-LEAK",
            "CANARY-AI-KEY-DO-NOT-LEAK",
            "CANARY-REDIS-PASS",
            "JWT_SECRET_KEY",
            "DATABASE_URL",
            "REDIS_URL",
            "AI_API_KEY",
        ):
            assert canary not in res.stdout
            assert canary not in res.stderr

        # Verify actual Docker daemon effective limits recorded
        assert res.resource_profile["user"] == "10001:10001"
        assert res.resource_profile["network_mode"] == "none"
        assert res.resource_profile["readonly_rootfs"] is True
        assert res.resource_profile["cap_drop"] == ["ALL"]
        assert "no-new-privileges:true" in res.resource_profile["security_opt"]
        assert res.resource_profile["memory_bytes"] == 1024 * 1024 * 1024
        assert res.resource_profile["pids_limit"] == isolated_env.runner_pids_limit
        assert res.log_artifact_id is not None

        # Verify container was cleaned up
        client = docker.from_env()
        try:
            remaining = client.containers.list(all=True, filters={"id": res.container_id})
            assert remaining == []
        finally:
            client.close()


def test_live_docker_timeout_cancellation_output_limit_and_orphan_cleanup(
    isolated_env, tmp_path: Path
):
    if not _docker_available(isolated_env.runner_click_image):
        pytest.skip(f"Docker or image '{isolated_env.runner_click_image}' not available.")

    isolated_env.runner_max_output_bytes = 256
    runner = ExecutionRunner(settings=isolated_env)

    # 1. Hard timeout kills container
    with get_db() as db:
        res_to, _ = runner.run_command(
            command=["python", "-c", "import time; time.sleep(30)"],
            image_ref=isolated_env.runner_click_image,
            db=db,
            timeout_sec=2,
        )
        assert res_to.classification == "TIMED_OUT"

    # 2. Cooperative cancellation kills container quickly
    started = time.monotonic()
    with get_db() as db:
        res_cancel, _ = runner.run_command(
            command=["python", "-c", "import time; time.sleep(30)"],
            image_ref=isolated_env.runner_click_image,
            db=db,
            timeout_sec=30,
            cancel_check=lambda: (time.monotonic() - started) >= 0.7,
        )
        assert res_cancel.classification == "CANCELLED"
        assert res_cancel.duration_sec < 10.0

    # 3. Output truncation + non-zero exit propagation
    res_trunc, _ = runner.run_command(
        command=["python", "-c", "import sys; print('X' * 2048); sys.exit(7)"],
        image_ref=isolated_env.runner_click_image,
        timeout_sec=15,
    )
    assert res_trunc.classification == "FAILED"
    assert res_trunc.exit_code == 7
    assert res_trunc.truncated is True
    assert "TRUNCATED" in res_trunc.stdout

    # 4. Orphan reconciliation removes exited/abandoned containers ONLY and preserves live active containers
    from core.repositories import ExecutionRunRepository

    client = docker.from_env()
    active_ctr = None
    try:
        with get_db() as db:
            active_run = ExecutionRunRepository.create(
                db,
                image_ref=isolated_env.runner_click_image,
                profile_name="active_probe",
                command_json=["python", "-c", "import time; time.sleep(20)"],
            )
            active_run_id = active_run.id

        orphan = client.containers.create(
            image=isolated_env.runner_click_image,
            command=["python", "-c", "print('orphan')"],
            labels={RTF_MANAGED_LABEL: "true", "repotask_forge.test_orphan": "1"},
        )
        active_ctr = client.containers.run(
            image=isolated_env.runner_click_image,
            command=["python", "-c", "import time; time.sleep(20)"],
            labels={RTF_MANAGED_LABEL: "true", RTF_RUN_ID_LABEL: active_run_id},
            detach=True,
        )
        with get_db() as db:
            removed = runner.reconcile_orphan_containers(db=db)
        assert removed >= 1
        assert client.containers.list(all=True, filters={"id": orphan.id}) == []
        # Active running container belonging to a live ExecutionRun MUST NOT be killed
        assert len(client.containers.list(all=True, filters={"id": active_ctr.id})) == 1
    finally:
        if active_ctr is not None:
            try:
                active_ctr.remove(force=True)
            except DockerException:
                pass
        client.close()

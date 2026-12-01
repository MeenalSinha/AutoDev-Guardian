# Runner Operations Guide (Phase 6)

## 1. Building Runner Images

Build the isolated `pallets/click` Python 3.12 runner image from repository root:

```bash
docker build -t repotask-forge/python-click-runner:3.12 runner/python-click-runner
```

Notice that build-time dependency installation (`git`, `less`, `pytest`, `flit-core`, `packaging`) happens during image build so runtime execution runs 100% offline with `--network=none`.

## 2. Configuration

Configured in [config.py](../../backend/core/config.py) and [backend/.env.example](../../backend/.env.example):

- `DOCKER_EXECUTABLE`, `DOCKER_HOST` (`RTF_DOCKER_ENDPOINT`)
- `RUNNER_CLICK_IMAGE`, `RUNNER_DEFAULT_PYTHON_IMAGE`
- `RUNNER_UID` (`10001`), `RUNNER_GID` (`10001`)
- `RUNNER_CPU_LIMIT` (`2.0`), `RUNNER_MEMORY_LIMIT` (`1g`), `RUNNER_PIDS_LIMIT` (`128`)
- `RUNNER_TIMEOUT_SEC` (`300`), `BASELINE_TIMEOUT_SEC` (`600`)
- `RUNNER_NETWORK_MODE` (`none`), `RUNNER_READONLY_ROOTFS` (`true`), `RUNNER_TMPFS_SIZE` (`128m`)
- `RUNNER_MAX_OUTPUT_BYTES` (`2097152`), `RUNNER_CONTAINER_WORKDIR` (`/workspace`), `RUNNER_CLEANUP_INTERVAL_SEC` (`300`)

## 3. Lifecycle & Orphan Reconciliation

- Active container IDs are tracked in Redis keyed by `job_id` ([cancellation.py](../../backend/worker/cancellation.py)) so cancellation signals terminate live containers cleanly.
- Every `ExecutionRun` row records `container_id`, `status`, `cleanup_status` (`pending` -> `cleaned` / `cleanup_failed`), exit code, duration, resource profile, and `stdout_artifact_id` / `stderr_artifact_id`.
- `ExecutionRunner.reconcile_orphan_containers()` lists only containers labeled `repotask_forge.managed=true` and removes stale orphans without affecting database or broker containers.

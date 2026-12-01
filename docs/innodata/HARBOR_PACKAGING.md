# Phase 13 — Harbor `0.25.0` Task Packaging (`HarborPackager`)

Implemented in [harbor_packager.py](../../backend/services/harbor_packager.py) for DAG Stage 12 (`harbor_task_packaging`):

## Directory Layout & Schema (`Harbor 0.25.0` / `schema_version = "1.4"`)
Each validated task package is assembled inside a staging workspace, verified atomically, and moved cleanly into `Settings.harbor_output_root/<job_id>/<task_slug>/`:
- `instruction.md`: Antileakage-verified task specification (LF-only).
- `task.toml`: Programmatically serialized via `tomli_w.dumps(...)` and schema-validated via `harbor.models.task.config.TaskConfig.model_validate_toml(...)`, configuring:
  - `[task]`: `name = "repotask-forge/<task_slug>"`, `version`, `description`
  - `[metadata]`: `repository`, `base_commit` (exact 40-char verified SHA), `task_slug`, `license`, `subsystem`, and `[metadata.harbor.lint].ignore` (`Settings.harbor_lint_ignored_rules`)
  - `[verifier]`: `timeout_sec`, `environment_mode` (`shared`)
  - `[agent]`: `timeout_sec`, non-root `user` (`Settings.harbor_runner_dockerfile_user`)
  - `[environment]`: `build_timeout_sec`, `os = "linux"`, `cpus`, `memory_mb`, `storage_mb`
- `environment/Dockerfile`: Digest-pinned base image (`Settings.harbor_base_docker_image`), pinned Python toolchain (`pip==`, `setuptools==`, `wheel==`, `pytest==`, `flit-core==`, `packaging==`), non-root user creation, offline editable install from `environment/repo/` (excluding `.git` and new feature tests).
- `solution/`: `reference.patch` and LF `solve.sh`.
- `tests/`: LF `test.sh`, `fail_to_pass.json`, `pass_to_pass.json`, and generated `test_*.py`.

## Deterministic Packaging & Provenance
Produces a deterministic POSIX `.tar.gz` archive stored via `ArtifactStore` (`harbor_package`) alongside a sorted per-file SHA-256 `manifest_json` and `package_checksum_sha256` on `HarborTask`.

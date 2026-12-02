# Phases 11–13 Reproducibility Report

- **Target Repository:** `pallets/click` (`8.5.1`)
- **Verified Upstream Commit SHA:** `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1` (independently verified via `git ls-remote --tags https://github.com/pallets/click.git "8.5.1*"`)
- **Deterministic Packaging Controls Verified:**
  1. `_create_deterministic_targz()` sorts all entries by relative POSIX path, zeroes tar metadata (`mtime=0`, `uid=0`, `gid=0`, `uname="root"`, `gname="root"`), normalizes permissions (`0o755` for `solution/solve.sh` and `tests/test.sh`; `0o644` for all other files), and writes via `gzip.GzipFile(..., mtime=0)` so the gzip header timestamp is fixed.
  2. Repeat-build comparison in `test_phase13_harbor_packager.py::test_packager_audit_baseline_integrity_version_immutability_collisions_and_determinism` confirmed `v1.package_checksum_sha256 == v2.package_checksum_sha256` across independent packaging runs (`v1` and `v2` stored immutably at `{task_slug}_v1` and `{task_slug}_v2`).
  3. All generated `reference.patch`, `solution/solve.sh`, `tests/test.sh`, `instruction.md`, `task.toml`, and `environment/Dockerfile` files normalize line endings to LF (`\n`).
  4. Verified Docker image digest (`build_environment_dockerfile()` smoke build): `sha256:4fdb461fa1ebc6d70130982e9f9faa0eed63163b1c25fe40c66e111eff3926d3` on pinned base `python:3.12-slim@sha256:423ed6ab25b1921a477529254bfeeabf5855151dc2c3141699a1bfc852199fbf`.
- **Known Non-Deterministic External Elements:**
  - `RUN apt-get update && apt-get install -y --no-install-recommends git` inside `environment/Dockerfile` pulls Debian Trixie `git` packages at Docker image build time (runtime task execution uses `--network=none` with zero network dependencies).
  - Live LLM completions vary by provider sampling when using live API keys; deterministic CI/audit suites use `httpx.MockTransport` fixtures.

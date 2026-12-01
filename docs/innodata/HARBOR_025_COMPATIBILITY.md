# Harbor `0.25.x` Compatibility Investigation

**Installed Version Verified:** `harbor==0.25.0` (in isolated `scratch/harbor_venv`, Python `3.14.2`).  
**Docker Environment Verified:** Docker Desktop `4.77.0` / Docker Engine `29.5.3` (`linux/amd64` via `desktop-linux` context).  
**Experiment Outcome:** **COMPATIBLE** — both `nop` (`reward = 0.0`) and `oracle` (`reward = 1.0`) validation runs succeeded end-to-end against Docker Desktop, with three critical `0.25.0` platform nuances documented below.

---

## 1. Installation & Environment Findings

1. **Installation:** `pip install "harbor==0.25.*"` resolved to `harbor-0.25.0` cleanly on Python `3.14.2` (requires `Python >=3.12`, verified in `harbor/cli/utils.py:105`).
2. **CLI Availability:** `harbor.exe --version` outputs `0.25.0`. Core subcommands verified: `run`, `lint`, `check`, `init`, `exec`, `task`, `dataset`, `job`, `trial`, `view`.
3. **Sandbox Limitation (Host vs. Agent Sandbox):** Inside Antigravity's restricted sandbox, `harbor run` fails preflight with `Docker daemon is not running` because `.docker/config.json` and `\\.\pipe\docker_engine` are blocked by sandbox ACLs. Running `harbor run` on the host (with `BypassSandbox: true`) connects to Docker Desktop and executes cleanly. In production RepoTask Forge, the dedicated execution worker must have controlled access to the Docker socket/daemon, isolated from the FastAPI API process.

---

## 2. Verified Harbor `0.25.0` Task Interface

Inspected directly from `harbor/models/task/config.py`, `harbor/models/task/paths.py`, `harbor/models/task/task.py`, `harbor/verifier/verifier.py`, `harbor/agents/nop.py`, and `harbor/agents/oracle.py`.

### 2.1 Directory Layout (`TaskPaths`)
```text
<task_dir>/
├── instruction.md          # Complete task specification (ONLY file visible to evaluated agent)
├── task.toml               # TaskConfig (schema_version = "1.4" or "version")
├── environment/
│   └── Dockerfile          # Builds task image starting from verified base commit
├── solution/
│   ├── solve.sh            # Executed by OracleAgent inside container (/solution/solve.sh)
│   └── reference.patch     # Optional patch file applied by solve.sh
└── tests/
    ├── test.sh             # Executed by Verifier (/tests/test.sh), writes reward file
    ├── fail_to_pass.json   # SWE-bench-style list of new feature test nodeids
    ├── pass_to_pass.json   # SWE-bench-style list of baseline regression test nodeids
    └── test_*.py           # New feature test module(s) copied into /tests/
```

### 2.2 `task.toml` Schema (`TaskConfig`)
- `schema_version = "1.4"` (also accepts legacy `version` key).
- `[task]`: `name` (`org/name` regex validated, no `..`), `version`, `description`, `authors` (`[{name, email}]`), `keywords`.
- `[metadata]`: arbitrary dict — **must include `base_commit` (40-char SHA)**, `repository`, `license`, and optionally `[metadata.harbor.lint] ignore = ["shared-verifier"]`.
- `[environment]`: `build_timeout_sec` (`600.0`), `docker_image` (optional prebuilt), `os` (`"linux"` default or `"windows"`), `cpus`, `memory_mb`, `storage_mb`, `workdir`, `env`, `network_mode` (`"public"` default, `"no-network"`, `"allowlist"`), `healthcheck`.
- `[agent]`: `timeout_sec`, `user`, `network_mode`.
- `[verifier]`: `timeout_sec` (`600.0`), `user`, `environment_mode` (`"shared"` or `"separate"`), `env`, `network_mode`.
- `[solution]`: `env`.

### 2.3 Container Execution & Paths (`EnvironmentPaths` for Linux)
- `/logs/agent/` <-> `<trial_dir>/agent/` (Oracle writes `oracle.txt` here)
- `/logs/verifier/` <-> `<trial_dir>/verifier/` (Verifier writes `test-stdout.txt`, `reward.txt` or `reward.json`, and optional `ctrf.json`)
- `/logs/artifacts/` <-> `<trial_dir>/artifacts/`
- `/solution/` <- uploaded from `solution/` by `OracleAgent`, then executes `/solution/solve.sh` (`chmod +x` run as `root` automatically).
- `/tests/` <- uploaded from `tests/` by `Verifier`, then executes `/tests/test.sh` (`chmod +x` run as `root` automatically).

### 2.4 Reward Parsing (`Verifier`)
- `Verifier.verify()` checks `/logs/verifier/reward.json` first, then `/logs/verifier/reward.txt`.
- Note: **The filename is `reward.json` (singular)** (`EnvironmentPaths.reward_json_path`), not `rewards.json` as mistakenly written in Harbor's own template comment (`template-task/tests/test.sh`).
- If neither file exists or is empty or contains non-finite/non-numeric values, Harbor raises `RewardFileNotFoundError`, `RewardFileEmptyError`, or `VerifierOutputParseError`, setting `verifier_result = null` (`exception_info` populated).

---

## 3. Critical `0.25.0` Compatibility Findings & Gotchas

1. **`verifier.environment_mode = "shared"` vs. `"separate"` (`shared-verifier` lint rule):**
   - `harbor init` scaffolds `environment_mode = "separate"`, where the verifier runs in a fresh container that does **not** see `solve.sh`'s edits to `/app`.
   - For repository code-modification tasks (like `pallets/click`), `task.toml` **must** use `environment_mode = "shared"` (or omit `[verifier].environment` and `tests/Dockerfile`).
   - Running `harbor lint` flags `environment_mode = "shared"` under the default `shared-verifier` rule unless `[metadata.harbor.lint] ignore = ["shared-verifier"]` is declared in `task.toml`. With that ignore rule, `harbor lint --json` returned `[]` (exit code `0`).

2. **`network_mode = "no-network"` Rejected on Docker Desktop WSL2:**
   - Testing `network_mode = "no-network"` failed immediately with:
     `ValueError: network_mode='no-network' is not supported by EnvironmentType.DOCKER environment.`
   - Root cause verified in `harbor/environments/docker/docker.py:124-130, 210-217, 333`: Harbor's Docker egress-control sidecar requires Linux kernel `CONFIG_NFT_FIB_INET=[ym]`, which Docker Desktop's WSL2 kernel lacks, setting `capabilities.disable_internet = False`.
   - **Mitigation:** Omit `network_mode = "no-network"` from `task.toml` for Docker Desktop compatibility while ensuring **zero external network calls** inside `solve.sh` and `test.sh` (all Click dependencies installed at Docker build time; tests execute offline; static verifier checks block network imports/URLs in generated tests).

3. **Windows CRLF Line Endings in Shell Scripts:**
   - Creating `solve.sh` or `test.sh` on Windows with `\r\n` causes `/bin/bash^M: bad interpreter` or syntax errors inside Linux containers. Task packager must enforce `newline="\n"` when writing all shell scripts, patches, and Dockerfiles.

4. **Shared `test.sh` Template Network Call:**
   - Harbor's built-in `shared-pytest-tests/test.sh` runs `apt-get update && curl -LsSf https://astral.sh/uv/...`, violating the competition rule forbidding external network access during test execution. RepoTask Forge must generate a custom offline `tests/test.sh` using the pre-installed container `pytest`.

---

## 4. Minimal Compatibility Experiment Results

A disposable minimal Python task (`repotask-forge/minimal-check`, `python:3.12-slim`) was constructed and executed via the exact competition CLI flags:

1. **Lint Check:**
   - Command: `harbor lint <task_dir> --json`
   - Result: Exit code `0`, `[]` (after setting `[metadata.harbor.lint] ignore = ["shared-verifier"]`).

2. **Crash / Error Representation Check (observed during initial iteration):**
   - When `tests/test.sh` failed with a Python `SyntaxError` before writing `reward.txt`:
   - CLI reported `Trials: 0 | Exceptions: 1 | Mean: 0.000`, `Exception: RewardFileNotFoundError`, `verifier_result: null`.

3. **NOP Validation (`-a nop`):**
   - Command: `harbor run -p <task_dir> -a nop -k 1 -o <out_dir> --no-delete -y`
   - Result: Exit code `0`, **`Trials: 1 | Exceptions: 0 | Mean: 0.000`**, `Reward: 0.0`, runtime `14s`.
   - Verified `result.json`: `verifier_result.rewards = {"reward": 0.0}`, `exception_info = null`, `verifier_environment_mode = "shared"`.

4. **ORACLE Validation (`-a oracle`):**
   - Command: `harbor run -p <task_dir> -a oracle -k 1 -o <out_dir> --no-delete -y`
   - Result: Exit code `0`, **`Trials: 1 | Exceptions: 0 | Mean: 1.000`**, `Reward: 1.0`, runtime `15s`.
   - Verified `result.json`: `verifier_result.rewards = {"reward": 1.0}`, `exception_info = null`, `test-stdout.txt`: `p2p=True f2p=True reward=1.0`.

5. **Cleanup:** Test containers created under `--no-delete` were removed after inspecting outputs.

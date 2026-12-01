# Execution Runner Security Controls & Threat Mitigation (Phase 6)

## 1. Enforced Container Controls

Every untrusted container created by [execution_runner.py](../../backend/services/execution_runner.py) enforces all of the following Docker Engine runtime constraints and verifies them via `container.attrs` inspection:

| Control | Enforced Value | Threat Mitigated |
| :--- | :--- | :--- |
| Non-root user | `RUNNER_UID:RUNNER_GID` (`10001:10001`, UID/GID `0` forbidden) | Container privilege escalation / root mount access |
| Capabilities | `cap_drop=["ALL"]` (`CapEff: 0000000000000000`) | Kernel capability abuse |
| Privilege escalation | `security_opt=["no-new-privileges:true"]` (`NoNewPrivs: 1`) | Setuid binary / execve privilege gain |
| Network isolation | `network_mode="none"`, `network_disabled=True` | Data exfiltration, PyPI tampering, SSRF to Redis/PG/metadata |
| Root filesystem | `read_only=True` | Persistent image mutation or binary tampering |
| Temp filesystem | `tmpfs={"/tmp": "rw,nosuid,nodev,size=128m"}` (`noexec` by daemon) | `/tmp` exhaustion & executable drop bombs |
| Workspace isolation | Per-run copy in `TEMP_ROOT` excluding `.git`, deleted in `finally` | Cross-run contamination & git history/baseline corruption |
| Compute limits | `nano_cpus=2.0e9`, `mem_limit=1g`, `memswap_limit=1g`, `pids_limit=128` | CPU starvation, OOM DoS, fork bombs |
| Environment allowlist | Explicit non-secret vars (`build_safe_container_env`) | Credential theft (`JWT_SECRET_KEY`, `DATABASE_URL`, `REDIS_URL`, `AI_API_KEY`) |
| Bounded capture & timeouts | `RUNNER_TIMEOUT_SEC` kill + `RUNNER_MAX_OUTPUT_BYTES` truncation | Infinite hangs & log-flood disk exhaustion |

## 2. Fail-Closed Guarantees

- When Docker Engine is offline, unreachable, or lacks the approved image, `ExecutionRunner` persists `ExecutionRun` (`infrastructure_error` or `blocked`) and returns explicit failure classification. Host `subprocess` fallback is never permitted.
- Untrusted JUnit XML outputs are parsed exclusively with `defusedxml` in [baseline_service.py](../../backend/services/baseline_service.py), mitigating XML entity expansion and external entity attacks (CWE-20).

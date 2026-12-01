# Security Findings & Remediation Log — Phases 4, 5 & 6

**Date:** 2026-12-01  
**Static Analysis Tool:** Bandit (`python -m bandit -r api core worker services -ll`)  
**Result after Remediation:** **0 Medium, 0 High issues** across `11,056` lines scanned.

## Findings Caught & Remediated During Implementation & Testing

| ID | Severity | Finding | Remediation Applied |
| :--- | :--- | :--- | :--- |
| **F-46-01** | **High** | API `JobCreateRequest.config_snapshot` originally lacked rejection of internal `local_fixture_path` / `allow_local_fixture` keys, creating a theoretical path-injection surface from HTTP callers. | Added `@field_validator("config_snapshot")` in [forge_routes.py](../../backend/api/forge_routes.py) rejecting internal fixture keys on HTTP requests; `RepoAcquirer` also enforces `app_env != "production"` and explicit `allow_local_fixture=True`. |
| **F-46-02** | **High** | Git reference inputs in `CommitSelector` / `RepoAcquirer` starting with `-` (e.g. `--upload-pack=...`) could trigger Git option injection if passed unvalidated. | Added `validate_git_ref_input` rejecting leading `-`, `..`, `@{`, and shell/control chars plus `--` positional separators in [repo_service.py](../../backend/services/repo_service.py). |
| **F-46-03** | **Medium** | Untrusted container JUnit XML reports were parsed using stdlib `xml.etree.ElementTree.fromstring` (Bandit B314 / CWE-20 XXE risk). | Replaced with `defusedxml.ElementTree.fromstring` in [baseline_service.py](../../backend/services/baseline_service.py) and added `defusedxml==0.7.1` to [requirements.txt](../../backend/requirements.txt). |
| **F-46-04** | **Medium** | Failed Git cleanup on Windows left read-only `.git/objects` files behind during quota rejection cleanup (`shutil.rmtree(..., ignore_errors=True)`). | Added `_safe_rmtree` with `stat.S_IWRITE` permission clearing in [repo_service.py](../../backend/services/repo_service.py), verified by `test_repo_acquirer_enforces_size_quota_and_cleans_up`. |
| **F-46-05** | **Medium** | Re-acquiring the same verified repository commit crashed Stage 3 with PostgreSQL `UniqueViolation` on `uq_snapshot_repo_sha`. | Made `persist_verified_snapshot` idempotent via `SnapshotRepository.get_by_repo_and_sha` lookup and update in [repo_service.py](../../backend/services/repo_service.py). |
| **F-46-06** | **Medium** | Real `pallets/click` `8.5.1` container run failed `27` `test_echo_via_pager` tests (missing `less` binary) and `3` `test_termui.py` tests (Docker `tmpfs` `/tmp` defaults to `noexec`). | Added `less` in [Dockerfile](../../runner/python-click-runner/Dockerfile) and passed `--basetemp=.rtf_tmp` inside ephemeral `/workspace` so `/tmp` remains `noexec` while all `2434` baseline tests pass cleanly (`0 failed`). |
| **F-46-07** | **Low/Info** | Bandit flagged container-internal `/tmp` constants (`B108`) inside `_SAFE_BASE_ENV` and Docker `tmpfs` mount dictionary in `execution_runner.py`. | Verified host temp dirs use `PathManager.get_temp_dir()` strictly and annotated in-container `tmpfs` `/tmp` constants cleanly with `# nosec B108`. |

# Phase 13 — Harbor Validation & Lint Gate

Before any packaged task transitions to `HarborTask.status = "packaged"`, `HarborPackager.package_task(...)` runs three mandatory verification gates on the staging directory:

1. **Visibility & Anti-Leakage Verification (`check_visibility_separation`)**:
   - Verifies `instruction.md` does not expose `/solution/solve.sh`, `/tests/test.sh`, `fail_to_pass.json`, `pass_to_pass.json`, or `diff --git`.
   - Verifies `environment/Dockerfile` uses LF-only endings and never `COPY`/`ADD`s solution or test files.
   - Verifies `environment/repo` exposes no `.git` history and no newly generated feature test file pre-exists inside `environment/repo/tests/`.
2. **Harbor Python SDK Structural Check**:
   - Executes `harbor.models.task.task.Task.is_valid_dir(staging_dir, disable_verification=False)` confirming valid layout, TOML schema, instruction text, and OS-compatible test entrypoint.
3. **Harbor CLI Linter (`harbor lint --json`)**:
   - Invokes `[Settings.harbor_cli_executable, "lint", "--json", str(staging_dir)]` (`shell=False`), enforcing exit code `0` and zero lint findings.
   - If validation fails, persists a `HarborTask` record with `status="lint_failed"` and detailed `lint_report_json` without promoting the staging folder into the validated export path.

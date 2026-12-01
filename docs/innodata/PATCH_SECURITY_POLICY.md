# Phase 11 — Patch Security & Offline Policy

## Forbidden Diff Targets (`Settings.patch_forbidden_path_prefixes`)
Reference implementations may only create or modify application source files; edits targeting test suites, CI workflows, environment definitions, solution scripts, or git metadata are rejected automatically:
- `.git/`, `tests/`, `test/`, `.github/`, `solution/`, `environment/`, `.env`

## Forbidden Imports & Execution Calls (`ASTPolicyChecker`)
Configured dynamically via `Settings.patch_forbidden_imports` and `Settings.patch_forbidden_calls` inside [offline_policy.py](../../backend/services/offline_policy.py):
- **Forbidden Imports**: `socket`, `urllib`, `urllib3`, `requests`, `httpx`, `aiohttp`, `ftplib`, `poplib`, `imaplib`, `smtplib`, `telnetlib`, `xmlrpc`, `ctypes`, `cffi`, `pty`, `paramiko`
- **Forbidden Calls**: `eval`, `exec`, `compile`, `__import__`, `os.system`, `os.popen`, `subprocess.run`, `subprocess.Popen`, `subprocess.call`, `subprocess.check_call`, `subprocess.check_output`, `webbrowser.open`
- **External Network URLs**: Rejected across source literals (allowing only `localhost`, `127.0.0.1`, `example.com`, `example.org`).

## Host Protection Guarantees
- All `git clone` / `git apply` checks run inside ephemeral `PathManager` directories under `TEMP_ROOT` with `shell=False` and cleanup inside `finally`.
- All target repository syntax checks execute inside `ExecutionRunner` Docker sandboxes, never executing untrusted target modules on the host OS.

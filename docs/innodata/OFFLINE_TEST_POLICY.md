# Phase 12 — Offline & Anti-Tautology Test Policy

Enforced via [offline_policy.py](../../backend/services/offline_policy.py) (`ASTPolicyChecker`) and configurable via [config.py](../../backend/core/config.py):

- **Forbidden Test Imports (`testgen_forbidden_imports`)**: `socket`, `urllib`, `urllib3`, `requests`, `httpx`, `aiohttp`, `ftplib`, `smtplib`, `ctypes`, `cffi`, `pty`, `paramiko`, `pip`.
- **Forbidden Calls (`testgen_forbidden_calls`)**: `eval`, `exec`, `compile`, `__import__`, `os.system`, `os.popen`, `subprocess.run`, `subprocess.Popen`, `subprocess.call`, `subprocess.check_call`, `subprocess.check_output`, `webbrowser.open`.
- **Network Literal Rejection**: Rejects non-local HTTP/HTTPS URLs (`localhost`, `127.0.0.1`, `example.com`, `example.org` exempted).
- **Anti-Tautology**: Parses AST of every `test_*` function and rejects empty bodies, `pass`, `assert True`, and constant equality (`assert 1 == 1`), enforcing at least `Settings.testgen_min_test_functions` real tests.
- **Script Verification (`validate_harbor_test_sh`)**: Rejects CRLF endings and any runtime `pip install`, `curl`, `wget`, or `git clone` invocations inside `tests/test.sh`.

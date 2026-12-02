# Secret Scanning & Copy-Only Redaction (`THR-06`, Phase 16)

Implemented in [secret_scanner.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/services/secret_scanner.py) extending [core/redaction.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/core/redaction.py).

## Enforced Controls

1. **Copy-Only Redaction:** Scans and redacts only staged export copies inside an isolated temporary directory; internal stored `Artifact` files are never mutated.
2. **Covered Patterns:**
   - Private key PEM/SSH/PGP blocks (`-----BEGIN ... PRIVATE KEY-----`)
   - Cloud & VCS tokens (`AKIA...`, `ASIA...`, `ghp_/gho_/ghu_/ghs_/ghr_`, `github_pat_`, `glpat-`, `sk-`, `sk-ant-`, `hf_`, `AIza`, `xox...`)
   - JWTs (`eyJ...`), HTTP `Authorization` / `Cookie` / `X-API-Key` headers
   - Database / Redis URL credentials (`scheme://user:password@host`)
   - Sensitive key names in JSON & key=value pairs (`password`, `secret`, `api_key`, `jwt_secret_key`, `bootstrap_admin_password`, etc.)
   - Configured `settings.evidence_extra_secret_patterns`
3. **Fail-Closed Blocking (`SecretScanBlockedError`):**
   - Forbidden sensitive filenames (`.env*`, `id_rsa*`, `id_ed25519*`, `.npmrc`, `.pypirc`, `.netrc`, `credentials.json`, `service-account*.json`, `.pem`, `.key`, `.p12`, `.pfx`, `.keystore`, `.jks`).
   - Binary/non-UTF-8 files or Harbor `environment/repo/` entries containing detected secret patterns.
   - Any post-redaction re-scan residual secret match.

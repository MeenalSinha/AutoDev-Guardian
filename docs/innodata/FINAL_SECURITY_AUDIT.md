# Final Pre-Submission Security Audit

1. **Backend SAST:** `python -m bandit -q -r backend/api backend/core backend/worker backend/services -ll` -> **0 Medium/High findings** (exit `0`).
2. **Frontend `SEC-09`:** Legacy `Login.js` removed; zero hardcoded passwords/tokens in `frontend/src/`; `package-lock.json` synced for `npm ci`. `npm audit --omit=dev` documents `react-router` advisories (`react-router-dom` `^6.21.3`); mitigated by internal route constants and SPA-only rendering.
3. **Secret Hygiene:** `.env` is absent/untracked; `.env.example` contains placeholders only; `SecretScanner` enforces copy-only redaction and blocks unredactable secrets.
4. **Docker & Nginx:** `backend` has zero Docker socket mount; `frontend/Dockerfile` uses `npm ci` + `wget` healthcheck; `frontend/nginx.conf` disables buffering on SSE `/api/jobs/*/events`.

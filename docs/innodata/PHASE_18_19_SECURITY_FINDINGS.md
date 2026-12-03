# Phase 18–19 Security Findings

- **Backend SAST (`bandit -ll`):** 0 Medium/High findings.
- **`SEC-09` (Frontend):** Legacy `Login.js` hardcoded credential hints removed; `npm audit --omit=dev` documents `react-router` `6.0.0 - 7.18.2` advisories (mitigated via internal route constants and SPA-only rendering without major-version upgrade to v7).
- **Nginx & Dockerfile:** Unbuffered SSE proxy, `npm ci`, `wget` healthcheck, zero secrets in `.env.example` or `VITE_*` variables.
- **Open Critical/High Security Issues:** None.

# Frontend Security & SEC-09 Remediation

1. **SEC-09 Credential Hints Removed:** Replaced legacy `Login.js` with `LoginPage.jsx`; zero hardcoded passwords, demo credential hints, or embedded tokens exist in `frontend/src/`.
2. **No Query-String JWTs:** `usePipelineEvents.js` uses `fetch()` with `Authorization: Bearer` headers rather than browser `EventSource` URL query tokens.
3. **RBAC UI Enforcement:** `OperatorRoute` and `isOperator` (`operator` / `admin`) gate job creation, repo acquisition, stage retry, job cancellation, Harbor re-validation, and evidence export controls (enforced server-side by backend dependencies as well).
4. **Lockfile & Dependency Audit (`npm audit` / `npm ci`):**
   - Synced `frontend/package-lock.json` (`@types/react@18.3.32`, `@types/prop-types@15.7.15`) so `npm ci` runs reproducibly without `--legacy-peer-deps`.
   - `npm audit --omit=dev` reports `react-router` `6.0.0 - 7.18.2` (`GHSA-wrjc-x8rr-h8h6`, `GHSA-7m2v-44vx-v55w`, `GHSA-x8j4-g9rr-8j87`, `GHSA-337j-9hxr-rhxg`; fix requires major upgrade `react-router-dom@7.18.7`). Mitigated by using only internal route constants in `<Link>`/`navigate()` and client-side SPA routing (no SSR hydration).
   - Dev-only advisories (`vitest`, `esbuild`, `tinypool`) do not ship in the Nginx production image.
5. **Production Container (`frontend/Dockerfile`, `frontend/nginx.conf`):**
   - Uses `npm ci` + `npm run build`.
   - Dedicated `/api/jobs/[^/]+/events` Nginx location disables `proxy_buffering` and sets `proxy_read_timeout 3600s` for SSE.
   - `HEALTHCHECK` uses `wget -qO- http://127.0.0.1/nginx-health` (present in `nginx:1.25-alpine`, replacing missing `curl`).

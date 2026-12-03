# Frontend Testing & Build Verification

- **Unit & Integration (`Vitest` + `React Testing Library` + `jsdom`):**
  - `frontend/src/services/forgeApi.test.js`: 4 tests (Bearer auth header attachment, 401 token clearing + no retry loop, Harbor validation URL construction, `parseSseChunk` frame + heartbeat parsing).
  - `frontend/src/App.test.jsx`: 3 tests (unauthenticated redirect to `LoginPage` + absence of hardcoded credentials, authenticated `DashboardPage` real API rendering, `CommandCenterPage` 18-stage view + `HarborValidationPage` navigation & reward display).
  - Command: `cd frontend && npm ci && npm test` -> **2 test files passed, 7 tests passed in 4.17s**.
- **Production Build:**
  - Command: `cd frontend && npm run build` -> **built in 1.29s**, `main` `19.16 kB` (`gzip: 6.44 kB`), `react-vendor` `163.87 kB` (`gzip: 53.44 kB`), route chunks `0.52 kB – 7.97 kB`, zero chunk-size warnings.
- **Docker Image Build:** **BLOCKED** on this host (`com.docker.service` Stopped).

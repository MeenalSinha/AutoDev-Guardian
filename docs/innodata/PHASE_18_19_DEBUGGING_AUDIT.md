# Phase 18–19 Debugging Audit

1. **`AUD-18-01` (`MEDIUM`) — Out-of-sync `frontend/package-lock.json` & legacy Dockerfile flags (FIXED):**
   - `npm ci` failed with `Missing: @types/react@18.3.32` and `@types/prop-types@15.7.15`. Synced `frontend/package-lock.json` and updated `frontend/Dockerfile` to use `npm ci` and `wget -qO- http://127.0.0.1/nginx-health` (replacing missing `curl`).
2. **`AUD-18-02` (`MEDIUM`) — Nginx SSE Buffering (FIXED):**
   - Added `location ~ ^/api/jobs/[^/]+/events$` in `frontend/nginx.conf` with `proxy_buffering off; proxy_cache off; proxy_read_timeout 3600s;`.
3. **`AUD-19-01` (`MEDIUM`) — Missing `REDIS_PASSWORD` in `.env.example` (FIXED):**
   - `docker compose --env-file .env.example config --quiet` failed until `REDIS_PASSWORD` placeholder was added.
4. **`AUD-19-02` (`INFORMATIONAL`) — Host Docker Daemon & `.env` Absent (BLOCKED):**
   - `com.docker.service` Stopped and `.env` absent on Windows host; live Docker/Harbor/competition run blocked.

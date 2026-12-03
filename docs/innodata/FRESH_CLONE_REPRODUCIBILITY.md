# Fresh-Clone Reproducibility Guide

1. **Clone & Configure:**
   ```bash
   git clone https://github.com/MeenalSinha/AutoDev-Guardian.git
   cd AutoDev-Guardian
   cp .env.example .env
   # Populate POSTGRES_PASSWORD, JWT_SECRET_KEY, and LLM API keys in .env
   ```
2. **Validate & Start Stack:**
   ```bash
   docker compose config --quiet
   docker compose up -d --build
   docker compose ps
   ```
3. **Database Migrations:**
   ```bash
   docker compose exec backend python -m alembic upgrade head
   ```
4. **Run Competition Job:**
   - Register/authenticate via `/api/auth/register` or `/login` in the UI (`http://localhost`).
   - Acquire `pallets/click` (`8.5.1` -> `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`) and launch a 5-task generation job.
   - Monitor the 18 stages in `/jobs/:jobId/command-center`, verify NOP (`0.0`) & ORACLE (`1.0`) in `/jobs/:jobId/validations`, and export the ZIP bundle in `/jobs/:jobId/evidence`.
5. **Host Verification Status:** `docker compose --env-file .env.example config --quiet` validated; live `docker compose up` **BLOCKED** on this host (`com.docker.service` Stopped).

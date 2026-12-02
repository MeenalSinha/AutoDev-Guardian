# Health Check Specification (Phase 17)

Implemented in [health_routes.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/api/health_routes.py).

- **`GET /health` & `GET /health/live`** (`200 OK`, Public): Lightweight process liveness check exposing only service name & version.
- **`GET /health/ready`** (`200 OK` / `503 Service Unavailable`, Public): Verifies live database connectivity cleanly without leaking DSNs.
- **`GET /health/infrastructure`** (`200 OK`, Operator/Admin RBAC): Inspects `database`, `redis`, `celery_worker`, `artifact_storage`, and `harbor_runner_telemetry`, returning component states (`HEALTHY`, `DEGRADED`, `UNHEALTHY`, `UNKNOWN`). The FastAPI API process never imports `docker` or mounts `/var/run/docker.sock`; container health comes strictly from worker ping/telemetry.

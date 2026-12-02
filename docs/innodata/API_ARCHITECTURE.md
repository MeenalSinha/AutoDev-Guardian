# API Architecture (Phase 17)

Phase 17 modularizes RepoTask Forge's FastAPI surface into focused thin routers backed by centralized Pydantic v2 schemas in [api/schemas/phase17.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/api/schemas/phase17.py) and mounted cleanly alongside legacy/forge routes in [main.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/main.py).

## Router Layout

| Router Module | Prefix | Responsibility |
| --- | --- | --- |
| [repo_routes.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/api/repo_routes.py) | `/api` | Repository acquisition & paginated snapshot listing (`RepoAcquirer`, `CleanRepoVerifier`, `CommitSelector`, `RepositoryIdentityVerifier`) |
| [job_routes.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/api/job_routes.py) | `/api` | Paginated `GET /api/jobs`, quality & diversity reports, evidence bundle export/list/download (`BundleExporter`) |
| [task_routes.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/api/task_routes.py) | `/api` | On-demand Harbor validation dispatch (`celery_validation_queue`), mutation report & package `.tar.gz` stream |
| [event_routes.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/api/event_routes.py) | `/api` | Durable SSE streaming (`Last-Event-ID`, Redis Pub/Sub + DB polling fallback, heartbeats, client cap) |
| [health_routes.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/api/health_routes.py) | `/` | Public `/health`, `/health/live`, `/health/ready`, authenticated `/health/infrastructure` |
| [metrics_routes.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/api/metrics_routes.py) | `/` | Prometheus `/metrics` OpenMetrics exposition |

All OpenAPI 3.x paths and `operationId` values are verified unique by `test_phase17_openapi.py`.

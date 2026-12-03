# Technical Explanation — RepoTask Forge

## 1. Project Overview
RepoTask Forge is an automated, self-validating coding benchmark and task-generation factory built on the AutoDev-Guardian platform. It transforms an approved open-source repository (`pallets/click` at `8.5.1` / `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`) into five substantively different, independently verifiable feature-development tasks packaged for Harbor `0.25.x`.

## 2. 18-Stage Architecture
```text
Repo Acquisition -> Identity Verification -> Stable Commit Selection -> Baseline Test Verification
  -> Repository Intelligence -> Feature Discovery -> Novelty Verification -> Spec Generation
  -> Reference Patch Generation -> Feature Test Generation -> Regression Selection
  -> Harbor Packaging -> NOP Validation (0.0) -> ORACLE Validation (1.0)
  -> Mutation & Quality Assessment -> Diversity Verification -> Package Assembly -> Evidence Export
```

## 3. Technology Stack
- **Backend:** Python 3.12+/3.14, FastAPI, SQLAlchemy 2, Alembic, Pydantic, Celery, Redis, PostgreSQL 16.
- **Validation & Quality:** Harbor `0.25.0` CLI/SDK, Docker (`tecnativa/docker-socket-proxy:0.3.0`), `pytest`, AST mutation testing (`services/quality/`).
- **Frontend:** React 18, Vite 5, React Router 6, Vitest + React Testing Library.
- **Observability:** Prometheus `/metrics`, durable `JobEvent` PostgreSQL ledger + Redis Pub/Sub SSE.

## 4. Language Support Scope
- **Complete Support:** `pallets/click` (Python / `pip install -e .` / `pytest`).
- **Allowlisted Only (Not Claimed Complete for Competition Run):** `colinhacks/zod`, `open-source-parsers/jsoncpp`.

## 5. Security & Reproducibility
- Docker socket is never mounted in `backend`; `harbor-worker` uses `harbor-docker-proxy` with `SWARM=0`, `AUTH=0`, `SECRETS=0`.
- Evidence bundles use deterministic ZIP timestamps `(1980,1,1,0,0,0)`, sorted archive order, `SHA256SUMS.json`, and copy-only `SecretScanner` redaction.
- **Current Run Status:** Live Phase 19 competition execution on this Windows host is **BLOCKED** because `com.docker.service` is stopped and `.env` LLM credentials are not configured.

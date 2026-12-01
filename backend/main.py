"""
RepoTask Forge — FastAPI Application Entrypoint.

Boot order:
1. Load & validate centralized Settings (explicit local `.env` only, no parent walk)
2. Configure structured logging with secret redaction
3. Define lifespan (PathManager roots, allowlist verification, DB health check)
4. Instantiate FastAPI app with Request-ID correlation, ASGI request body size
   limit (Content-Length + chunked streams), CORS, and rate limiting
5. Register API, Forge, and Auth routers + limited public health endpoints
"""
from __future__ import annotations

import logging
import re
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from core.config import Settings, get_settings
from core.logging_config import setup_logging
from core.middleware import (
    RequestBodySizeLimitMiddleware,
    RequestCorrelationMiddleware,
)
from core.path_manager import PathManager
from core.repo_allowlist import get_repository_allowlist

# ── 1. Settings & Logging ─────────────────────────────────────────────────────
settings = get_settings()
setup_logging(settings)
logger = logging.getLogger(__name__)

# ── 2. Remaining imports (settings & logging configured) ──────────────────────
from api.auth_routes import router as auth_router
from api.forge_routes import forge_router
from api.routes import router as api_router
from core.database import (
    check_database_health,
    configure_database,
    create_tables,
    dispose_database,
)
from core.state import state


def create_app(app_settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application from validated Settings."""
    cfg = app_settings or get_settings()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        logger.info("Starting %s (%s)...", cfg.app_name, cfg.app_env)
        logger.info("Configuration summary: %s", cfg.safe_summary())
        PathManager.from_settings(cfg).ensure_base_directories()
        get_repository_allowlist(cfg.repo_allowlist_path)
        configure_database(cfg)
        if cfg.app_env != "production":
            create_tables()
        health_info = check_database_health()
        if not health_info["ok"]:
            raise RuntimeError("Database connectivity check failed during startup.")
        state.init_db()
        logger.info("%s ready.", cfg.app_name)
        yield
        dispose_database()
        logger.info("%s shutting down.", cfg.app_name)

    limiter = Limiter(key_func=get_remote_address)

    application = FastAPI(
        lifespan=lifespan,
        title=cfg.app_name,
        description="Automated, Repository-Aware Coding Benchmark and Task-Generation Platform",
        version=cfg.app_version,
        docs_url="/api/docs" if cfg.app_env != "production" else None,
        redoc_url="/api/redoc" if cfg.app_env != "production" else None,
    )

    application.state.limiter = limiter
    application.state.settings = cfg
    application.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

    application.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", cfg.request_id_header],
    )

    application.add_middleware(
        RequestBodySizeLimitMiddleware,
        max_bytes=cfg.max_request_size_bytes,
    )
    application.add_middleware(
        RequestCorrelationMiddleware,
        header_name=cfg.request_id_header,
    )

    application.include_router(api_router, prefix="/api")
    application.include_router(forge_router, prefix="/api")
    application.include_router(auth_router, prefix="/api")

    @application.get("/health")
    def health():
        """Public liveness endpoint — exposes no internal config or credentials."""
        return {
            "status": "ok",
            "service": cfg.app_name,
            "version": cfg.app_version,
        }

    @application.get("/health/ready")
    def readiness():
        """Public readiness endpoint — minimal status without infrastructure details."""
        db_status = check_database_health()
        if not db_status["ok"]:
            return JSONResponse(
                status_code=503,
                content={"status": "not_ready", "database": "unavailable"},
            )
        return {"status": "ready", "database": "ok"}

    return application


app = create_app(settings)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.app_env == "development",
    )

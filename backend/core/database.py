"""
SQLAlchemy 2.0 database engine, session lifecycle, health checks, and configuration.

- Production uses PostgreSQL managed exclusively via Alembic migrations.
- `create_tables()` is restricted to development/test environments and never runs
  in production startup.
"""
from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from typing import Any, Generator, Optional

from fastapi import Request
from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from core.config import Settings, get_settings
from core.models import (
    Base,
    PipelineLogModel,
    PipelineModel,
    ResearchSessionModel,
    UserModel,
)
from core.redaction import redact_url_credentials
from core.repositories import PipelineRepository, ResearchRepository

logger = logging.getLogger(__name__)


def build_engine(settings: Optional[Settings] = None) -> Engine:
    """Create a configured SQLAlchemy 2.0 Engine from centralized Settings."""
    cfg = settings or get_settings()
    db_url = cfg.get_database_url()
    is_sqlite = db_url.startswith("sqlite")

    kwargs: dict[str, Any] = {
        "echo": cfg.db_echo,
        "pool_pre_ping": True,
    }
    if is_sqlite:
        kwargs["connect_args"] = {"check_same_thread": False}
    else:
        kwargs["pool_size"] = cfg.db_pool_size
        kwargs["max_overflow"] = cfg.db_max_overflow
        kwargs["pool_timeout"] = cfg.db_pool_timeout
        kwargs["pool_recycle"] = cfg.db_pool_recycle

    new_engine = create_engine(db_url, **kwargs)
    if is_sqlite:
        @event.listens_for(new_engine, "connect")
        def set_sqlite_pragma(dbapi_conn, _record):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA busy_timeout=5000")
            cur.close()
    return new_engine


_db_lock = threading.RLock()


class DatabaseManager:
    """App-scoped SQLAlchemy Engine and SessionLocal lifecycle owner."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()
        self.database_url = self.settings.get_database_url()
        self.engine: Engine = build_engine(self.settings)
        self.SessionLocal = sessionmaker(
            bind=self.engine,
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,
        )

    @contextmanager
    def session(self) -> Generator[Session, None, None]:
        db = self.SessionLocal()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def create_tables(self) -> None:
        if self.settings.app_env == "production":
            raise RuntimeError(
                "Automatic create_tables() is forbidden in production. Run Alembic migrations instead."
            )
        Base.metadata.create_all(bind=self.engine)
        logger.info("DB schema verified: %s", redact_url_credentials(self.database_url))

    def health(self) -> dict[str, Any]:
        try:
            with self.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            return {"ok": True, "dialect": self.engine.dialect.name}
        except Exception as exc:
            logger.error("Database health check failed: %s", type(exc).__name__)
            return {"ok": False, "dialect": self.engine.dialect.name}

    def dispose(self) -> None:
        if self.engine is not None:
            self.engine.dispose()


DATABASE_URL = get_settings().get_database_url()
engine: Engine = build_engine(get_settings())
SessionLocal = sessionmaker(
    bind=engine,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
)


def configure_database(settings: Optional[Settings] = None) -> Engine:
    """Reconfigure module engine and SessionLocal thread-safely (useful for tests/CLI)."""
    global DATABASE_URL, engine
    cfg = settings or get_settings()
    with _db_lock:
        if engine is not None:
            engine.dispose()
        DATABASE_URL = cfg.get_database_url()
        engine = build_engine(cfg)
        SessionLocal.configure(bind=engine)
        return engine


def dispose_database() -> None:
    """Dispose active connection pools cleanly on shutdown."""
    with _db_lock:
        if engine is not None:
            engine.dispose()


def create_tables() -> None:
    """
    Create schema tables directly via metadata ONLY in development/test.
    Production MUST manage schema changes exclusively via Alembic migrations.
    """
    cfg = get_settings()
    if cfg.app_env == "production":
        raise RuntimeError(
            "Automatic create_tables() is forbidden in production. Run Alembic migrations instead."
        )
    Base.metadata.create_all(bind=engine)
    logger.info("DB schema verified: %s", redact_url_credentials(DATABASE_URL))


def check_database_health() -> dict[str, Any]:
    """Verify database connectivity without exposing credentials."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return {"ok": True, "dialect": engine.dialect.name}
    except Exception as exc:
        logger.error("Database health check failed: %s", type(exc).__name__)
        return {"ok": False, "dialect": engine.dialect.name}


@contextmanager
def get_db() -> Generator[Session, None, None]:
    """Transactional session context manager."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def get_db_session(request: Request) -> Generator[Session, None, None]:
    """FastAPI request-scoped database session dependency (prefers app.state.db_manager)."""
    db_manager: Optional[DatabaseManager] = (
        getattr(request.app.state, "db_manager", None) if request is not None else None
    )
    factory = db_manager.SessionLocal if db_manager is not None else SessionLocal
    db = factory()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


__all__ = [
    "Base",
    "DATABASE_URL",
    "DatabaseManager",
    "PipelineLogModel",
    "PipelineModel",
    "PipelineRepository",
    "ResearchRepository",
    "ResearchSessionModel",
    "SessionLocal",
    "UserModel",
    "build_engine",
    "check_database_health",
    "configure_database",
    "create_tables",
    "dispose_database",
    "engine",
    "get_db",
    "get_db_session",
]

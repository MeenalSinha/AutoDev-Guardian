"""
Pytest session setup for isolated test runs.

Configures `APP_ENV=test` and initializes schema tables only; individual test
modules create their own isolated users via test fixtures rather than seeding
production users globally.
"""
import os

os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("DEMO_MODE", "true")
os.environ.setdefault("GITLAB_MOCK", "true")
os.environ.setdefault("ALLOWED_ORIGINS", "http://localhost:3000")
os.environ.setdefault("DATABASE_URL", "sqlite:///./test_autodev.db")
os.environ.setdefault("JWT_SECRET_KEY", "test-secret-key-32-chars-minimum!!")
os.environ.setdefault("JWT_EXPIRE_MINUTES", "60")
os.environ.setdefault("LOG_LEVEL", "ERROR")

from core.database import create_tables


def pytest_sessionstart(worker_id=None):
    """Ensure test database tables exist before tests collect/run."""
    create_tables()

"""
Secure administrative bootstrap service.

Creates the initial administrator account ONLY when explicitly invoked via CLI
(`backend/manage.py bootstrap-admin`) or explicit management call — never
silently during ordinary production application startup, and never with a
hardcoded default password or plaintext credential logging.
"""
from __future__ import annotations

import logging
import re
import threading

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.audit import AuditService
from core.auth import hash_password, validate_password_strength
from core.config import Settings, get_settings
from core.models import User
from core.repositories import UserRepository

logger = logging.getLogger(__name__)

_BOOTSTRAP_LOCK = threading.Lock()
_USERNAME_RE = re.compile(r"^[a-zA-Z0-9_]{3,32}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PG_BOOTSTRAP_ADVISORY_KEY = 742910421


class BootstrapError(RuntimeError):
    """Raised when administrative bootstrap preconditions fail."""


def bootstrap_admin_user(
    db: Session,
    *,
    username: str,
    email: str,
    password: str,
    settings: Settings | None = None,
) -> User:
    """
    Create the initial admin account concurrency-safely.

    Uses process-local and database-level locking (PostgreSQL transaction advisory
    lock when connected to PostgreSQL) so concurrent invocations cannot bypass the
    single-initial-admin check. Never logs plaintext passwords.
    """
    cfg = settings or get_settings()

    if not _USERNAME_RE.match(username):
        raise BootstrapError("Admin username must be 3-32 alphanumeric/underscore characters.")
    if not _EMAIL_RE.match(email) or len(email) < 5 or len(email) > 255:
        raise BootstrapError("Invalid admin email address.")

    validate_password_strength(password, min_length=cfg.password_min_length)

    with _BOOTSTRAP_LOCK:
        bind = db.get_bind()
        if bind is not None and bind.dialect.name == "postgresql":
            db.execute(
                text("SELECT pg_advisory_xact_lock(:key)"),
                {"key": _PG_BOOTSTRAP_ADVISORY_KEY},
            )

        if UserRepository.count_admins(db) > 0:
            AuditService.record(
                db,
                action="admin.bootstrap",
                resource_type="user",
                outcome="denied",
                details={"reason": "admin_already_exists", "username": username},
            )
            raise BootstrapError("An administrator account already exists.")

        if UserRepository.get_by_username(db, username) or UserRepository.get_by_email(db, email):
            raise BootstrapError("Username or email is already registered.")

        try:
            admin = UserRepository.create(
                db,
                username=username,
                email=email,
                hashed_password=hash_password(password),
                role="admin",
                is_active=True,
            )
        except IntegrityError as exc:
            db.rollback()
            raise BootstrapError("Administrator account already exists or conflicts.") from exc

        AuditService.record(
            db,
            actor_user_id=admin.id,
            action="admin.bootstrap",
            resource_type="user",
            resource_id=admin.id,
            outcome="success",
            details={"username": admin.username, "role": "admin"},
        )
        # Commit while holding _BOOTSTRAP_LOCK / advisory lock so concurrent
        # callers immediately see the committed admin before lock release.
        db.commit()
        logger.info("Administrator account bootstrapped (username=%s, id=%s).", admin.username, admin.id)
        return admin

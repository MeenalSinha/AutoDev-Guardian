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

from sqlalchemy.orm import Session

from core.audit import AuditService
from core.auth import hash_password, validate_password_strength
from core.config import Settings, get_settings
from core.models import User
from core.repositories import UserRepository

logger = logging.getLogger(__name__)

_USERNAME_RE = re.compile(r"^[a-zA-Z0-9_]{3,32}$")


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
    Create the initial admin account safely.

    Fails if an admin account already exists, if username/email collides,
    or if password fails policy validation. Never logs plaintext passwords.
    """
    cfg = settings or get_settings()

    if not _USERNAME_RE.match(username):
        raise BootstrapError("Admin username must be 3-32 alphanumeric/underscore characters.")
    if "@" not in email or len(email) < 5 or len(email) > 255:
        raise BootstrapError("Invalid admin email address.")

    validate_password_strength(password, min_length=cfg.password_min_length)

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

    admin = UserRepository.create(
        db,
        username=username,
        email=email,
        hashed_password=hash_password(password),
        role="admin",
        is_active=True,
    )
    AuditService.record(
        db,
        actor_user_id=admin.id,
        action="admin.bootstrap",
        resource_type="user",
        resource_id=admin.id,
        outcome="success",
        details={"username": admin.username, "role": "admin"},
    )
    logger.info("Administrator account bootstrapped (username=%s, id=%s).", admin.username, admin.id)
    return admin

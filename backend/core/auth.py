"""
JWT Authentication & Password Policy Layer.

- Argon2id password hashing via `argon2-cffi`.
- HS256 JWT signing via `python-jose`, driven strictly by centralized `Settings`.
- Validated RBAC roles (`admin`, `operator`, `viewer`).
- Never provides a hardcoded production secret or default admin password.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from pydantic import BaseModel
from sqlalchemy.orm import Session

from core.config import Settings, get_settings
from core.database import UserModel, get_db_session
from core.models import USER_ROLES

logger = logging.getLogger(__name__)

# Argon2id with OWASP-recommended parameters (time=2, memory=64MB, parallelism=1)
_ph = PasswordHasher(time_cost=2, memory_cost=65536, parallelism=1)

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/token", auto_error=False)


class PasswordPolicyError(ValueError):
    """Raised when a password violates configured complexity/length rules."""


def _jwt_config(settings: Optional[Settings] = None) -> tuple[str, str, int]:
    cfg = settings or get_settings()
    return (
        cfg.get_jwt_secret(),
        cfg.jwt_algorithm,
        cfg.jwt_expire_minutes,
    )


# ─── Pydantic schemas ─────────────────────────────────────────────────────────

class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class UserPublic(BaseModel):
    id: str
    username: str
    email: str
    role: str
    is_active: bool


# ─── Password helpers ─────────────────────────────────────────────────────────

def validate_password_strength(password: str, *, min_length: Optional[int] = None) -> None:
    """Validate password length and non-trivial content."""
    required_len = (
        min_length if min_length is not None else get_settings().password_min_length
    )
    if not isinstance(password, str) or len(password) < required_len:
        raise PasswordPolicyError(
            f"Password must be at least {required_len} characters long."
        )
    if len(password) > 128:
        raise PasswordPolicyError("Password must not exceed 128 characters.")
    if not password.strip() or len(set(password)) < 4:
        raise PasswordPolicyError("Password is too weak or repetitive.")


def hash_password(plain: str) -> str:
    """Hash password with Argon2id."""
    return _ph.hash(plain)


def verify_password(plain: str, hashed: str) -> bool:
    """Verify password against Argon2id hash. Returns False on any failure."""
    try:
        return _ph.verify(hashed, plain)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


# ─── Token helpers ────────────────────────────────────────────────────────────

def create_access_token(
    user_id: str,
    username: str,
    role: str = "viewer",
    *,
    settings: Optional[Settings] = None,
) -> str:
    secret_key, algorithm, expire_minutes = _jwt_config(settings)
    now = datetime.now(timezone.utc)
    expire = now + timedelta(minutes=expire_minutes)
    payload = {
        "sub": str(user_id),
        "username": username,
        "role": role,
        "type": "access",
        "jti": uuid.uuid4().hex,
        "exp": expire,
        "iat": now,
    }
    return jwt.encode(payload, secret_key, algorithm=algorithm)


def decode_token(
    token: str,
    *,
    settings: Optional[Settings] = None,
) -> Optional[dict]:
    if not token:
        return None
    secret_key, algorithm, _ = _jwt_config(settings)
    try:
        payload = jwt.decode(
            token,
            secret_key,
            algorithms=[algorithm],
            options={"require_exp": True},
        )
    except JWTError:
        return None
    if not payload.get("sub") or payload.get("type") != "access":
        return None
    return payload


# ─── User management ──────────────────────────────────────────────────────────

def get_user_by_username(db: Session, username: str) -> Optional[UserModel]:
    return (
        db.query(UserModel)
        .filter(UserModel.username == username)
        .first()
    )


def get_user_by_email(db: Session, email: str) -> Optional[UserModel]:
    return (
        db.query(UserModel)
        .filter(UserModel.email == email)
        .first()
    )


def create_user(
    db: Session,
    username: str,
    email: str,
    password: str,
    *,
    role: str = "viewer",
    is_active: bool = True,
    settings: Optional[Settings] = None,
) -> dict:
    """Create a user with validated role and Argon2id password hash."""
    if role not in USER_ROLES:
        raise ValueError(f"Invalid role '{role}'. Must be one of {USER_ROLES}.")
    min_len = settings.password_min_length if settings is not None else None
    validate_password_strength(password, min_length=min_len)
    now = datetime.now(timezone.utc)
    user = UserModel(
        id=str(uuid.uuid4()),
        username=username,
        email=email,
        hashed_password=hash_password(password),
        role=role,
        is_active=is_active,
        created_at=now,
        updated_at=now,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return {
        "id": str(user.id),
        "username": user.username,
        "email": user.email,
        "role": user.role,
        "is_active": user.is_active,
    }


def authenticate_user(
    db: Session, username: str, password: str
) -> Optional[dict]:
    """Authenticate an active user and update last_login without exposing ORM instance."""
    user = get_user_by_username(db, username)
    if not user or not user.is_active:
        return None
    if not verify_password(password, user.hashed_password):
        return None
    user.last_login = datetime.now(timezone.utc)
    result = {
        "id": str(user.id),
        "username": user.username,
        "email": user.email,
        "role": user.role,
        "is_active": user.is_active,
    }
    db.commit()
    return result


# ─── FastAPI base dependencies ────────────────────────────────────────────────

def get_current_user(
    request: Request,
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db_session),
) -> Optional[UserPublic]:
    """Return authenticated active user from live DB record or None."""
    if not token:
        return None
    cfg: Optional[Settings] = (
        getattr(request.app.state, "settings", None) if request is not None else None
    )
    payload = decode_token(token, settings=cfg)
    if not payload:
        return None
    user = db.get(UserModel, payload.get("sub"))
    if not user or not user.is_active:
        return None
    return UserPublic(
        id=str(user.id),
        username=user.username,
        email=user.email,
        role=user.role,
        is_active=user.is_active,
    )


def require_user(
    current_user: Optional[UserPublic] = Depends(get_current_user),
) -> UserPublic:
    """FastAPI dependency raising 401 if unauthenticated or inactive."""
    if not current_user or not current_user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return current_user

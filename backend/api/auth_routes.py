"""
Authentication endpoints.

POST /api/auth/token    — OAuth2 password login, returns Bearer JWT
POST /api/auth/register — policy-controlled user registration (never assigns admin)
GET  /api/auth/me       — current authenticated user profile
"""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from api.dependencies import require_active_user
from core.audit import AuditService
from core.auth import (
    PasswordPolicyError,
    TokenResponse,
    UserPublic,
    authenticate_user,
    create_access_token,
    create_user,
    get_current_user,
    get_user_by_email,
    get_user_by_username,
)
from core.config import Settings, get_settings
from core.database import get_db_session
from core.rate_limit import limiter

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])


def _req_settings(request: Request) -> Settings:
    return getattr(request.app.state, "settings", None) or get_settings()


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(..., min_length=3, max_length=32, pattern=r"^[a-zA-Z0-9_]+$")
    email: str = Field(..., min_length=5, max_length=255)
    password: str = Field(..., min_length=8, max_length=128)


@router.post("/token", response_model=TokenResponse)
@limiter.limit("10/minute")
def login(
    request: Request,
    form: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db_session),
):
    """Standard OAuth2 password flow. Returns a Bearer JWT."""
    user_dict = authenticate_user(db, form.username, form.password)
    if not user_dict:
        AuditService.record_isolated(
            action="auth.login.failed",
            resource_type="user",
            resource_id=form.username,
            outcome="failure",
            request=request,
            details={"username": form.username},
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    cfg = _req_settings(request)
    token = create_access_token(
        user_dict["id"], user_dict["username"], role=user_dict["role"], settings=cfg
    )
    AuditService.record(
        db,
        actor_user_id=user_dict["id"],
        action="auth.login.success",
        resource_type="user",
        resource_id=user_dict["id"],
        outcome="success",
        request=request,
        details={"username": user_dict["username"], "role": user_dict["role"]},
    )
    logger.info("User logged in: %s", user_dict["username"])
    return TokenResponse(
        access_token=token,
        expires_in=cfg.jwt_expire_minutes * 60,
    )


@router.post("/register", response_model=UserPublic, status_code=201)
@limiter.limit("5/minute")
def register(
    request: Request,
    req: RegisterRequest,
    db: Session = Depends(get_db_session),
    caller: Optional[UserPublic] = Depends(get_current_user),
):
    """Register a new non-privileged user account under configured policy."""
    cfg = _req_settings(request)
    if cfg.registration_policy == "disabled":
        AuditService.record_isolated(
            actor_user_id=caller.id if caller else None,
            action="auth.register.rejected",
            resource_type="user",
            outcome="denied",
            request=request,
            details={"reason": "registration_disabled", "username": req.username},
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Public registration is disabled",
        )
    if cfg.registration_policy == "admin_only" and (
        caller is None or caller.role != "admin"
    ):
        AuditService.record_isolated(
            actor_user_id=caller.id if caller else None,
            action="auth.register.rejected",
            resource_type="user",
            outcome="denied",
            request=request,
            details={"reason": "admin_only_policy", "username": req.username},
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Registration requires administrator privileges",
        )

    if get_user_by_username(db, req.username) or get_user_by_email(db, req.email):
        raise HTTPException(
            status_code=409, detail="Username or email already registered"
        )

    try:
        user_dict = create_user(
            db,
            req.username,
            req.email,
            req.password,
            role="viewer",
            is_active=True,
            settings=cfg,
        )
    except PasswordPolicyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="Username or email already registered"
        ) from exc

    AuditService.record(
        db,
        actor_user_id=user_dict["id"],
        action="auth.register.success",
        resource_type="user",
        resource_id=user_dict["id"],
        outcome="success",
        request=request,
        details={"username": user_dict["username"], "role": user_dict["role"]},
    )
    logger.info("New user registered: %s (role=%s)", req.username, user_dict["role"])
    return UserPublic(**user_dict)


@router.get("/me", response_model=UserPublic)
def me(current_user: UserPublic = Depends(require_active_user)):
    """Returns the currently authenticated user's profile."""
    return current_user

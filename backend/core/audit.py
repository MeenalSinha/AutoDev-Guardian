"""
Persistent security and administrative audit logging service.

All audit records are append-only in `audit_logs`, automatically scrubbed by
`core.redaction.redact_mapping`, and correlated with `request_id_var`.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import Request
from sqlalchemy.orm import Session

from core.database import get_db
from core.logging_config import request_id_var
from core.models import AuditLog
from core.redaction import redact_mapping
from core.repositories import AuditLogRepository

logger = logging.getLogger(__name__)


def _client_ip(request: Optional[Request]) -> Optional[str]:
    if request is None or request.client is None:
        return None
    return request.client.host


class AuditService:
    """Writes durable, secret-redacted AuditLog entries."""

    @staticmethod
    def record(
        db: Session,
        *,
        action: str,
        resource_type: str,
        resource_id: Optional[str] = None,
        actor_user_id: Optional[str] = None,
        outcome: str = "success",
        request: Optional[Request] = None,
        request_id: Optional[str] = None,
        ip_address: Optional[str] = None,
        details: Optional[dict[str, Any]] = None,
    ) -> AuditLog:
        rid = request_id or request_id_var.get("") or None
        ip = ip_address or _client_ip(request)
        safe_details = redact_mapping(details or {})
        return AuditLogRepository.append(
            db,
            actor_user_id=actor_user_id,
            action=action,
            resource_type=resource_type,
            resource_id=str(resource_id) if resource_id is not None else None,
            outcome=outcome,
            request_id=rid,
            ip_address=ip,
            details_json=safe_details,
        )

    @staticmethod
    def record_isolated(
        *,
        action: str,
        resource_type: str,
        resource_id: Optional[str] = None,
        actor_user_id: Optional[str] = None,
        outcome: str = "denied",
        request: Optional[Request] = None,
        request_id: Optional[str] = None,
        ip_address: Optional[str] = None,
        details: Optional[dict[str, Any]] = None,
    ) -> None:
        """
        Persist a security audit event in an independent transaction so an
        ensuing HTTPException(401/403/404) never rolls back the audit trail.
        """
        db_manager = (
            getattr(request.app.state, "db_manager", None)
            if request is not None and hasattr(request, "app")
            else None
        )
        ctx = db_manager.session() if db_manager is not None else get_db()
        try:
            with ctx as audit_db:
                AuditService.record(
                    audit_db,
                    action=action,
                    resource_type=resource_type,
                    resource_id=resource_id,
                    actor_user_id=actor_user_id,
                    outcome=outcome,
                    request=request,
                    request_id=request_id,
                    ip_address=ip_address,
                    details=details,
                )
        except Exception as exc:
            logger.error(
                "Failed to persist isolated audit record (action=%s, err=%s)",
                action,
                type(exc).__name__,
            )
            raise

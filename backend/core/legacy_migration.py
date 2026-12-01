"""
Safe legacy SQLite -> RepoTask Forge schema data migration utility.

Reads legacy AutoDev-Guardian SQLite tables (`users`, `pipelines`,
`pipeline_logs`, `research_sessions`) and copies records idempotently into
a migrated RepoTask Forge database (PostgreSQL or SQLite) without deleting
or overwriting existing data.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

from core.models import (
    USER_ROLES,
    PipelineLogModel,
    PipelineModel,
    ResearchSessionModel,
    User,
)


def _parse_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


def _normalize_uuid(raw_id: Any) -> str:
    text_id = str(raw_id or "").strip()
    try:
        return str(uuid.UUID(text_id))
    except ValueError:
        return str(uuid.uuid5(uuid.NAMESPACE_OID, text_id or "legacy-user"))


def migrate_legacy_sqlite_data(
    source_sqlite_url: str,
    target_session: Session,
    *,
    default_role: str = "viewer",
    role_overrides: Optional[dict[str, str]] = None,
) -> dict[str, int]:
    """
    Copy existing legacy records into `target_session` idempotently.

    Migrated legacy accounts receive least-privilege `default_role` (`viewer`)
    unless explicitly mapped in `role_overrides` — never elevates automatically
    based on username. Never deletes source data.
    """
    if default_role not in USER_ROLES:
        raise ValueError(f"Invalid default_role '{default_role}'.")
    overrides = role_overrides or {}
    for uname, mapped_role in overrides.items():
        if mapped_role not in USER_ROLES:
            raise ValueError(
                f"Invalid override role '{mapped_role}' for user '{uname}'."
            )

    src_engine = create_engine(source_sqlite_url)
    counts = {"users": 0, "pipelines": 0, "pipeline_logs": 0, "research_sessions": 0}
    user_id_map: dict[str, str] = {}

    try:
        insp = inspect(src_engine)
        tables = set(insp.get_table_names())
        with src_engine.connect() as conn:
            if "users" in tables:
                rows = conn.execute(
                    text(
                        "SELECT id, username, email, hashed_password, is_active, created_at, last_login FROM users"
                    )
                ).mappings()
                for r in rows:
                    new_uid = _normalize_uuid(r["id"])
                    user_id_map[str(r["id"])] = new_uid
                    existing = (
                        target_session.query(User)
                        .filter(
                            (User.id == new_uid)
                            | (User.username == r["username"])
                            | (User.email == r["email"])
                        )
                        .first()
                    )
                    if existing:
                        user_id_map[str(r["id"])] = str(existing.id)
                        continue
                    role = overrides.get(str(r["username"]), default_role)
                    target_session.add(
                        User(
                            id=new_uid,
                            username=r["username"],
                            email=r["email"],
                            hashed_password=r["hashed_password"],
                            role=role,
                            is_active=bool(r["is_active"]) if r["is_active"] is not None else True,
                            created_at=_parse_dt(r["created_at"]),
                            updated_at=datetime.now(timezone.utc),
                            last_login=_parse_dt(r["last_login"]) if r["last_login"] else None,
                        )
                    )
                    counts["users"] += 1
                target_session.flush()

            if "pipelines" in tables:
                rows = conn.execute(
                    text(
                        "SELECT id, feature_request, gitlab_issue_id, status, stages_json, "
                        "artifacts_json, owner_id, created_at, updated_at FROM pipelines"
                    )
                ).mappings()
                for r in rows:
                    if target_session.get(PipelineModel, str(r["id"])) is not None:
                        continue
                    mapped_owner = (
                        user_id_map.get(str(r["owner_id"]))
                        if r["owner_id"] is not None
                        else None
                    )
                    target_session.add(
                        PipelineModel(
                            id=str(r["id"]),
                            feature_request=r["feature_request"],
                            gitlab_issue_id=r["gitlab_issue_id"],
                            status=r["status"],
                            stages_json=r["stages_json"] or "{}",
                            artifacts_json=r["artifacts_json"] or "{}",
                            cancel_requested=(r["status"] == "cancelled"),
                            running_agent=None,
                            owner_id=mapped_owner,
                            created_at=_parse_dt(r["created_at"]),
                            updated_at=_parse_dt(r["updated_at"]),
                        )
                    )
                    counts["pipelines"] += 1
                target_session.flush()

            if "pipeline_logs" in tables:
                rows = conn.execute(
                    text(
                        "SELECT pipeline_id, timestamp, agent, message, level FROM pipeline_logs ORDER BY id ASC"
                    )
                ).mappings()
                existing_logs = {
                    (
                        str(row.pipeline_id),
                        row.timestamp.replace(tzinfo=timezone.utc) if row.timestamp.tzinfo is None else row.timestamp.astimezone(timezone.utc),
                        row.agent,
                        row.message,
                        row.level,
                    )
                    for row in target_session.query(PipelineLogModel).all()
                }
                for r in rows:
                    pid_str = str(r["pipeline_id"])
                    if target_session.get(PipelineModel, pid_str) is None:
                        continue
                    ts = _parse_dt(r["timestamp"]).astimezone(timezone.utc)
                    sig = (pid_str, ts, r["agent"], r["message"], r["level"])
                    if sig in existing_logs:
                        continue
                    target_session.add(
                        PipelineLogModel(
                            pipeline_id=pid_str,
                            timestamp=ts,
                            agent=r["agent"],
                            message=r["message"],
                            level=r["level"],
                        )
                    )
                    existing_logs.add(sig)
                    counts["pipeline_logs"] += 1
                target_session.flush()

            if "research_sessions" in tables:
                rows = conn.execute(
                    text(
                        "SELECT id, pipeline_id, status, baseline_ms, best_ms, best_iteration, "
                        "iterations_json, started_at, completed_at FROM research_sessions"
                    )
                ).mappings()
                for r in rows:
                    if target_session.get(ResearchSessionModel, str(r["id"])) is not None:
                        continue
                    if target_session.get(PipelineModel, str(r["pipeline_id"])) is None:
                        continue
                    target_session.add(
                        ResearchSessionModel(
                            id=str(r["id"]),
                            pipeline_id=str(r["pipeline_id"]),
                            status=r["status"],
                            baseline_ms=r["baseline_ms"],
                            best_ms=r["best_ms"],
                            best_iteration=int(r["best_iteration"] or 0),
                            iterations_json=r["iterations_json"] or "[]",
                            started_at=_parse_dt(r["started_at"]),
                            completed_at=_parse_dt(r["completed_at"]) if r["completed_at"] else None,
                        )
                    )
                    counts["research_sessions"] += 1
                target_session.flush()
    finally:
        src_engine.dispose()

    return counts

"""
Legacy pipeline & research repositories backed directly by SQLAlchemy 2.0
(no process-memory state cache).
"""
from __future__ import annotations

import json
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.models import PipelineLogModel, PipelineModel, ResearchSessionModel, utcnow
from core.repositories.core_repos import InvalidStateTransitionError

_LEGACY_PIPELINE_TRANSITIONS: dict[str, frozenset[str]] = {
    "initializing": frozenset({"running", "in_progress", "completed", "failed", "cancelled"}),
    "in_progress": frozenset({"running", "in_progress", "completed", "failed", "cancelled"}),
    "running": frozenset({"running", "in_progress", "completed", "failed", "cancelled"}),
    "completed": frozenset({"completed"}),
    "failed": frozenset({"failed"}),
    "cancelled": frozenset({"cancelled"}),
}


class PipelineRepository:
    @staticmethod
    def create(db: Session, pipeline_dict: dict[str, Any]) -> PipelineModel:
        now = utcnow()
        row = PipelineModel(
            id=pipeline_dict["id"],
            feature_request=pipeline_dict["feature_request"],
            gitlab_issue_id=pipeline_dict.get("gitlab_issue_id"),
            status=pipeline_dict.get("status", "initializing"),
            stages_json=json.dumps(pipeline_dict.get("stages", {})),
            artifacts_json=json.dumps(pipeline_dict.get("artifacts", {})),
            cancel_requested=bool(pipeline_dict.get("cancel_requested", False)),
            running_agent=pipeline_dict.get("running_agent"),
            owner_id=pipeline_dict.get("owner_id"),
            created_at=now,
            updated_at=now,
        )
        db.add(row)
        db.flush()
        return row

    @staticmethod
    def update_stage(
        db: Session,
        pid: str,
        stage: str,
        status: str,
        artifact: Any = None,
    ) -> Optional[PipelineModel]:
        row = db.scalar(
            select(PipelineModel).where(PipelineModel.id == pid).with_for_update()
        )
        if not row:
            return None
        stages = json.loads(row.stages_json or "{}")
        stages[stage] = status
        row.stages_json = json.dumps(stages)
        if artifact is not None:
            arts = json.loads(row.artifacts_json or "{}")
            arts[stage] = artifact
            row.artifacts_json = json.dumps(arts)
        row.updated_at = utcnow()
        vals = list(stages.values())
        if row.cancel_requested:
            row.status = "cancelled"
        elif any(v == "failed" for v in vals):
            row.status = "failed"
        elif vals and all(v == "completed" for v in vals):
            row.status = "completed"
        elif any(v == "running" for v in vals):
            row.status = "running"
        else:
            row.status = "in_progress"
        db.flush()
        return row

    @staticmethod
    def set_status(db: Session, pid: str, status: str) -> None:
        row = db.scalar(
            select(PipelineModel).where(PipelineModel.id == pid).with_for_update()
        )
        if not row:
            return
        if row.status != status and status not in _LEGACY_PIPELINE_TRANSITIONS.get(
            row.status, frozenset()
        ):
            raise InvalidStateTransitionError(
                f"Cannot transition Pipeline '{pid}' from '{row.status}' to '{status}'."
            )
        row.status = status
        row.updated_at = utcnow()
        db.flush()

    @staticmethod
    def request_cancel(db: Session, pid: str) -> bool:
        row = db.scalar(
            select(PipelineModel).where(PipelineModel.id == pid).with_for_update()
        )
        if not row:
            return False
        row.cancel_requested = True
        row.updated_at = utcnow()
        db.flush()
        return True

    @staticmethod
    def is_cancelled(db: Session, pid: str) -> bool:
        row = db.get(PipelineModel, pid)
        return bool(row and row.cancel_requested)

    @staticmethod
    def set_running_agent(
        db: Session, pid: str, agent_name: Optional[str]
    ) -> None:
        row = db.scalar(
            select(PipelineModel).where(PipelineModel.id == pid).with_for_update()
        )
        if row:
            row.running_agent = agent_name
            row.updated_at = utcnow()
            db.flush()

    @staticmethod
    def get_running_agents(
        db: Session, *, owner_id: Optional[str] = None
    ) -> dict[str, str]:
        stmt = select(PipelineModel.id, PipelineModel.running_agent).where(
            PipelineModel.running_agent.is_not(None)
        )
        if owner_id is not None:
            stmt = stmt.where(PipelineModel.owner_id == owner_id)
        rows = db.execute(stmt).all()
        return {pid: agent for pid, agent in rows if agent}

    @staticmethod
    def get(
        db: Session, pid: str, *, owner_id: Optional[str] = None
    ) -> Optional[dict[str, Any]]:
        stmt = select(PipelineModel).where(PipelineModel.id == pid)
        if owner_id is not None:
            stmt = stmt.where(PipelineModel.owner_id == owner_id)
        row = db.scalar(stmt)
        return row.to_dict() if row else None

    @staticmethod
    def list_all(
        db: Session, *, owner_id: Optional[str] = None
    ) -> list[dict[str, Any]]:
        stmt = select(PipelineModel).order_by(PipelineModel.created_at.desc())
        if owner_id is not None:
            stmt = stmt.where(PipelineModel.owner_id == owner_id)
        rows = db.scalars(stmt).all()
        return [r.to_dict() for r in rows]

    @staticmethod
    def add_log(
        db: Session, pid: str, agent: str, message: str, level: str = "info"
    ) -> None:
        db.add(
            PipelineLogModel(
                pipeline_id=pid,
                timestamp=utcnow(),
                agent=agent,
                message=message,
                level=level,
            )
        )
        db.flush()

    @staticmethod
    def get_logs(
        db: Session, pid: str, since: int = 0
    ) -> list[dict[str, Any]]:
        stmt = (
            select(PipelineLogModel)
            .where(PipelineLogModel.pipeline_id == pid)
            .order_by(PipelineLogModel.id.asc())
        )
        if since > 0:
            stmt = stmt.offset(since)
        rows = db.scalars(stmt).all()
        return [r.to_dict() for r in rows]

    @staticmethod
    def get_log_count(db: Session, pid: str) -> int:
        count = db.scalar(
            select(func.count(PipelineLogModel.id)).where(
                PipelineLogModel.pipeline_id == pid
            )
        )
        return int(count or 0)


class ResearchRepository:
    @staticmethod
    def create(
        db: Session, sid: str, pid: str, baseline_ms: float
    ) -> ResearchSessionModel:
        existing = db.scalar(
            select(ResearchSessionModel)
            .where(ResearchSessionModel.id == sid)
            .with_for_update()
        )
        if existing:
            existing.baseline_ms = round(baseline_ms, 2)
            existing.status = "running"
            existing.best_ms = None
            existing.best_iteration = 0
            existing.iterations_json = "[]"
            existing.started_at = utcnow()
            existing.completed_at = None
            db.flush()
            return existing
        row = ResearchSessionModel(
            id=sid,
            pipeline_id=pid,
            baseline_ms=round(baseline_ms, 2),
            status="running",
            started_at=utcnow(),
        )
        db.add(row)
        db.flush()
        return row

    @staticmethod
    def add_iteration(
        db: Session, sid: str, iteration: dict[str, Any]
    ) -> None:
        row = db.scalar(
            select(ResearchSessionModel)
            .where(ResearchSessionModel.id == sid)
            .with_for_update()
        )
        if not row:
            return
        iters = json.loads(row.iterations_json or "[]")
        iters.append(iteration)
        row.iterations_json = json.dumps(iters)
        times = [i["execution_time_ms"] for i in iters]
        row.best_ms = min(times)
        row.best_iteration = times.index(min(times)) + 1
        db.flush()

    @staticmethod
    def complete(db: Session, sid: str) -> None:
        row = db.scalar(
            select(ResearchSessionModel)
            .where(ResearchSessionModel.id == sid)
            .with_for_update()
        )
        if row:
            row.status = "completed"
            row.completed_at = utcnow()
            db.flush()

    @staticmethod
    def get(
        db: Session, sid: str, *, owner_id: Optional[str] = None
    ) -> Optional[dict[str, Any]]:
        stmt = select(ResearchSessionModel).where(ResearchSessionModel.id == sid)
        if owner_id is not None:
            stmt = stmt.join(
                PipelineModel, ResearchSessionModel.pipeline_id == PipelineModel.id
            ).where(PipelineModel.owner_id == owner_id)
        row = db.scalar(stmt)
        return row.to_dict() if row else None

    @staticmethod
    def list_all(
        db: Session, *, owner_id: Optional[str] = None
    ) -> list[dict[str, Any]]:
        stmt = select(ResearchSessionModel).order_by(
            ResearchSessionModel.started_at.desc()
        )
        if owner_id is not None:
            stmt = stmt.join(
                PipelineModel, ResearchSessionModel.pipeline_id == PipelineModel.id
            ).where(PipelineModel.owner_id == owner_id)
        rows = db.scalars(stmt).all()
        return [r.to_dict() for r in rows]

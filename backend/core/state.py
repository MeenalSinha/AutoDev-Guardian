"""
Database-backed pipeline state store (replaces legacy in-memory dict cache).

All state transitions, cancellation flags, running-agent tracking, logs,
and research sessions are persisted directly in SQLAlchemy/PostgreSQL so
state survives restarts and scales across processes.
"""
from __future__ import annotations

import logging
import uuid
from typing import Any, Optional

from core.database import (
    PipelineRepository,
    ResearchRepository,
    check_database_health,
    get_db,
)

logger = logging.getLogger(__name__)


class PipelineState:
    """Stateless façade delegating all pipeline/research operations to the DB."""

    def init_db(self) -> bool:
        """Verify database readiness (no in-memory cache warming)."""
        health = check_database_health()
        if not health["ok"]:
            logger.warning("Database health check failed during state init.")
        return bool(health["ok"])

    # ─── Cancellation ────────────────────────────────────────────────────────

    def request_cancel(self, pid: str) -> bool:
        with get_db() as db:
            return PipelineRepository.request_cancel(db, pid)

    def is_cancelled(self, pid: str) -> bool:
        with get_db() as db:
            return PipelineRepository.is_cancelled(db, pid)

    # ─── Agent tracking ──────────────────────────────────────────────────────

    def set_running_agent(self, pid: str, agent_name: str) -> None:
        with get_db() as db:
            PipelineRepository.set_running_agent(db, pid, agent_name)

    def clear_running_agent(self, pid: str) -> None:
        with get_db() as db:
            PipelineRepository.set_running_agent(db, pid, None)

    def get_running_agents(self, owner_id: Optional[str] = None) -> dict[str, str]:
        with get_db() as db:
            return PipelineRepository.get_running_agents(db, owner_id=owner_id)

    # ─── Pipeline CRUD ────────────────────────────────────────────────────────

    def create_pipeline(
        self,
        feature_request: str,
        gitlab_issue_id: Optional[str] = None,
        owner_id: Optional[str] = None,
    ) -> str:
        pid = str(uuid.uuid4())
        stages = {
            "feature_agent": "pending",
            "dependency_agent": "pending",
            "security_agent": "pending",
            "test_runner": "pending",
            "gitlab_mr": "pending",
            "deployment_agent": "pending",
            "research_agent": "pending",
        }
        record = {
            "id": pid,
            "feature_request": feature_request,
            "gitlab_issue_id": gitlab_issue_id,
            "status": "initializing",
            "stages": stages,
            "artifacts": {},
            "cancel_requested": False,
            "running_agent": None,
            "owner_id": owner_id,
        }
        with get_db() as db:
            PipelineRepository.create(db, record)
        return pid

    def get_pipeline(
        self, pid: str, owner_id: Optional[str] = None
    ) -> Optional[dict[str, Any]]:
        with get_db() as db:
            return PipelineRepository.get(db, pid, owner_id=owner_id)

    def list_pipelines(self, owner_id: Optional[str] = None) -> list[dict[str, Any]]:
        with get_db() as db:
            return PipelineRepository.list_all(db, owner_id=owner_id)

    def update_stage(
        self,
        pid: str,
        stage: str,
        status: str,
        artifact: Any = None,
    ) -> None:
        with get_db() as db:
            PipelineRepository.update_stage(db, pid, stage, status, artifact)

    def set_pipeline_status(self, pid: str, status: str) -> None:
        with get_db() as db:
            PipelineRepository.set_status(db, pid, status)

    # ─── Logs ────────────────────────────────────────────────────────────────

    def add_log(
        self,
        pid: str,
        agent: str,
        message: str,
        level: str = "info",
    ) -> None:
        with get_db() as db:
            if PipelineRepository.get(db, pid) is None:
                return
            PipelineRepository.add_log(db, pid, agent, message, level)

    def get_logs(self, pid: str, since: int = 0) -> list[dict[str, Any]]:
        with get_db() as db:
            return PipelineRepository.get_logs(db, pid, since=since)

    def get_log_count(self, pid: str) -> int:
        with get_db() as db:
            return PipelineRepository.get_log_count(db, pid)

    # ─── Research sessions ───────────────────────────────────────────────────

    def create_research_session(self, pid: str, baseline_ms: float) -> str:
        sid = f"research-{pid}"
        with get_db() as db:
            ResearchRepository.create(db, sid, pid, baseline_ms)
        return sid

    def add_research_iteration(self, sid: str, iteration: dict[str, Any]) -> None:
        with get_db() as db:
            ResearchRepository.add_iteration(db, sid, iteration)

    def complete_research_session(self, sid: str) -> None:
        with get_db() as db:
            ResearchRepository.complete(db, sid)

    def get_research_session(
        self, sid: str, owner_id: Optional[str] = None
    ) -> Optional[dict[str, Any]]:
        with get_db() as db:
            return ResearchRepository.get(db, sid, owner_id=owner_id)

    def get_all_research_sessions(
        self, owner_id: Optional[str] = None
    ) -> list[dict[str, Any]]:
        with get_db() as db:
            return ResearchRepository.list_all(db, owner_id=owner_id)


state = PipelineState()

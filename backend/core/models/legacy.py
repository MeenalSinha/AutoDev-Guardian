"""
Legacy AutoDev-Guardian pipeline/research ORM models preserved on SQLAlchemy 2.0
for backward compatibility with existing pipeline routes, orchestrator, and tests.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from core.models.base import Base, UUIDStrType, new_uuid, utcnow


class PipelineModel(Base):
    __tablename__ = "pipelines"
    __table_args__ = (
        Index("ix_pipelines_status", "status"),
        Index("ix_pipelines_created_at", "created_at"),
        Index("ix_pipelines_owner_id", "owner_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    feature_request: Mapped[str] = mapped_column(Text, nullable=False)
    gitlab_issue_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="initializing")
    stages_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    artifacts_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    running_agent: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    owner_id: Mapped[Optional[str]] = mapped_column(
        UUIDStrType, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    owner = relationship("User", back_populates="pipelines")
    logs: Mapped[list["PipelineLogModel"]] = relationship(
        back_populates="pipeline", lazy="select", cascade="all, delete-orphan"
    )
    research_sessions: Mapped[list["ResearchSessionModel"]] = relationship(
        back_populates="pipeline", lazy="select", cascade="all, delete-orphan"
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "feature_request": self.feature_request,
            "gitlab_issue_id": self.gitlab_issue_id,
            "status": self.status,
            "stages": json.loads(self.stages_json or "{}"),
            "artifacts": json.loads(self.artifacts_json or "{}"),
            "cancel_requested": self.cancel_requested,
            "running_agent": self.running_agent,
            "owner_id": self.owner_id,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class PipelineLogModel(Base):
    __tablename__ = "pipeline_logs"
    __table_args__ = (Index("ix_pipeline_logs_pipeline_id", "pipeline_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pipeline_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("pipelines.id", ondelete="CASCADE"), nullable=False
    )
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    agent: Mapped[str] = mapped_column(String(64), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    level: Mapped[str] = mapped_column(String(16), nullable=False, default="info")

    pipeline: Mapped["PipelineModel"] = relationship(back_populates="logs")

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
            "agent": self.agent,
            "message": self.message,
            "level": self.level,
        }


class ResearchSessionModel(Base):
    __tablename__ = "research_sessions"
    __table_args__ = (Index("ix_research_sessions_pipeline_id", "pipeline_id"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    pipeline_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("pipelines.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="running")
    baseline_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    best_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    best_iteration: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    iterations_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    pipeline: Mapped["PipelineModel"] = relationship(back_populates="research_sessions")

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "pipeline_id": self.pipeline_id,
            "status": self.status,
            "baseline_ms": self.baseline_ms,
            "best_ms": self.best_ms,
            "best_iteration": self.best_iteration,
            "iterations": json.loads(self.iterations_json or "[]"),
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
        }

"""
FastAPI Routes — Authenticated, RBAC-protected, Ownership-Enforced Operational API.

Every operational endpoint requires authentication (`require_active_user` or role
guards via `require_operator`/`require_admin`) and enforces resource ownership.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import threading
import time
import zipfile
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from slowapi import Limiter
from slowapi.util import get_remote_address
from sqlalchemy.orm import Session

import agents.research_agent as research_agent
from api.dependencies import (
    authorize_pipeline,
    authorize_research_session,
    require_active_user,
    require_operator,
)
from core.audit import AuditService
from core.auth import UserPublic
from core.database import get_db_session
from core.orchestrator import start_pipeline_async
from core.state import state
from core.vector_db import vector_db
from gitlab.client import gitlab_client

logger = logging.getLogger(__name__)
router = APIRouter()
limiter = Limiter(key_func=get_remote_address)

_MAX_SSE_DURATION_SEC = 300.0


# ─── Models ──────────────────────────────────────────────────────────────────

class PipelineCreateRequest(BaseModel):
    feature_request: str = Field(..., min_length=10, max_length=2000)
    requirements_txt: Optional[str] = Field(None, max_length=50_000)
    gitlab_issue_id: Optional[str] = Field(None, max_length=64)


class ResearchTriggerRequest(BaseModel):
    pipeline_id: str = Field(..., min_length=1, max_length=64)
    num_iterations: int = Field(4, ge=1, le=10)


class IssueCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=255)
    description: str = Field("", max_length=10_000)
    labels: Optional[List[str]] = Field(None, max_length=20)


# ─── Pipeline ────────────────────────────────────────────────────────────────

@router.post("/pipeline/start")
@limiter.limit("10/minute")
def start_pipeline(
    request: Request,
    req: PipelineCreateRequest,
    current_user: UserPublic = Depends(require_operator),
    db: Session = Depends(get_db_session),
):
    """Start a full 7-stage autonomous SDLC pipeline owned by the caller."""
    pipeline_id = state.create_pipeline(
        req.feature_request, req.gitlab_issue_id, owner_id=current_user.id
    )
    start_pipeline_async(pipeline_id, req.feature_request, req.requirements_txt)
    AuditService.record(
        db,
        actor_user_id=current_user.id,
        action="pipeline.started",
        resource_type="pipeline",
        resource_id=pipeline_id,
        outcome="success",
        request=request,
    )
    logger.info("Pipeline %s started by user %s", pipeline_id, current_user.username)
    return {
        "pipeline_id": pipeline_id,
        "status": "started",
        "stages": 7,
        "message": "7-stage autonomous pipeline initiated.",
    }


@router.get("/pipeline/{pipeline_id}")
def get_pipeline(
    pipeline_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    return authorize_pipeline(
        db, pipeline_id=pipeline_id, actor=current_user, request=request
    )


@router.get("/pipeline/{pipeline_id}/logs")
def get_pipeline_logs(
    pipeline_id: str,
    request: Request,
    since: int = 0,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    authorize_pipeline(db, pipeline_id=pipeline_id, actor=current_user, request=request)
    logs = state.get_logs(pipeline_id, since=since)
    return {"logs": logs, "total": state.get_log_count(pipeline_id)}


@router.get("/pipeline/{pipeline_id}/stream")
async def stream_pipeline_logs(
    pipeline_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    """Server-Sent Events endpoint for real-time log streaming (bounded duration)."""
    authorize_pipeline(db, pipeline_id=pipeline_id, actor=current_user, request=request)

    async def event_generator():
        sent = 0
        started = time.monotonic()
        try:
            while True:
                if await request.is_disconnected():
                    break
                if time.monotonic() - started > _MAX_SSE_DURATION_SEC:
                    yield f"data: {json.dumps({'event': 'timeout'})}\n\n"
                    break
                logs = state.get_logs(pipeline_id, since=sent)
                for log in logs:
                    yield f"data: {json.dumps(log)}\n\n"
                    sent += 1
                p = state.get_pipeline(pipeline_id)
                if p and p["status"] in ("completed", "failed", "cancelled"):
                    yield f"data: {json.dumps({'event': 'done', 'status': p['status']})}\n\n"
                    break
                await asyncio.sleep(0.5)
        except asyncio.CancelledError:
            pass

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.post("/pipeline/{pipeline_id}/cancel")
def cancel_pipeline(
    pipeline_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_operator),
    db: Session = Depends(get_db_session),
):
    authorize_pipeline(db, pipeline_id=pipeline_id, actor=current_user, request=request)
    state.request_cancel(pipeline_id)
    state.add_log(
        pipeline_id, "Orchestrator", "Cancellation requested by user", "warning"
    )
    AuditService.record(
        db,
        actor_user_id=current_user.id,
        action="pipeline.cancelled",
        resource_type="pipeline",
        resource_id=pipeline_id,
        outcome="success",
        request=request,
    )
    return {"pipeline_id": pipeline_id, "status": "cancellation_requested"}


@router.get("/pipeline/{pipeline_id}/export")
def export_pipeline_code(
    pipeline_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    p = authorize_pipeline(
        db, pipeline_id=pipeline_id, actor=current_user, request=request
    )
    AuditService.record(
        db,
        actor_user_id=current_user.id,
        action="pipeline.exported",
        resource_type="pipeline",
        resource_id=pipeline_id,
        outcome="success",
        request=request,
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        artifacts = p.get("artifacts", {})

        code = (artifacts.get("feature_agent") or {}).get("generated_code", "")
        if code:
            zf.writestr("solution.py", code)

        dockerfile = (artifacts.get("deployment_agent") or {}).get("dockerfile", "")
        if dockerfile:
            zf.writestr("Dockerfile", dockerfile)

        sec = artifacts.get("security_agent") or {}
        if sec:
            zf.writestr("SECURITY_REPORT.md", sec.get("analysis", ""))

        dep = artifacts.get("dependency_agent") or {}
        if dep:
            zf.writestr("DEPENDENCY_REPORT.md", dep.get("analysis", ""))

        res = artifacts.get("research_agent") or {}
        if res:
            zf.writestr("RESEARCH_SUMMARY.json", json.dumps(res, indent=2, default=str))

        manifest = {
            "pipeline_id": pipeline_id,
            "feature_request": p["feature_request"],
            "status": p["status"],
            "created_at": p["created_at"],
            "stages": p["stages"],
        }
        zf.writestr("PIPELINE_MANIFEST.json", json.dumps(manifest, indent=2))

    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename=autodev-{pipeline_id}.zip"},
    )


@router.get("/pipelines")
def list_pipelines(current_user: UserPublic = Depends(require_active_user)):
    owner_scope = None if current_user.role == "admin" else current_user.id
    return {"pipelines": state.list_pipelines(owner_id=owner_scope)}


# ─── Research ────────────────────────────────────────────────────────────────

@router.post("/research/trigger")
@limiter.limit("5/minute")
def trigger_research(
    request: Request,
    req: ResearchTriggerRequest,
    current_user: UserPublic = Depends(require_operator),
    db: Session = Depends(get_db_session),
):
    p = authorize_pipeline(
        db, pipeline_id=req.pipeline_id, actor=current_user, request=request
    )
    code = (p.get("artifacts", {}).get("feature_agent") or {}).get(
        "generated_code", "# no code"
    )

    def run_research():
        try:
            research_agent.run(req.pipeline_id, code, req.num_iterations)
        except Exception as exc:
            logger.error("Research trigger failed %s: %s", req.pipeline_id, exc)

    threading.Thread(target=run_research, daemon=True).start()
    AuditService.record(
        db,
        actor_user_id=current_user.id,
        action="research.triggered",
        resource_type="pipeline",
        resource_id=req.pipeline_id,
        outcome="success",
        request=request,
    )
    return {
        "message": "Research loop triggered",
        "pipeline_id": req.pipeline_id,
        "num_iterations": req.num_iterations,
    }


@router.get("/research/sessions")
def get_research_sessions(current_user: UserPublic = Depends(require_active_user)):
    owner_scope = None if current_user.role == "admin" else current_user.id
    return {"sessions": state.get_all_research_sessions(owner_id=owner_scope)}


@router.get("/research/session/{session_id}")
def get_research_session(
    session_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    return authorize_research_session(
        db, session_id=session_id, actor=current_user, request=request
    )


# ─── GitLab ──────────────────────────────────────────────────────────────────

@router.post("/gitlab/issue")
@limiter.limit("20/minute")
def create_issue(
    request: Request,
    req: IssueCreateRequest,
    _current_user: UserPublic = Depends(require_operator),
):
    issue = gitlab_client.create_issue(req.title, req.description, req.labels)
    return {"issue": issue}


@router.get("/gitlab/mrs")
def list_mrs(_current_user: UserPublic = Depends(require_active_user)):
    return {"merge_requests": list(gitlab_client._mrs.values())}


@router.get("/gitlab/pipelines")
def list_gitlab_pipelines(_current_user: UserPublic = Depends(require_active_user)):
    return {"pipelines": list(gitlab_client._pipelines.values())}


# ─── Deployment ──────────────────────────────────────────────────────────────

@router.get("/deploy/{pipeline_id}")
def get_deployment_status(
    pipeline_id: str,
    request: Request,
    current_user: UserPublic = Depends(require_active_user),
    db: Session = Depends(get_db_session),
):
    p = authorize_pipeline(
        db, pipeline_id=pipeline_id, actor=current_user, request=request
    )
    deploy_artifact = p.get("artifacts", {}).get("deployment_agent") or {}
    return {
        "pipeline_id": pipeline_id,
        "deployment_status": deploy_artifact.get("status", "not_deployed"),
        "deployment_url": deploy_artifact.get("deployment_url"),
        "image_tag": deploy_artifact.get("image_tag"),
        "deployed_at": deploy_artifact.get("deployed_at"),
        "health_checks": deploy_artifact.get("health_checks", []),
        "rollback_available": deploy_artifact.get("rollback_available", False),
    }


# ─── Agents live status ──────────────────────────────────────────────────────

@router.get("/agents/status")
def get_agent_status(current_user: UserPublic = Depends(require_active_user)):
    owner_scope = None if current_user.role == "admin" else current_user.id
    running = state.get_running_agents(owner_id=owner_scope)
    return {
        "running_count": len(running),
        "agents": [
            {"pipeline_id": pid, "agent": agent} for pid, agent in running.items()
        ],
    }


# ─── RAG ─────────────────────────────────────────────────────────────────────

@router.get("/rag/stats")
def rag_stats(_current_user: UserPublic = Depends(require_active_user)):
    return vector_db.stats()


@router.get("/rag/search")
def rag_search(
    query: str = "",
    top_k: int = 5,
    _current_user: UserPublic = Depends(require_active_user),
):
    if not query.strip():
        raise HTTPException(400, "query cannot be empty")
    if top_k < 1 or top_k > 20:
        raise HTTPException(400, "top_k must be 1-20")
    return {"query": query, "results": vector_db.search(query, top_k=top_k)}


# ─── Metrics ─────────────────────────────────────────────────────────────────

@router.get("/metrics")
def get_metrics(current_user: UserPublic = Depends(require_active_user)):
    try:
        import psutil

        cpu_pct = psutil.cpu_percent(interval=0.1)
        mem = psutil.virtual_memory()
        memory_pct = mem.percent
        memory_used_mb = round(mem.used / 1024 / 1024, 1)
    except ImportError:
        cpu_pct = 0.0
        memory_pct = 0.0
        memory_used_mb = 0.0

    owner_scope = None if current_user.role == "admin" else current_user.id
    pipelines = state.list_pipelines(owner_id=owner_scope)
    sessions = state.get_all_research_sessions(owner_id=owner_scope)

    completed = [p for p in pipelines if p["status"] == "completed"]
    failed = [p for p in pipelines if p["status"] == "failed"]

    improvements = []
    for s in sessions:
        if s.get("baseline_ms") and s.get("best_ms"):
            pct = (s["baseline_ms"] - s["best_ms"]) / s["baseline_ms"] * 100
            improvements.append(pct)

    return {
        "system": {
            "cpu_pct": cpu_pct,
            "memory_pct": memory_pct,
            "memory_used_mb": memory_used_mb,
        },
        "pipelines": {
            "total": len(pipelines),
            "completed": len(completed),
            "failed": len(failed),
            "running": len(state.get_running_agents(owner_id=owner_scope)),
            "success_rate_pct": round(len(completed) / max(len(pipelines), 1) * 100, 1),
        },
        "research": {
            "sessions": len(sessions),
            "avg_improvement_pct": round(
                sum(improvements) / max(len(improvements), 1), 1
            ),
            "best_improvement_pct": round(max(improvements, default=0), 1),
        },
        "rag": vector_db.stats(),
    }


# ─── Dashboard stats ─────────────────────────────────────────────────────────

@router.get("/stats")
def get_stats(current_user: UserPublic = Depends(require_active_user)):
    owner_scope = None if current_user.role == "admin" else current_user.id
    pipelines = state.list_pipelines(owner_id=owner_scope)
    sessions = state.get_all_research_sessions(owner_id=owner_scope)
    total = len(pipelines)
    completed = sum(1 for p in pipelines if p["status"] == "completed")
    running = sum(1 for p in pipelines if p["status"] == "running")
    failed = sum(1 for p in pipelines if p["status"] == "failed")

    best_imp = 0.0
    for s in sessions:
        if s.get("baseline_ms") and s.get("best_ms"):
            pct = (s["baseline_ms"] - s["best_ms"]) / s["baseline_ms"] * 100
            best_imp = max(best_imp, pct)

    total_vulns = sum(
        p.get("artifacts", {}).get("security_agent", {}).get("vulnerabilities_found", 0)
        for p in pipelines
    )
    deployed = sum(
        1
        for p in pipelines
        if p.get("artifacts", {}).get("deployment_agent", {}).get("status") == "deployed"
    )

    return {
        "pipelines": {
            "total": total,
            "completed": completed,
            "running": running,
            "failed": failed,
        },
        "research_sessions": len(sessions),
        "best_improvement_pct": round(best_imp, 1),
        "total_vulnerabilities_fixed": total_vulns,
        "total_deployed": deployed,
        "rag_documents": vector_db.stats()["total_documents"],
        "mrs_created": len(gitlab_client._mrs),
        "active_agents": len(state.get_running_agents(owner_id=owner_scope)),
    }

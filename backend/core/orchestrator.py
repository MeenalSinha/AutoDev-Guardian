"""
DEPRECATED Legacy AutoDev-Guardian 7-Stage Pipeline Orchestrator.

Preserved ONLY for backward-compatible AutoDev-Guardian legacy snippet routes
(`/api/pipeline/start`) in non-production environments. RepoTask Forge's
18-stage benchmark generation pipeline lives strictly in `worker/coordinator.py`
and MUST NEVER delegate to this legacy snippet orchestrator.
"""
from __future__ import annotations

import logging
import threading
import warnings
from typing import Optional

import agents.dependency_agent as dependency_agent
import agents.deployment_agent as deployment_agent
import agents.feature_agent as feature_agent
import agents.research_agent as research_agent
import agents.security_agent as security_agent
import agents.test_runner as test_runner
from core.config import get_settings
from core.state import state
from gitlab.client import gitlab_client

logger = logging.getLogger(__name__)


def _check_cancel(pipeline_id: str, stage_name: str) -> bool:
    """Returns True and marks stage if legacy pipeline was cancelled."""
    if state.is_cancelled(pipeline_id):
        state.update_stage(pipeline_id, stage_name, "cancelled")
        state.add_log(
            pipeline_id,
            "Orchestrator",
            f"Stage {stage_name} cancelled by user request",
            "warning",
        )
        return True
    return False


def execute_legacy_pipeline_sync(
    pipeline_id: str,
    feature_request: str,
    requirements_txt: Optional[str] = None,
) -> None:
    """Run legacy 7-stage snippet workflow cleanly inside worker/legacy boundary."""
    state.set_pipeline_status(pipeline_id, "running")
    state.add_log(
        pipeline_id,
        "Orchestrator",
        f"Legacy pipeline started. Feature: {feature_request[:80]}...",
    )

    generated_code = "# Feature code could not be generated"
    test_result = {}

    if _check_cancel(pipeline_id, "feature_agent"):
        return
    try:
        state.add_log(pipeline_id, "Orchestrator", "Stage 1/7: Feature Builder Agent")
        state.set_running_agent(pipeline_id, "Feature Builder")
        result = feature_agent.run(pipeline_id, feature_request)
        generated_code = result.get("generated_code", generated_code)
    except Exception as exc:
        logger.exception("Feature agent failed: %s", exc)
        state.update_stage(pipeline_id, "feature_agent", "failed")
        state.add_log(pipeline_id, "FeatureAgent", f"Failed: {exc}", "error")
    finally:
        state.clear_running_agent(pipeline_id)

    if _check_cancel(pipeline_id, "dependency_agent"):
        return
    try:
        state.add_log(pipeline_id, "Orchestrator", "Stage 2/7: Dependency Healer Agent")
        state.set_running_agent(pipeline_id, "Dependency Healer")
        dependency_agent.run(pipeline_id, requirements_txt)
    except Exception as exc:
        logger.exception("Dependency agent failed: %s", exc)
        state.update_stage(pipeline_id, "dependency_agent", "failed")
        state.add_log(pipeline_id, "DependencyAgent", f"Failed: {exc}", "error")
    finally:
        state.clear_running_agent(pipeline_id)

    if _check_cancel(pipeline_id, "security_agent"):
        return
    try:
        state.add_log(pipeline_id, "Orchestrator", "Stage 3/7: Security Triage Agent")
        state.set_running_agent(pipeline_id, "Security Triage")
        security_agent.run(pipeline_id, generated_code)
    except Exception as exc:
        logger.exception("Security agent failed: %s", exc)
        state.update_stage(pipeline_id, "security_agent", "failed")
        state.add_log(pipeline_id, "SecurityAgent", f"Failed: {exc}", "error")
    finally:
        state.clear_running_agent(pipeline_id)

    if _check_cancel(pipeline_id, "test_runner"):
        return
    try:
        state.add_log(pipeline_id, "Orchestrator", "Stage 4/7: Test Runner")
        state.set_running_agent(pipeline_id, "Test Runner")
        test_result = test_runner.run(pipeline_id, generated_code)
    except Exception as exc:
        logger.exception("Test runner failed: %s", exc)
        state.update_stage(pipeline_id, "test_runner", "failed")
        state.add_log(pipeline_id, "TestRunner", f"Failed: {exc}", "error")
    finally:
        state.clear_running_agent(pipeline_id)

    if _check_cancel(pipeline_id, "gitlab_mr"):
        return
    try:
        state.add_log(
            pipeline_id, "Orchestrator", "Stage 5/7: GitLab Workflow (Issue -> MR -> Pipeline)"
        )
        state.set_running_agent(pipeline_id, "GitLab")
        gitlab_client.simulate_full_workflow(pipeline_id, feature_request, generated_code)
    except Exception as exc:
        logger.exception("GitLab workflow failed: %s", exc)
        state.update_stage(pipeline_id, "gitlab_mr", "failed")
        state.add_log(pipeline_id, "GitLab", f"Failed: {exc}", "error")
    finally:
        state.clear_running_agent(pipeline_id)

    if _check_cancel(pipeline_id, "deployment_agent"):
        return
    try:
        state.add_log(pipeline_id, "Orchestrator", "Stage 6/7: Deployment Agent")
        state.set_running_agent(pipeline_id, "Deployment")
        deployment_agent.run(pipeline_id, generated_code, test_result)
    except Exception as exc:
        logger.exception("Deployment agent failed: %s", exc)
        state.update_stage(pipeline_id, "deployment_agent", "failed")
        state.add_log(pipeline_id, "DeploymentAgent", f"Failed: {exc}", "error")
    finally:
        state.clear_running_agent(pipeline_id)

    if _check_cancel(pipeline_id, "research_agent"):
        return
    try:
        state.add_log(
            pipeline_id,
            "Orchestrator",
            "Stage 7/7: Auto-Research Agent (self-improvement loop)",
        )
        state.set_running_agent(pipeline_id, "Auto-Research")
        res = research_agent.run(pipeline_id, generated_code, num_iterations=4)
        pct = res.get("total_improvement_pct", 0)
        state.add_log(
            pipeline_id,
            "Orchestrator",
            f"All 7 stages complete. Performance improved {pct}% via auto-research.",
            "success",
        )
    except Exception as exc:
        logger.exception("Research agent failed: %s", exc)
        state.update_stage(pipeline_id, "research_agent", "failed")
        state.add_log(pipeline_id, "ResearchAgent", f"Failed: {exc}", "error")
    finally:
        state.clear_running_agent(pipeline_id)


run_pipeline = execute_legacy_pipeline_sync


def start_pipeline_async(
    pipeline_id: str,
    feature_request: str,
    requirements_txt: Optional[str] = None,
) -> Optional[threading.Thread]:
    """
    Dispatch legacy 7-stage pipeline.

    - In `production`: daemon-thread fallback is forbidden; dispatches via Celery
      if `legacy_orchestrator_use_celery=True`, otherwise raises `RuntimeError`.
    - In `development`/`test`: dispatches via Celery when configured, or falls back
      to legacy daemon compatibility mode with DeprecationWarning.
    """
    cfg = get_settings()
    if cfg.legacy_orchestrator_use_celery:
        from worker.celery_app import celery_app

        celery_app.send_task(
            "worker.run_legacy_pipeline",
            kwargs={
                "pipeline_id": pipeline_id,
                "feature_request": feature_request,
                "requirements_txt": requirements_txt,
            },
            queue=cfg.celery_default_queue,
        )
        return None

    if cfg.app_env == "production":
        raise RuntimeError(
            "Legacy daemon-thread pipeline is disabled in production; "
            "use durable 18-stage GenerationJob API (/api/projects/{project_id}/jobs)."
        )

    warnings.warn(
        "Legacy 7-stage daemon orchestrator is deprecated; use Celery GenerationJob API.",
        DeprecationWarning,
        stacklevel=2,
    )
    t = threading.Thread(
        target=execute_legacy_pipeline_sync,
        args=(pipeline_id, feature_request, requirements_txt),
        daemon=True,
        name=f"legacy-pipeline-{pipeline_id}",
    )
    t.start()
    return t

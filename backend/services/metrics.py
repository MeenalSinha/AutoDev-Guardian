"""Prometheus metrics instrumentation & pure-ASGI HTTP latency middleware (Phase 17)."""
from __future__ import annotations

import re
import time
from typing import Iterable, Optional

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

from core.config import Settings, get_settings
from core.rate_limit import ACTIVE_RATE_LIMIT_SETTINGS

_UUID_SEG_RE = re.compile(
    r"/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?=/|$)"
)
_NUMERIC_SEG_RE = re.compile(r"/\d+(?=/|$)")


def normalize_path_template(scope: dict) -> str:
    """Resolve low-cardinality route template (never raw UUIDs/query strings)."""
    route = scope.get("route")
    path_tmpl = getattr(route, "path", None)
    if path_tmpl:
        return str(path_tmpl)
    raw_path = str(scope.get("path") or "/")
    scrubbed = _UUID_SEG_RE.sub("/{id}", raw_path)
    scrubbed = _NUMERIC_SEG_RE.sub("/{n}", scrubbed)
    return scrubbed[:128]


class ForgeMetricsRegistry:
    """Dedicated low-cardinality Prometheus CollectorRegistry for RepoTask Forge."""

    def __init__(self, buckets: Optional[Iterable[float]] = None) -> None:
        cfg = get_settings()
        hist_buckets = tuple(sorted(set(float(b) for b in (buckets or cfg.metrics_duration_buckets))))
        self.registry = CollectorRegistry(auto_describe=True)

        self.http_requests_total = Counter(
            "repotask_http_requests_total",
            "Total HTTP requests handled by RepoTask Forge API.",
            labelnames=("method", "path_template", "status_class"),
            registry=self.registry,
        )
        self.http_request_duration_seconds = Histogram(
            "repotask_http_request_duration_seconds",
            "HTTP request latency in seconds (non-streaming endpoints).",
            labelnames=("method", "path_template"),
            buckets=hist_buckets,
            registry=self.registry,
        )
        self.jobs_total = Counter(
            "repotask_jobs_total",
            "GenerationJob terminal and queued state transitions.",
            labelnames=("status",),
            registry=self.registry,
        )
        self.stage_executions_total = Counter(
            "repotask_stage_executions_total",
            "DAG stage execution outcomes across jobs.",
            labelnames=("stage_id", "outcome"),
            registry=self.registry,
        )
        self.harbor_validations_total = Counter(
            "repotask_harbor_validations_total",
            "Harbor NOP/ORACLE validation execution results.",
            labelnames=("mode", "status"),
            registry=self.registry,
        )
        self.mutation_runs_total = Counter(
            "repotask_mutation_runs_total",
            "AST mutation assessment outcomes.",
            labelnames=("outcome",),
            registry=self.registry,
        )
        self.evidence_bundles_total = Counter(
            "repotask_evidence_bundles_total",
            "Exported evidence bundle counts by profile and status.",
            labelnames=("export_profile", "status"),
            registry=self.registry,
        )
        self.sse_active_connections = Gauge(
            "repotask_sse_active_connections",
            "Current active SSE event stream connections.",
            registry=self.registry,
        )
        self.sse_events_emitted_total = Counter(
            "repotask_sse_events_emitted_total",
            "Total durable JobEvents emitted.",
            labelnames=("event_type",),
            registry=self.registry,
        )

    def record_http(self, *, method: str, path_template: str, status_code: int, duration_sec: float) -> None:
        status_cls = f"{int(status_code) // 100}xx"
        self.http_requests_total.labels(
            method=method.upper(),
            path_template=path_template,
            status_class=status_cls,
        ).inc()
        self.http_request_duration_seconds.labels(
            method=method.upper(),
            path_template=path_template,
        ).observe(max(0.0, float(duration_sec)))

    def record_job_status(self, status_name: str) -> None:
        self.jobs_total.labels(status=str(status_name)).inc()

    def record_stage(self, stage_id: str, outcome: str) -> None:
        self.stage_executions_total.labels(stage_id=str(stage_id), outcome=str(outcome)).inc()

    def record_harbor_validation(self, mode: str, status_name: str) -> None:
        self.harbor_validations_total.labels(mode=str(mode), status=str(status_name)).inc()

    def record_mutation_outcome(self, outcome: str) -> None:
        self.mutation_runs_total.labels(outcome=str(outcome)).inc()

    def record_bundle_export(self, export_profile: str, status_name: str) -> None:
        self.evidence_bundles_total.labels(
            export_profile=str(export_profile), status=str(status_name)
        ).inc()

    def record_sse_event(self, event_type: str) -> None:
        self.sse_events_emitted_total.labels(event_type=str(event_type)).inc()

    def set_sse_active(self, active: int) -> None:
        self.sse_active_connections.set(float(max(0, active)))

    def render_prometheus_text(self) -> tuple[bytes, str]:
        return generate_latest(self.registry), CONTENT_TYPE_LATEST


METRICS = ForgeMetricsRegistry()


class PrometheusHTTPMiddleware:
    """Pure-ASGI middleware collecting request counters & duration histograms cleanly."""

    def __init__(self, app, *, registry: ForgeMetricsRegistry = METRICS) -> None:
        self.app = app
        self.registry = registry

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # Skip /metrics scrape itself and long-lived SSE event stream duration inflation
        raw_path = str(scope.get("path") or "")
        method = str(scope.get("method") or "GET").upper()
        started = time.perf_counter()
        status_holder = {"code": 500}

        async def send_wrapper(message: dict) -> None:
            if message["type"] == "http.response.start":
                status_holder["code"] = int(message.get("status", 200))
            await send(message)

        app_obj = scope.get("app")
        app_cfg = getattr(getattr(app_obj, "state", None), "settings", None)
        cfg_token = ACTIVE_RATE_LIMIT_SETTINGS.set(app_cfg)
        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            ACTIVE_RATE_LIMIT_SETTINGS.reset(cfg_token)
            if raw_path != "/metrics" and not raw_path.endswith("/events"):
                tmpl = normalize_path_template(scope)
                elapsed = time.perf_counter() - started
                self.registry.record_http(
                    method=method,
                    path_template=tmpl,
                    status_code=status_holder["code"],
                    duration_sec=elapsed,
                )

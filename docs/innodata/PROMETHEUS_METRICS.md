# Prometheus Metrics Specification (Phase 17)

Implemented in [metrics.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/services/metrics.py) and [metrics_routes.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/api/metrics_routes.py) using `prometheus-client==0.26.0`.

## Exported Metrics (Bounded Cardinality)

- `repotask_http_requests_total{method, path_template, status_class}` (`Counter`)
- `repotask_http_request_duration_seconds{method, path_template}` (`Histogram`, buckets from `settings.metrics_duration_buckets`)
- `repotask_jobs_total{status}` (`Counter`)
- `repotask_stage_executions_total{stage_id, outcome}` (`Counter`)
- `repotask_harbor_validations_total{mode, status}` (`Counter`)
- `repotask_mutation_runs_total{outcome}` (`Counter`)
- `repotask_evidence_bundles_total{export_profile, status}` (`Counter`)
- `repotask_sse_active_connections` (`Gauge`)
- `repotask_sse_events_emitted_total{event_type}` (`Counter`)

High-cardinality identifiers (`user_id`, `job_id`, `task_id`, raw UUID path segments, commits) are scrubbed into parameterized route templates (`/{id}`) by `normalize_path_template` and never attached to Prometheus labels. Controlled by `settings.metrics_enabled` and `settings.metrics_auth_required`.

# Job & Stage State Machine (Phase 4)

## 1. Authoritative Status Models

Defined in [base.py](../../backend/core/models/base.py) and [entities.py](../../backend/core/models/entities.py):

- **GenerationJob statuses**: `queued`, `running`, `completed`, `failed`, `blocked`, `cancelling`, `cancelled`, `timed_out`
- **PipelineStage statuses**: `pending`, `queued`, `running`, `completed`, `failed`, `blocked`, `skipped`, `cancelled`, `timed_out`
- **JobOutbox statuses (`JOB_OUTBOX_STATUSES`)**: `pending`, `published`, `failed`, `dead_letter`
- **Failure Classifications (`FAILURE_CLASSIFICATIONS`)**: `SUCCESS`, `FAILED`, `BLOCKED`, `CANCELLED`, `TIMED_OUT`, `INFRASTRUCTURE_ERROR`

## 2. 18-Stage DAG Pipeline ([dag.py](../../backend/worker/dag.py))

1. `repo_acquisition` -> `repo_snapshot`
2. `identity_verification` (depends on `repo_acquisition`) -> `analysis_report`
3. `stable_commit_selection` (depends on `identity_verification`) -> `repo_snapshot`
4. `baseline_test_verification` (depends on `stable_commit_selection`) -> `validation_log`
5. `repository_intelligence` (depends on `baseline_test_verification`) -> `analysis_report`
6. `feature_opportunity_discovery` (depends on `repository_intelligence`) -> `analysis_report`
7. `novelty_verification` (depends on `feature_opportunity_discovery`) -> `analysis_report`
8. `feature_spec_generation` (depends on `novelty_verification`) -> `feature_spec`
9. `reference_patch_generation` (depends on `feature_spec_generation`) -> `reference_patch`
10. `feature_test_generation` (depends on `reference_patch_generation`) -> `test_suite`
11. `regression_test_selection` (depends on `baseline_test_verification`, `feature_test_generation`) -> `test_suite`
12. `harbor_task_packaging` (depends on stages 8–11) -> `harbor_package`
13. `nop_validation` (depends on `harbor_task_packaging`) -> `validation_log`
14. `oracle_validation` (depends on `harbor_task_packaging`) -> `validation_log`
15. `task_quality_assessment` (depends on `nop_validation`, `oracle_validation`) -> `quality_report`
16. `diversity_verification` (depends on `task_quality_assessment`) -> `quality_report`
17. `validated_package_assembly` (depends on `diversity_verification`) -> `evidence_bundle`
18. `evidence_reports_generation` (depends on `validated_package_assembly`) -> `evidence_bundle`

## 3. State Transitions & Fencing

```text
Job:    queued ──(claim_job_execution)──▶ running ──(all stages done)──▶ completed
          ▲                                 │  │
          │                                 │  ├──(unhandled/stage failure)──▶ failed / blocked / timed_out
          └──(recover_stale_jobs / retry)───┘  └──(request_cancel)──▶ cancelling ──▶ cancelled
```

- Every execution claim increments `attempt_count` (`GenerationJob.lease_token` and stage `attempt_count`), rejecting stale workers with `StaleExecutionLeaseError` or `StageAlreadyClaimedError` in [core_repos.py](../../backend/core/repositories/core_repos.py).
- Checkpointed `completed` stages are never overwritten during lease recovery or partial job retries.
- Dependencies are verified by `DependencyNotSatisfiedError` and `get_ready_stages` before any stage transitions from `pending` to `running`.

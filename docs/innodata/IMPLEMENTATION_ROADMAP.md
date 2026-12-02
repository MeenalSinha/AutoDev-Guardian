# RepoTask Forge Implementation Roadmap (Phases 1–19)

**Baseline Foundation:** Phase 0 (Audit, Verification & Planning) is complete. All 19 subsequent phases follow strict dependency ordering, security-by-design, and empirical completion gates.

---

### Phase 1 — Core Configuration, Secret Hygiene & Repo Isolation Foundation **[COMPLETED]**
- **Objective:** Eliminate hardcoded operational values, fix `.env` parent traversal, remove silent demo fallbacks, and enforce startup validation.
- **Scope:** `backend/core/config.py` (`pydantic-settings`), `backend/core/redaction.py`, `backend/core/repo_allowlist.py`, `backend/core/path_manager.py`, `config/repositories.yaml`, `backend/main.py`, `backend/core/logging_config.py`.
- **Tasks:** Create typed `Settings` with `APP_ENV` profiles; fix `load_dotenv()` to target explicit path only; remove hardcoded `JWT_SECRET_KEY` / `DEFAULT_ADMIN_PASSWORD` / model names; add `structlog` secret-redaction processor and request-ID middleware.
- **Dependencies:** Phase 0.
- **Deliverables:** `Settings` module, `repositories.yaml` allowlist schema, `PathManager`, `redaction.py`, updated `logging_config.py`, `.env.example`, `PHASE_1_COMPLETION_REPORT.md`.
- **Testing:** Unit/integration tests (`test_phase1_foundation.py`) verifying prod startup fails without strong `JWT_SECRET_KEY`, explicit `.env` loading, symlink/traversal rejection, and secret redaction in logs.
- **Security:** Remediated **SEC-03**, **SEC-04**, **SEC-05** (partial), **THR-06**.
- **Completion Gate:** **PASSED** (`44 passed` across Phase 1 + offline tests).

### Phase 2 — Database Layer, Migrations (Alembic) & Artifact Storage **[COMPLETED]**
- **Objective:** Replace snippet-oriented SQLite tables and in-memory `PipelineState` with PostgreSQL/SQLAlchemy 2.0 schema, Alembic migrations, and content-addressed artifact storage.
- **Scope:** `backend/core/database.py`, `backend/core/models/`, `backend/core/repositories/`, `backend/alembic/`, `backend/core/artifacts.py`, `backend/core/state.py`.
- **Tasks:** Implement models (`User`, `Project`, `Repository`, `RepositorySnapshot`, `BaselineVerification`, `GenerationJob`, `PipelineStage`, `FeatureCandidate`, `FeatureSpecification`, `ReferencePatch`, `TestSuite`, `HarborTask`, `ValidationRun`, `QualityReport`, `Artifact`, `AuditLog`); configure Alembic; implement `ArtifactStore` with SHA-256 verification and path-traversal protection.
- **Dependencies:** Phase 1.
- **Deliverables:** Alembic initial migration (`0001_initial_repotask_schema.py`), ORM models + repositories, `ArtifactStore` service, `legacy_migration.py`, `PHASE_2_COMPLETION_REPORT.md`.
- **Testing:** Migration up/down tests (SQLite + live PostgreSQL 16), foreign-key cascade tests, SHA-256 tamper-detection & concurrency tests (`test_phase2_persistence.py`).
- **Security:** Enforces canonical path containment (`THR-03`) and replaces short `String(8)` IDs with UUIDs.
- **Completion Gate:** **PASSED** on both SQLite and live PostgreSQL 16; `PipelineState` in-memory cache removed.

### Phase 3 — Authentication, Authorization (RBAC) & Ownership Enforcement **[COMPLETED]**
- **Objective:** Close unauthenticated API exposure (`SEC-01`) and enforce role-based access control and resource ownership.
- **Scope:** `backend/core/auth.py`, `backend/api/auth_routes.py`, `backend/api/dependencies.py`, `backend/api/forge_routes.py`, `backend/api/routes.py`, `backend/core/audit.py`, `backend/core/bootstrap.py`, `backend/core/middleware.py`, `backend/manage.py`.
- **Tasks:** Add `role` (`admin`, `operator`, `viewer`) to `User`; require `Depends(require_active_user)` on all non-health/auth routes; enforce `owner_id` checks on projects/jobs/tasks/artifacts/pipelines; implement admin bootstrap CLI without plaintext password logging; add `AuditLog` writer; enforce chunked body size limits.
- **Dependencies:** Phase 2.
- **Deliverables:** RBAC dependencies, ownership guards, audit logging service, pure-ASGI body size & correlation middlewares, `PHASE_3_COMPLETION_REPORT.md`.
- **Testing:** Integration tests (`test_phase3_security.py`) verifying `401` on anonymous requests, `404` on cross-user access (IDOR), `403` on insufficient role, `413` on Content-Length & chunked oversized payloads, and restart persistence.
- **Security:** Remediated **SEC-01**, **SEC-06** (ownership), **SEC-08** (chunked body limit).
- **Completion Gate:** **PASSED** (`57 passed` Phase 1–3 + offline, `60 passed` authenticated `test_api.py`).

### Phase 4 — Durable Job Queue & Worker Orchestration (Redis + Celery) **[COMPLETED]**
- **Objective:** Replace daemon `threading.Thread` orchestration with durable Celery workers, Redis broker/pub-sub, stage checkpointing, and cancellation.
- **Scope:** `backend/worker/`, `backend/api/forge_routes.py`, `backend/core/repositories/core_repos.py`, `backend/alembic/versions/0002_phases_4_6_orchestration_and_runner.py`, `docker-compose.yml`.
- **Tasks:** Configured Celery + Redis (`acks_late`, JSON serialization), Alembic migration `0002`, transactional `JobOutbox` + `reconcile_pending_outbox`, lease-fenced 18-stage DAG coordinator (`coordinator.py`), stale lease recovery (`recovery.py`), Redis+PG cooperative cancellation (`cancellation.py`), and honest `BLOCKED` status for unimplemented stages.
- **Dependencies:** Phases 1–3.
- **Deliverables:** `worker/` package, `0002` migration, updated `forge_routes.py`, `docker-compose.yml`, Phase 4 docs & `PHASE_4_COMPLETION_REPORT.md`.
- **Testing:** `test_phase4_orchestration.py` (`5 passed` offline + live `test_live_redis_postgresql_and_celery_worker_end_to_end` against PostgreSQL 16 + Redis 7 + Celery worker).
- **Security:** Separates API from worker execution; returns `503` when Redis down; prevents stale worker overwrites via `lease_token` fencing.
- **Completion Gate:** **PASSED**.

### Phase 5 — Safe Git Acquisition, Identity Verification & Baseline Runner **[COMPLETED]**
- **Objective:** Deterministically acquire allowlisted repositories, resolve 40-char commit SHAs, and verify baseline builds & test suites.
- **Scope:** `backend/services/repo_service.py`, `backend/services/baseline_service.py`, `backend/worker/stage_handlers.py`.
- **Tasks:** Implemented `RepoAcquirer`, `CleanRepoVerifier`, `RepositoryIdentityVerifier`, `CommitSelector`, SHA-256 `ArtifactStore` snapshotting, `BaselineRunner` (`defusedxml` JUnit XML + nodeid parser), and Stages 1–4 coordinator handlers.
- **Dependencies:** Phases 2, 4, 6.
- **Deliverables:** `repo_service.py`, `baseline_service.py`, `stage_handlers.py`, live Click `8.5.1` (`cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`) baseline verification & `BASELINE_TEST_RESULTS.json`.
- **Testing:** `test_phase5_repo_acquisition.py` (`5 passed`), `test_phase5_6_e2e_click.py` (`1 passed`), plus real `pallets/click` `8.5.1` Docker baseline run (`2434 passed, 0 failed, 24 skipped, 1 xfailed, 31000 deselected`).
- **Security:** Enforces allowlist URLs, git ref flag-injection validation, symlink/junction & dirty-tree checks, and zero host execution of untrusted repo tests.
- **Completion Gate:** **PASSED**.

### Phase 6 — Isolated Docker Execution Runner & Security Hardening **[COMPLETED]**
- **Objective:** Eliminate host code execution (`SEC-02`) by building a hardened container execution service for repo builds, tests, and static checks.
- **Scope:** `backend/services/execution_runner.py`, `runner/python-click-runner/Dockerfile`.
- **Tasks:** Built non-root offline runner image (`repotask-forge/python-click-runner:3.12`, UID/GID `10001`), implemented `ExecutionRunner` (`--cap-drop=ALL`, `no-new-privileges:true`, `--network=none`, read-only rootfs, bounded `/tmp` tmpfs, CPU/RAM/PID limits, secret canary scrubbing, timeout/cancellation kill, label-scoped orphan cleanup).
- **Dependencies:** Phase 1, Docker Engine.
- **Deliverables:** `ExecutionRunner`, `runner/python-click-runner/Dockerfile`, `PHASE_6_COMPLETION_REPORT.md`.
- **Testing:** `test_phase6_execution_runner.py` (`4 passed` verifying live container UID/caps/network/readonly/limits/canary exclusion, timeout kill, cooperative cancel, output truncation, and orphan cleanup).
- **Security:** Remediated **SEC-02**, **THR-02**, **THR-05**; Bandit `api core worker services -ll` reports 0 Medium/High issues.
- **Completion Gate:** **PASSED**.

### Phase 7 — Language-Aware Repository Intelligence (AST + Test/Doc Indexing) **[COMPLETED]**
- **Objective:** Replace `SimpleVectorStore` with real AST symbol extraction, call/import graph mapping, and documentation/changelog indexing.
- **Scope:** `backend/services/repo_intelligence/` (`adapters.py`, `symbol_graph.py`, `doc_indexer.py`, `test_mapper.py`, `retrieval.py`, `indexer.py`, `query.py`), `RepositoryIndex` ORM/migration `0003`.
- **Tasks:** Parse repository Python AST (classes, methods, decorators, signatures, docstrings); parse `docs/` and `CHANGES.rst`; map `tests/` files to target source modules/symbols; build hybrid BM25 + optional embedding retrieval index persisted per `RepositorySnapshot`.
- **Dependencies:** Phase 5.
- **Deliverables:** `RepositoryIntelligenceService`, `RepoIntelligenceQuery`, `SymbolGraph`, `TestSourceMapper`, Stage 5 handler, `/api/jobs/{id}/repository-index*`, `PHASE_7_COMPLETION_REPORT.md`.
- **Testing:** `test_phase7_repo_intelligence.py` (`5 passed`) verifying accurate extraction of `Command`, `Group`, `Option`, `PowerShellComplete`, doc/changelog indexing, test-file mappings, and untrusted repo file safety.
- **Security:** Pure AST/text parsing—never imports, executes, or adds target repo files to `sys.path` on the worker host.
- **Completion Gate:** **PASSED**.

### Phase 8 — Provider-Independent AI Gateway, Structured Output Validation & Cost Tracking **[COMPLETED]**
- **Objective:** Replace `mistral_client.py` with a configurable, schema-enforcing `LLMGateway` supporting multiple providers and strict error handling.
- **Scope:** `backend/services/llm/` (`gateway.py`, `providers.py`, `prompts.py`, `accounting.py`, `rate_limiter.py`, `security.py`), YAML prompt templates, `config/llm_pricing.yaml`, `LLMCallLog`.
- **Tasks:** Implement 5 provider adapters (`openai`, `anthropic`, `gemini`, `ollama`, `openai_compatible`); enforce Pydantic v2 JSON schema parsing with bounded repair retries; wrap untrusted repo snippets in `<untrusted_repo_content>` anti-injection delimiters; track input/output tokens and USD cost per `GenerationJob` against `AI_MAX_COST_USD_PER_JOB`.
- **Dependencies:** Phases 1, 2.
- **Deliverables:** `LLMGateway`, structured response enforcement, token/cost ledger integration, `/api/jobs/{id}/llm-usage`, `PHASE_8_COMPLETION_REPORT.md`.
- **Testing:** `test_phase8_llm_gateway.py` (`5 passed`) with recorded HTTP fixtures across all 5 adapters, schema repair, failure artifact persistence, prompt-injection defense, and concurrent budget cap enforcement.
- **Security:** Remediates **SEC-05**, **THR-01** (prompt-injection delimiters) and eliminates silent demo fallback.
- **Completion Gate:** **PASSED**.

### Phase 9 — Feature Opportunity Discovery & Multi-Stage Novelty Verification **[COMPLETED]**
- **Objective:** Autonomously propose non-bug-fix feature opportunities across distinct repo subsystems and prove they do not already exist upstream.
- **Scope:** `backend/services/discovery_service.py`, `backend/services/novelty_verifier.py`, Stages 6 & 7 handlers, `/api/jobs/{id}/candidates*`.
- **Tasks:** Prompt `LLMGateway` with `RepoIntelligenceQuery` subsystem summaries to generate oversampled candidates (`>=8` for `5` targets); deterministically reject bug-fix/refactor-only candidates; run deterministic `NoveltyVerifier` checking symbol index, inherited class parameters, CLI option names, `CHANGES.rst`/docs, and read-only upstream commits post-`base_commit`.
- **Dependencies:** Phases 7, 8.
- **Deliverables:** `DiscoveryService`, `NoveltyVerifier`, persisted `FeatureCandidate` records, `PHASE_9_COMPLETION_REPORT.md`.
- **Testing:** `test_phase9_discovery.py` + `test_phase9_novelty.py` confirming existing Click `8.5.1` features (`PowerShellComplete`, `custom_version_option`, `Argument(help=...)`), duplicates, bug fixes, refactors, and post-baseline commits are rejected while selecting 5 diverse `verified_novel` tasks.
- **Security:** Untrusted repo content isolated in data blocks (`THR-01`); read-only `git` subprocess inspections never mutate baseline checkout.
- **Completion Gate:** **PASSED**.

### Phase 10 — Feature Specification (`instruction.md`) Generation & Quality Gates **[COMPLETED]**
- **Objective:** Generate clear, self-contained, non-leaking `instruction.md` specifications matching target repository idioms.
- **Scope:** `backend/services/spec_generator.py`, `backend/services/spec_linter.py`, Stage 8 handler, `/api/jobs/{id}/specifications*`.
- **Tasks:** Generate behavioral specification (public API signatures, edge cases, CLI/exception semantics, backward compatibility); implement deterministic anti-leakage linter blocking internal test names, patch code snippets, or Harbor paths; compute clarity checklist score; bind immutable locked versions & SHA-256 hashes.
- **Dependencies:** Phases 8, 9.
- **Deliverables:** `SpecGenerator`, `SpecLinter`, versioned `FeatureSpecification` artifacts, `PHASE_10_COMPLETION_REPORT.md`.
- **Testing:** `test_phase10_spec_linter.py` + `test_phase10_spec_generator.py` (`4 passed`) rejecting specs with diff hunks, `test_*.py` / `pytest`, or `/logs/verifier`, verifying bounded repair tracking, and failing Stage 8 cleanly when leakage persists.
- **Security:** Enforces **TB-4** (anti-leakage boundary).
- **Completion Gate:** **PASSED**.

### Phase 11 — Reference Patch (`solution/`) Generation & Patch Verification **[COMPLETED]**
- **Objective:** Generate clean unified `git diff` reference implementations against `base_commit` and verify applicability, syntax, and static safety.
- **Scope:** `backend/services/patch_generator.py`, `backend/services/patch_verifier.py`, `backend/services/offline_policy.py`, `backend/worker/stage_handlers_phase11_13.py` (Stage 9).
- **Tasks:** Generate structured `ImplementationPlan` & unified diffs scoped to relevant modules; verify `git apply --check` on disposable git clones; compile Python AST & run AST delta offline/security checks (`REQ-14`); execute Docker `py_compile`; implement bounded repair loop preserving failed attempts; generate LF `solve.sh`.
- **Dependencies:** Phases 6, 8, 10.
- **Deliverables:** `PatchGenerator`, `PatchVerifier`, `solution/reference.patch`, `solution/solve.sh` (LF line endings), `PHASE_11_COMPLETION_REPORT.md`.
- **Testing:** `test_phase11_patch_verifier.py` (4 passed) & `test_phase11_patch_generator.py` (2 passed) rejecting malformed diffs, traversal/binary/symlink/test diffs, and unsafe imports.
- **Security:** Mitigates **THR-03**, **THR-05**, **REQ-14**.
- **Completion Gate:** **PASSED**.

### Phase 12 — Feature Test & Regression Test (`fail_to_pass` / `pass_to_pass`) Generation **[COMPLETED]**
- **Objective:** Generate thorough `pytest` feature tests from specifications alone, select impact-relevant baseline regression tests, and verify differential behavior (`fail` on baseline, `pass` on patched).
- **Scope:** `backend/services/test_generator.py`, `backend/services/regression_selector.py`, `backend/services/differential_validator.py`, Stages 10–11 handlers.
- **Tasks:** Generate independent `pytest` tests excluding patch diffs from prompts; enforce AST offline & anti-tautology policy; verify feature tests collect cleanly and fail on baseline inside `--network=none` containers; select verified baseline nodeids ranked by `RepoIntelligenceQuery` + `SymbolGraph.impact_radius`; emit offline LF `tests/test.sh` writing `/logs/verifier/reward.txt` & `reward.json` (`REQ-13`).
- **Dependencies:** Phases 6, 7, 11.
- **Deliverables:** `TestGenerator`, `RegressionSelector`, `DifferentialValidator`, `PHASE_12_COMPLETION_REPORT.md`.
- **Testing:** `test_phase12_test_generator.py` (2 passed) & `test_phase12_regression_and_differential.py` (2 passed).
- **Security:** Enforces **REQ-14** / **THR-05** (zero network/credentials in tests).
- **Completion Gate:** **PASSED**.

### Phase 13 — Harbor `0.25.x` Task Packager **[COMPLETED]**
- **Objective:** Assemble verified components into strict Harbor `0.25.x` task directories passing `harbor lint`.
- **Scope:** `backend/services/harbor_packager.py`, Stage 12 handler, `backend/alembic/versions/0004_phases_11_13_tasks.py`.
- **Tasks:** Emit `instruction.md`, programmatic `tomli_w` `task.toml` (`schema_version = "1.4"`, 40-char `base_commit`, license, non-root `agent.user`, `environment_mode = "shared"`, `[metadata.harbor.lint] ignore = ["shared-verifier"]`), digest-pinned non-root `environment/Dockerfile`, `solution/`, and `tests/`; verify visibility separation; run real `harbor lint --json` and `Task.is_valid_dir()`.
- **Dependencies:** Phases 10–12.
- **Deliverables:** `HarborPackager` service, Alembic `0004`, 5 validated Click `8.5.1` Harbor task folders (`test_phase11_13_e2e_click.py`), `PHASE_13_COMPLETION_REPORT.md`.
- **Testing:** `test_phase13_harbor_packager.py` (3 passed) & 5-task live Click `8.5.1` Docker + Harbor E2E (`1 passed`, Stages 1–12 completed -> Stage 13 `BLOCKED`).
- **Security:** Validates zero secrets, zero `.git` exposure, and zero test leakage into `environment/`.
- **Completion Gate:** **PASSED**.

### Phase 14 — Automated Harbor NOP & ORACLE Validation Engine **[COMPLETED]**
- **Objective:** Execute real `harbor run` validation passes (`-a nop` and `-a oracle`) and persist all logs and rewards.
- **Scope:** `backend/services/harbor_validator.py`, `backend/services/harbor_container_cleanup.py`, `backend/services/harbor_repair.py`, `backend/worker/stage_handlers_phase14.py` (Stages 13–14), `backend/alembic/versions/0005_phase14_validation_runs.py`, `backend/api/forge_routes.py`, `docker-compose.yml`.
- **Tasks:** Execute `harbor run -p <task_dir> -a nop -k 1 -o <out_dir> --job-name <run_name> --no-delete -y` (assert `reward == 0.0`, `exception_info is None`); execute `harbor run -p <task_dir> -a oracle -k 1 -o <out_dir> --job-name <run_name> --no-delete -y` (assert `reward == 1.0`, `exception_info is None`); store all stdout/stderr/result.json/test-stdout artifacts prior to ownership-verified container cleanup; persist extended `ValidationRun` records (with `null` reward / crash classification never converted to `0.0`); isolate Docker socket behind internal `harbor-docker-proxy` + `harbor-worker` on `repotask.validation`; execute bounded ORACLE patch repair creating immutable `v2+` packages and re-running both NOP & ORACLE.
- **Dependencies:** Phases 6, 13.
- **Deliverables:** `HarborValidator`, `HarborContainerCleanup`, `HarborValidationRepairService`, Stages 13–14 DAG handlers (`oracle_validation` depends on `("harbor_task_packaging", "nop_validation")`), Alembic `0005`, validation API routes, `PHASE_14_COMPLETION_REPORT.md`.
- **Testing:** `test_phase14_harbor_result_parser.py`, `test_phase14_harbor_commands.py`, `test_phase14_validation_persistence.py`, `test_phase14_container_cleanup.py`, `test_phase14_repair.py`, live Harbor CLI/Docker integration (`test_phase14_harbor_validation.py`), and 5-task Click `8.5.1` E2E (`test_phase14_e2e_five_tasks.py`).
- **Security:** Runs Harbor with allowlisted env (`shell=False`, secrets stripped) inside dedicated `harbor-worker` connected to internal `harbor-docker-proxy`; strict ownership checks for container cleanup and API access.
- **Completion Gate:** **PASSED** — Both `nop == 0.0` and `oracle == 1.0` empirically verified via live `harbor 0.25.0` CLI & Docker across all 5 Click `8.5.1` benchmark tasks; Stage 15 (`task_quality_assessment`) remains `BLOCKED`.

### Phase 15 — Mutation Testing, Task Quality Assessment & Diversity Verification **[COMPLETED]**
- **Objective:** Prove generated feature tests catch deliberately broken implementations and verify 5-task diversity and quality (`REQ-03`, `REQ-15`).
- **Scope:** `backend/services/quality/` (`mutation_operators.py`, `mutation_classifier.py`, `mutation_runner.py`, `mutation_tester.py`, `quality_rubric.py`, `quality_assessor.py`, `diversity_features.py`, `diversity_verifier.py`), `backend/worker/stage_handlers_phase15.py` (Stages 15–16), Alembic `0006_phases_15_17_quality_evidence.py`.
- **Tasks:** Apply deterministic patch-scoped AST mutations to `reference.patch`, run per-mutant tests in isolated Docker containers, compute `KILLED / (KILLED + SURVIVED)` excluding infra/invalid (`NULL` on 0 denominator), score 7-dimension quality rubric with fail-closed overrides, and compute multi-modal pairwise diversity to select 5 distinct tasks.
- **Dependencies:** Phase 14.
- **Deliverables:** `MutationTester`, `QualityAssessor`, `DiversityVerifier`, extended `QualityReport` records, Stages 15–16 handlers, `PHASE_15_COMPLETION_REPORT.md`.
- **Testing:** `test_phase15_mutation_tester.py` (including real Docker strong vs weak tests), `test_phase15_quality_assessor.py`, `test_phase15_diversity_verifier.py`, `test_phase15_e2e_quality.py` (`8 + 6 passed`).
- **Security:** Mutations execute solely inside isolated `--network=none` containers via `ExecutionRunner` and `PathManager`.
- **Completion Gate:** **PASSED**.

### Phase 16 — Evidence Bundling, Reporting & Reproducibility Audit Trail **[COMPLETED]**
- **Objective:** Produce complete, tamper-evident validation evidence, technical documentation outputs, and exportable competition bundles (`REQ-15`, `REQ-16`).
- **Scope:** `backend/services/evidence_reporter.py`, `backend/services/bundle_exporter.py`, `backend/services/secret_scanner.py`, `backend/worker/stage_handlers_phase16.py` (Stages 17–18), `EvidenceBundle` ORM/Alembic `0006`.
- **Tasks:** Aggregate verified causal provenance into `JOB_EVIDENCE.json` + `VALIDATION_REPORT.md`; enforce copy-only secret scanning (`THR-06`); generate deterministic ZIPs with `SHA256SUMS.json`, profile visibility (`reviewer`/`public`/`internal`), and round-trip extraction/rehash verification.
- **Dependencies:** Phases 14, 15.
- **Deliverables:** `EvidenceReporter`, `BundleExporter`, `SecretScanner`, immutable `EvidenceBundle` rows, `PHASE_16_COMPLETION_REPORT.md`.
- **Testing:** `test_phase16_secret_scanner.py`, `test_phase16_evidence_reporter.py`, `test_phase16_bundle_exporter.py`, `test_phase16_e2e_export.py` (`5 passed`).
- **Security:** Runs pre-export secret scanner (`THR-06`) and Zip-Slip/traversal-safe ZIP builder without mutating internal source artifacts.
- **Completion Gate:** **PASSED**.

### Phase 17 — RepoTask Forge API Surface & Real-Time Observability **[COMPLETED]**
- **Objective:** Expose clean, authenticated REST + SSE endpoints for RepoTask Forge workflows and Prometheus/health telemetry.
- **Scope:** `backend/api/repo_routes.py`, `job_routes.py`, `task_routes.py`, `event_routes.py`, `health_routes.py`, `metrics_routes.py`, `backend/api/schemas/phase17.py`, `backend/services/event_bus.py`, `backend/services/metrics.py`, `backend/main.py`.
- **Tasks:** Build authenticated paginated endpoints for repository acquisition/snapshots, jobs, quality/diversity reports, Harbor validation dispatch, evidence ZIP export/download; implement durable `JobEvent` + Redis Pub/Sub SSE streaming (`Last-Event-ID`, query-token rejection, client cap); add `/health/{live,ready,infrastructure}` and low-cardinality Prometheus `/metrics`.
- **Dependencies:** Phases 3, 4, 16.
- **Deliverables:** OpenAPI 3.x REST + SSE API, Prometheus instrumentation, `PHASE_17_COMPLETION_REPORT.md`.
- **Testing:** `test_phase17_repo_api.py`, `test_phase17_job_api.py`, `test_phase17_task_api.py`, `test_phase17_sse.py`, `test_phase17_health.py`, `test_phase17_metrics.py`, `test_phase17_security.py`, `test_phase17_openapi.py` (`8 passed`).
- **Security:** Rate-limited (`ACTIVE_RATE_LIMIT_SETTINGS`), schema-validated, ownership-enforced (`404` IDOR), Docker-isolated API, and query-string JWTs blocked (`401`).
- **Completion Gate:** **PASSED**.

### Phase 18 — RepoTask Forge Frontend UI Redesign (React + Vite)
- **Objective:** Redesign the React + Vite frontend for RepoTask Forge and establish real automated frontend testing.
- **Scope:** `frontend/src/`, `frontend/package.json` (add Vitest + React Testing Library + `package-lock.json`).
- **Tasks:** Upgrade/audit npm dependencies and commit `package-lock.json`; implement React Router routes; remove hardcoded credential hints (`Login.js`); build RepoTask Forge pages (Repository & Baseline Explorer, 18-Stage Job Command Center, Feature Candidate & Novelty Inspector, Spec/Diff/Test Viewer, Harbor NOP/ORACLE Validation Matrix, Mutation & Diversity Report, Bundle Exporter); write Vitest unit/component tests; fix `frontend/Dockerfile` healthcheck.
- **Dependencies:** Phase 17.
- **Deliverables:** Redesigned React UI, Vitest suite, clean `npm run build` & `npm test`.
- **Testing:** Vitest component/API-mock tests passing in CI + production Vite build (`chunkSizeWarningLimit` addressed via code splitting).
- **Security:** Remediates **SEC-09** and removes credential hints in `Login.js`.
- **Completion Gate:** `npm test` executes real Vitest assertions and passes; `npm run build` succeeds cleanly.

### Phase 19 — End-to-End Competition Run (`pallets/click` 5-Task Factory), Hardening & Submission Readiness
- **Objective:** Execute the automated RepoTask Forge pipeline end-to-end on `pallets/click` `8.5.1`, validate all 5 generated tasks with Harbor `0.25.x`, and assemble all competition deliverables (`REQ-16`, `REQ-17`).
- **Scope:** Full Docker Compose stack, competition dataset output, documentation, walkthrough demo prep.
- **Tasks:** Run full pipeline from clean Docker Compose deployment on `pallets/click` (`cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`); verify 5 distinct Harbor tasks pass `harbor lint`, `nop` (`0.0`), `oracle` (`1.0`), and mutation testing; verify clean fresh-clone reproducibility; finalize technical explanation (including full model/tool declaration) and walkthrough demo artifacts.
- **Dependencies:** Phases 1–18.
- **Deliverables:** 5 validated Click Harbor tasks, complete `VALIDATION_EVIDENCE`, Technical Explanation, clean runnable repository.
- **Testing:** Fresh-environment end-to-end Docker Compose smoke & validation run; zero manual task-patch edits.
- **Security:** Final pre-submission secret scan, container hardening audit, offline test compliance check.
- **Completion Gate:** All 17 competition requirements (`REQ-01`..`REQ-17`) verified `PASS` with reproducible evidence.

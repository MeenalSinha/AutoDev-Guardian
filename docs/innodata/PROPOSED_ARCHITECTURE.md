# Proposed Target Architecture: RepoTask Forge

## 1. Architectural Principles

1. **Deterministic Verification Authority:** AI models propose candidates, specs, patches, and tests, but **AI is never the authority** on repository identity, Git SHAs, patch applicability, test outcomes, Harbor compliance, or reward numbers. Deterministic tooling (`git`, `pytest`, `harbor`, AST/diff parsers) is the sole source of truth.
2. **Strict Execution Isolation:** The FastAPI control plane **never** executes untrusted repository code, AI-generated patches, or tests on the host. All repository test runs, mutation checks, and Harbor trials execute inside isolated, non-root containers managed by dedicated worker/runner services without application secrets.
3. **Zero Silent Fallbacks:** Production execution never falls back to synthetic demo mocks, regex stubs, or fake Docker health checks. Failures surface explicitly with full logs, retry state, and actionable diagnostics.
4. **Configuration-Driven:** Repositories, model providers, timeouts, resource quotas, and storage paths come from validated configuration, never hardcoded constants.

---

## 2. System Component Diagram

```mermaid
flowchart TB
    UI["React + Vite Frontend\n(Job Monitor, Diff/Spec Viewer, Harbor Matrix)"]
    API["FastAPI Control Plane\n(Auth/RBAC, REST API, SSE Logs, Schema Validation)"]
    DB[("PostgreSQL\n(Metadata, Jobs, Tasks, Trials, Audit)")]
    ARTIFACTS[("Artifact Store\n(Patches, Logs, Harbor Packages, Reports)")]
    REDIS[("Redis\n(Celery Broker & Event Pub/Sub)")]

    subgraph WORKERS["Durable Worker Tier (Celery)"]
        W_PIPE["Pipeline Orchestrator Worker\n(Stage DAG, Retries, Cancellation)"]
        W_INTEL["Repo Intelligence Service\n(Git, AST, Doc/Test Indexer, Vector/BM25)"]
        W_GEN["AI Generation Services\n(Discovery, Spec, Patch, Feature Tests)"]
        W_QUAL["Quality & Diversity Verifier\n(Novelty, Mutation Testing, Diversity Matrix)"]
    end

    AI["Provider-Agnostic LLM Gateway\n(Structured Outputs, Cost/Token Tracking)"]

    subgraph EXEC["Isolated Execution Infrastructure"]
        RUNNER["Execution Runner Service\n(Baseline Pytest, Patch Check, Mutation Runs)"]
        HARBOR["Harbor 0.25.x Runner\n(harbor lint, nop, oracle)"]
        DOCKER[("Docker Engine\n(Non-root Containers, CPU/Mem/PID Limits, Offline Tests)")]
    end

    UI -->|"HTTPS + JWT"| API
    API --> DB
    API --> ARTIFACTS
    API -->|"Enqueue / Cancel"| REDIS
    REDIS --> W_PIPE
    W_PIPE --> DB
    W_PIPE --> ARTIFACTS
    W_PIPE --> W_INTEL
    W_PIPE --> W_GEN
    W_PIPE --> W_QUAL
    W_PIPE --> RUNNER
    W_PIPE --> HARBOR
    W_GEN --> AI
    W_QUAL --> AI
    RUNNER --> DOCKER
    HARBOR --> DOCKER
```

---

## 3. Service Boundaries & Responsibilities

| Boundary | Components | Allowed Responsibilities | Strictly Prohibited |
|---|---|---|---|
| **Control Plane (API)** | FastAPI, Pydantic v2, JWT/RBAC, slowapi | Auth, project/repo registration, job submission, reading DB/artifacts, SSE log streaming, ZIP export. | Running `pytest`, `git clone`, `docker build`, `harbor run`, or calling LLMs synchronously inside request threads. |
| **Durable Orchestration** | Redis + Celery | Executing the 18-stage Repo-to-Task DAG asynchronously, stage state transitions, bounded retries, checkpoint recovery, cancellation checks. | Holding canonical state solely in process memory. |
| **Repository Intelligence** | GitPython/`git` CLI, Python `ast`, `tree-sitter` (optional future multi-lang), SQLite/PGVector or Qdrant/FAISS | Shallow/full cloning of allowlisted repos, SHA verification, AST symbol & call-graph extraction, test-to-source mapping, doc/changelog indexing. | Executing imported target repo code on the API/worker host during static analysis. |
| **AI Generation Services** | Provider-agnostic `LLMGateway` (OpenAI / Anthropic / Gemini / Ollama / vLLM adapters) | Generating structured feature candidates, `instruction.md`, unified `git diff` patches, and `pytest` suites under strict JSON/schema validation and prompt-injection delimiters. | Claiming tests pass or fabricating metrics/SHAs/rewards. |
| **Execution & Harbor Runner** | Dedicated container runner + `harbor==0.25.*` CLI | Building task Docker images, running baseline `pytest`, verifying `git apply --check`, running mutation tests, invoking `harbor lint`, `harbor run -a nop`, and `harbor run -a oracle`. | Receiving LLM API keys, JWT secrets, or DB credentials inside task containers. |
| **Persistence & Artifacts** | PostgreSQL + Alembic + S3-compatible / local content-addressed artifact root | Relational metadata, immutable artifact digests (SHA-256), Harbor trial logs, JSON evidence reports. | Storing large raw repos/containers in SQL columns. |

---

## 4. End-to-End 18-Stage Pipeline Design (Task 0.6)

```text
[1] Repository Acquisition (Det) -> [2] Identity Verification (Det) -> [3] Stable Commit Selection (Det)
  -> [4] Baseline Test Verification (Det/Docker) -> [5] Repository Intelligence (Det/AST+Index)
  -> [6] Feature Opportunity Discovery (AI + AST) -> [7] Novelty Verification (Det + AI)
  -> [8] Feature Specification Generation (AI + Det Linter) -> [9] Reference Patch Generation (AI + Det git apply)
  -> [10] Feature Test Generation (AI + Det AST/Offline Check) -> [11] Regression Test Selection (Det Call-Graph)
  -> [12] Harbor Task Packaging (Det) -> [13] NOP Validation (Det/Harbor) -> [14] ORACLE Validation (Det/Harbor)
  -> [15] Task Quality & Mutation Assessment (Det + AI Rubric) -> [16] Diversity Verification (Det + AI)
  -> [17] Validated Task Package Assembly (Det) -> [18] Evidence & Reports Generation (Det)
```

*(Det = Deterministic Tooling; AI = LLM-assisted with deterministic validation gate.)*

### Per-Stage Contract Summary

| # | Stage | Inputs | Outputs | Responsible Component | Validation & Failure Gate | Retry Policy |
|---|---|---|---|---|---|---|
| **1** | **Repository Acquisition** | Allowlisted repo slug/URL | Bare/clean local mirror | `RepoAcquirer` (Det) | URL matches allowlist; clone exits 0; size within quota. | 3x exponential backoff on transient Git network error. |
| **2** | **Identity Verification** | Local repo mirror | Verified repo metadata + license | `RepoIdentityVerifier` (Det) | `origin` URL matches allowlist; expected license (`BSD-3-Clause`) & packaging (`pyproject.toml`) present. | Fail fast (0 retries on mismatch). |
| **3** | **Stable Commit Selection** | Verified repo, optional tag/commit | 40-char `base_commit` SHA, tag name | `CommitSelector` (Det) | Tag resolves via `git rev-parse <tag>^{commit}`; working tree clean; excludes unreleased `dev` snapshots unless explicitly allowed. | Fail fast on invalid tag/dirty tree. |
| **4** | **Baseline Test Verification** | Repo @ `base_commit` | `BASELINE_TEST_RESULTS.json`, nodeid list | `BaselineRunner` (Det, Docker) | Container builds cleanly; `pip install -e .` succeeds; `0` failed/errored baseline tests; >=1 test collected. | 1 retry on transient container start; fail job if baseline tests fail. |
| **5** | **Repository Intelligence** | Repo @ `base_commit`, baseline test map | Symbol graph, module index, doc/changelog summaries | `RepoIntelligence` (Det) | AST parses all `.py` files without crash; test-to-source import graph built. | 1 retry. |
| **6** | **Feature Opportunity Discovery** | Repo intel, target count (e.g., 5+ buffer) | Ranked `FeatureCandidate` list (bug fixes excluded) | `DiscoveryService` (AI + Det filter) | Schema valid; `task_type == "feature"`; references real repo modules/symbols; targets >=7 candidates to yield 5 verified tasks. | Up to 3 prompt retries with feedback. |
| **7** | **Novelty Verification** | `FeatureCandidate`, AST index, `CHANGES.md`, upstream `main` diff | `NoveltyVerdict` (novel vs duplicate) | `NoveltyVerifier` (Det + AI) | Reject if proposed API/symbol/CLI flag already exists in `base_commit` or `CHANGES.md` / unreleased `main`. | No retry (drop duplicate candidate). |
| **8** | **Feature Spec Generation** | Approved `FeatureCandidate`, module context | `instruction.md` | `SpecGenerator` (AI + Det Linter) | Must specify exact public API/behavior/edge cases; **must not leak** patch code, internal test filenames, or solution hints. | Up to 2 regeneration retries on lint failure. |
| **9** | **Reference Patch Generation** | `instruction.md`, repo source @ `base_commit` | Unified diff `reference.patch` | `PatchGenerator` (AI + Det) | `git apply --check` succeeds on clean `base_commit`; Python AST compiles; static check passes (no malicious code/network calls). | Up to 3 repair loops feeding `git apply`/compile errors back. |
| **10** | **Feature Test Generation** | `instruction.md`, `reference.patch`, repo test conventions | `tests/test_<feature>.py`, `fail_to_pass.json` | `TestGenerator` (AI + Det) | Valid pytest syntax; imports no network/secret libs; fails on clean `base_commit` and passes on patched repo. | Up to 3 repair loops. |
| **11** | **Regression Test Selection** | Baseline test list, changed files/symbols | `tests/pass_to_pass.json` | `RegressionSelector` (Det) | Selects direct + transitive dependent tests (plus smoke core tests); verifies 100% pass on both unpatched & patched repo. | Re-select or fail candidate if regression breaks. |
| **12** | **Harbor Task Packaging** | Spec, patch, tests, `base_commit`, template | Complete Harbor `0.25.x` task folder | `HarborPackager` (Det) | LF line endings enforced; `harbor lint --json` exits 0; `Task.is_valid_dir()` True; 40-char `base_commit` in `task.toml`. | Fail fast on schema error. |
| **13** | **NOP Validation** | Packaged Harbor task dir | `nop` `result.json`, `test-stdout.txt` | `HarborValidator` (Det/Harbor) | `exception_info is None`; `reward == 0.0`; all `pass_to_pass` tests pass; `fail_to_pass` tests fail. | 1 retry on infra error; reject task on wrong reward. |
| **14** | **ORACLE Validation** | Packaged Harbor task dir | `oracle` `result.json`, `oracle.txt`, `test-stdout.txt` | `HarborValidator` (Det/Harbor) | `exception_info is None`; `reward == 1.0`; all `fail_to_pass` + `pass_to_pass` tests pass. | Up to 2 repair loops back to Stage 9/10, else drop candidate. |
| **15** | **Task Quality & Mutation Assessment** | Validated task, patch, tests | `QualityReport` + mutation kill score | `QualityAssessor` (Det + AI) | Deliberate patch mutations (negated branches, removed returns, altered constants) **must** drop test reward `< 1.0`. | Flag/reject weak tests if mutation score below threshold. |
| **16** | **Diversity Verification** | Pool of validated tasks | `DiversityMatrix` across 5 selected tasks | `DiversityVerifier` (Det + AI) | Verifies distinct target subsystems, distinct behavioral/rule changes, and low AST/spec similarity across the 5 chosen tasks. | Request additional candidate if <5 diverse tasks. |
| **17** | **Validated Task Package** | 5 selected & verified Harbor task dirs | Versioned dataset bundle + checksums | `BundleAssembler` (Det) | SHA-256 manifest + `harbor lint` re-check on exported bundle. | Fail fast on checksum mismatch. |
| **18** | **Evidence & Reports** | All stage logs, Harbor trials, metrics | `VALIDATION_EVIDENCE.md`, JSON summaries, export ZIP | `EvidenceReporter` (Det) | Every reward/count derived strictly from stored Harbor `result.json` and `pytest` reports. | Retry artifact write only. |

---

## 5. Failure Handling & Recovery

- **Worker Crash / Restart:** Celery `acks_late=True` + PostgreSQL stage checkpoints ensure interrupted jobs transition cleanly from `running` to `interrupted` or resume from the last completed deterministic artifact without zombie `running` states.
- **Container Orphan Prevention:** Every Docker execution wraps container lifecycle in `try/finally` with `--label repotask.job_id=<id>` and periodic reaper cleanup of containers exceeding `max_ttl_sec`.
- **Quota / LLM Rate-Limit Handling:** Exponential backoff with jitter up to `llm_max_retries`; hard per-job token/cost budget cap prevents runaway loops.

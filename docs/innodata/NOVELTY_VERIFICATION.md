# Multi-Stage Novelty Verification (Phase 9 / Stage 7)

## 1. Purpose
[`NoveltyVerifier`](../../backend/services/novelty_verifier.py) prevents false novelty claims by auditing every Stage 6 candidate against deterministic repository truth before allowing any candidate into Stage 8 specification generation.

---

## 2. Verification Checks (1–5)

| Check | Scope & Mechanism | Rejection Outcome |
|---|---|---|
| Non-Feature Guard | Re-validates `task_type` and bug-fix/refactor-only markers | `rejected_bug_fix` / `rejected_refactor_only` |
| Evidence Completeness Guard | Ensures non-empty index & grounded `target_files` exist in `indexed_files` | `insufficient_evidence` (never defaults unknown to novel) |
| Check 1 & 2: AST Symbol & Parameter Index | Exact + prefix-normalized symbol lookup against `SymbolGraph`, class+parameter matching including ancestor class inheritance (e.g. `Argument(help=...)`), and decorators | `rejected_existing_feature` with file & line citations |
| Check 3: Documentation & Changelog Scan | Searches `README*`, `CHANGES*`, `.md`, `.rst`, and docstrings for existing feature coverage | `rejected_existing_feature` with doc citations |
| Check 4: Controlled Upstream Post-Baseline Git Check | Read-only `git log --all --not <baseline_sha>` scan without altering checked-out baseline | `rejected_existing_feature` with post-baseline commit SHA |
| Check 5: Cross-Candidate Duplicate Check | Token-Jaccard + normalized identifier & subsystem/file similarity vs higher-ranked accepted candidates | `rejected_duplicate` with `duplicate_of_candidate_id` |

Only candidates passing all checks reach `VERIFIED_NOVEL`, and Stage 7 selects at least `Settings.discovery_target_task_count` (`5`) diverse verified candidates (`selected_for_generation=True`), failing transparently if fewer than `5` pass.

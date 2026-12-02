"""Independent Specification-Driven Feature Test Generator (Phase 12 / DAG Stage 10)."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.artifacts import ArtifactStore
from core.config import Settings, get_settings
from core.models import FeatureCandidate, FeatureSpecification, ReferencePatch, TestSuite
from core.path_manager import PathManager
from core.repositories import TaskRepository
from services.baseline_service import parse_pytest_collect_output, parse_pytest_junit_xml, parse_pytest_summary_line
from services.execution_runner import ExecutionRunner
from services.llm import LLMGateway, wrap_untrusted_content
from services.offline_policy import ASTPolicyChecker
from services.repo_intelligence import RepoIntelligenceQuery


class TestGenerationError(RuntimeError):
    """Raised when independent feature test generation or baseline fail-check fails."""

    __test__ = False


class GeneratedFeatureTestPayload(BaseModel):
    """Structured pytest suite returned by LLMGateway."""

    test_file_name: str = Field(..., min_length=8, max_length=120)
    test_code: str = Field(..., min_length=40)
    criteria_mapping: dict[str, list[str]] = Field(..., min_length=1)
    rationale: str = Field(..., min_length=10, max_length=4000)


def _sanitize_test_filename(raw_name: str, fallback_slug: str) -> str:
    base = Path(raw_name.replace("\\", "/")).name
    clean = re.sub(r"[^a-zA-Z0-9_]+", "_", base.removesuffix(".py")).strip("_").lower()
    if not clean:
        clean = re.sub(r"[^a-z0-9_]+", "_", fallback_slug.lower()).strip("_") or "generated"
    if not clean.startswith("test_"):
        clean = f"test_{clean}"
    return f"{clean[:96]}.py"


class TestGenerator:
    """Generates independent spec-driven pytest suites, checks offline AST policy & baseline failures."""

    __test__ = False

    def __init__(
        self,
        *,
        gateway: LLMGateway,
        settings: Optional[Settings] = None,
        execution_runner: Optional[ExecutionRunner] = None,
    ) -> None:
        self.gateway = gateway
        self.settings = settings or gateway.settings or get_settings()
        self.execution_runner = execution_runner or ExecutionRunner(settings=self.settings)
        self.path_manager = PathManager.from_settings(self.settings)
        self.ast_checker = ASTPolicyChecker(
            forbidden_imports=self.settings.testgen_forbidden_imports,
            forbidden_calls=self.settings.testgen_forbidden_calls,
            require_test_functions=True,
            min_test_functions=self.settings.testgen_min_test_functions,
            reject_external_urls=True,
        )

    def _build_spec_only_context(
        self,
        *,
        candidate: FeatureCandidate,
        repo_query: RepoIntelligenceQuery,
        repo_path: Path,
    ) -> str:
        """Build context strictly from public API + baseline test style (NEVER reference patch diffs)."""
        blocks: list[str] = []
        pub_syms = repo_query.public_symbols(candidate.target_subsystem)[:25]
        if pub_syms:
            sig_lines = "\n".join(
                f"{s.file_path}:{s.start_line} | {s.signature or s.qualname}"
                for s in pub_syms
            )
            blocks.append(
                wrap_untrusted_content(
                    sig_lines,
                    source="public_api",
                    label=candidate.target_subsystem,
                )
            )

        # Include up to 2 baseline test excerpts for fixture/CliRunner style only
        test_links = []
        for fpath in candidate.target_files_json or []:
            test_links.extend(repo_query.get_tests_for_file(fpath))
        seen_test_files: list[str] = []
        for lnk in test_links:
            if lnk.test_file not in seen_test_files:
                seen_test_files.append(lnk.test_file)
        if not seen_test_files:
            # fallback to any mapped test files in snapshot
            for lnk in repo_query.snapshot.test_mappings[:5]:
                if lnk.test_file not in seen_test_files:
                    seen_test_files.append(lnk.test_file)

        repo_resolved = repo_path.resolve(strict=False)
        for rel in seen_test_files[:2]:
            tf = (repo_resolved / rel.replace("\\", "/").lstrip("/")).resolve(strict=False)
            if tf.is_relative_to(repo_resolved) and tf.is_file():
                excerpt = tf.read_bytes()[:4096].decode("utf-8", errors="replace")
                blocks.append(
                    wrap_untrusted_content(
                        excerpt,
                        source=rel,
                        label="baseline_test_style",
                    )
                )
        return "\n\n".join(blocks)

    def _next_suite_version(self, db: Session, patch_id: str) -> int:
        max_ver = db.scalar(
            select(func.coalesce(func.max(TestSuite.version), 0)).where(
                TestSuite.patch_id == patch_id
            )
        )
        return int(max_ver or 0) + 1

    def _create_suite_with_retry(self, db: Session, *, patch_id: str, **kwargs: Any) -> TestSuite:
        for _ in range(5):
            version = self._next_suite_version(db, patch_id)
            try:
                with db.begin_nested():
                    return TaskRepository.create_test_suite(
                        db,
                        patch_id=patch_id,
                        version=version,
                        **kwargs,
                    )
            except IntegrityError:
                continue
        raise TestGenerationError(
            f"Unable to allocate unique TestSuite version for patch '{patch_id}' after concurrent retries."
        )

    def _check_baseline_fail_and_collect(
        self,
        *,
        repo_path: Path,
        test_rel_path: str,
        test_code: str,
        db: Session,
        job_id: str,
        snapshot_id: str,
        owner_id: str,
        verify_in_docker: bool,
        cancel_check: Optional[Callable[[], bool]],
        heartbeat_callback: Optional[Callable[[], None]],
    ) -> tuple[bool, list[str], dict[str, Any], list[str]]:
        """Write generated test into disposable baseline copy and confirm clean collection + failure."""
        errors: list[str] = []
        scope_dir = self.path_manager.get_temp_dir(
            f"testgen_base_{uuid.uuid4().hex}", create=True
        )
        work_repo = scope_dir / "repo"
        junit_rel = ".rtf_f2p_baseline_junit.xml"
        collect_rel = ".rtf_f2p_baseline_collect.txt"
        exec_summary: dict[str, Any] = {}
        collected_nodeids: list[str] = []

        try:
            import shutil

            shutil.copytree(
                repo_path,
                work_repo,
                ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache"),
            )
            target_file = self.path_manager.resolve_within(work_repo, test_rel_path)
            target_file.parent.mkdir(parents=True, exist_ok=True)
            target_file.write_text(test_code, encoding="utf-8", newline="\n")

            if not verify_in_docker:
                # AST already validated function names when Docker check skipped in unit tests
                return True, [], {"mode": "static_only"}, []

            cmd_script = (
                "mkdir -p /tmp/pybase .rtf_tmp && "
                "python -m pip install --user --no-build-isolation --no-deps --no-index -e . >/tmp/install.log 2>&1 || "
                "(cat /tmp/install.log >&2; exit 2); "
                "set +e; "
                f"pytest --basetemp=.rtf_tmp --collect-only -q {test_rel_path} > {collect_rel} 2>&1; "
                "COLLECT_RC=$?; "
                f"pytest --basetemp=.rtf_tmp -q --junitxml={junit_rel} {test_rel_path}; "
                "PYTEST_RC=$?; "
                "set -e; "
                'echo "__RTF_COLLECT_RC__=${COLLECT_RC}"; '
                'echo "__RTF_PYTEST_RC__=${PYTEST_RC}"'
            )
            run_res, copied = self.execution_runner.run_command(
                command=["/bin/sh", "-ec", cmd_script],
                workspace_src=work_repo,
                db=db,
                job_id=job_id,
                snapshot_id=snapshot_id,
                owner_id=owner_id,
                timeout_sec=self.settings.testgen_execution_timeout_sec,
                cancel_check=cancel_check,
                heartbeat_callback=heartbeat_callback,
                copy_out_relpaths=[collect_rel, junit_rel],
            )
            exec_summary = {
                "classification": run_res.classification,
                "exit_code": run_res.exit_code,
                "execution_run_id": run_res.execution_run_id,
                "stdout": run_res.stdout[-2000:],
                "stderr": run_res.stderr[-2000:],
            }
            if run_res.classification == "INFRASTRUCTURE_ERROR":
                raise TestGenerationError(
                    f"infrastructure_error: Docker unavailable during feature test verification: {run_res.error_message}"
                )
            if run_res.exit_code == 2 and "__RTF_PYTEST_RC__=" not in run_res.stdout:
                detail = (run_res.stderr or run_res.stdout or "").strip()
                errors.append(
                    f"Package installation failed on baseline: {detail[:800]}"
                )
                return False, [], exec_summary, errors

            collect_bytes = copied.get(collect_rel, b"")
            collect_stats = parse_pytest_collect_output(collect_bytes.decode("utf-8", errors="replace"))
            if collect_stats.collection_errors:
                errors.append(
                    f"Pytest collection error(s) in generated test file: {'; '.join(collect_stats.collection_errors[:5])}"
                )
                return False, [], exec_summary, errors

            collected_nodeids = [n.replace("\\", "/") for n in collect_stats.nodeids]
            if not collected_nodeids:
                errors.append(f"pytest collected 0 tests from '{test_rel_path}'.")
                return False, [], exec_summary, errors

            junit_bytes = copied.get(junit_rel, b"")
            counts = parse_pytest_junit_xml(junit_bytes.decode("utf-8", errors="replace"))
            if counts is None:
                counts = parse_pytest_summary_line(run_res.stdout)
            exec_summary["counts"] = {
                "total": counts.total_collected,
                "passed": counts.passed,
                "failed": counts.failed,
                "errors": counts.errors,
                "skipped": counts.skipped,
            }

            if counts.errors > 0 and counts.failed == 0 and counts.passed == 0:
                errors.append(
                    f"Feature test errored at setup/import on baseline ({counts.errors} error(s)); fix test imports/fixtures: {run_res.stdout[-600:]}"
                )
                return False, collected_nodeids, exec_summary, errors

            if counts.failed == 0 and counts.errors == 0:
                errors.append(
                    "Generated feature tests already passed completely on unpatched baseline; "
                    "fail-to-pass invariant requires new tests to fail before patch."
                )
                return False, collected_nodeids, exec_summary, errors

            return True, collected_nodeids, exec_summary, []
        finally:
            self.path_manager.cleanup_temp_dir(scope_dir)

    def generate_for_patch(
        self,
        *,
        db: Session,
        spec: FeatureSpecification,
        candidate: FeatureCandidate,
        patch: ReferencePatch,
        repo_query: RepoIntelligenceQuery,
        repo_path: Path,
        repo_slug: str,
        snapshot_id: str,
        base_commit: str,
        job_id: str,
        project_id: str,
        owner_id: str,
        verify_in_docker: bool = True,
        cancel_check: Optional[Callable[[], bool]] = None,
        heartbeat_callback: Optional[Callable[[], None]] = None,
    ) -> TestSuite:
        if patch.verification_status != "passed":
            raise TestGenerationError(
                f"Cannot generate feature tests for unverified ReferencePatch '{patch.id}'."
            )
        if not spec.instruction_md_artifact_id:
            raise TestGenerationError(f"Specification '{spec.id}' has no instruction_md artifact.")

        patch_id = str(patch.id)
        cand_id = str(candidate.id)
        cand_title = str(candidate.title)
        spec_instr_art_id = str(spec.instruction_md_artifact_id)
        spec_json_art_id = str(spec.spec_json_artifact_id) if spec.spec_json_artifact_id else None
        cand_outline = list(candidate.acceptance_criteria_outline_json or [])

        store = ArtifactStore.from_settings(self.settings)
        _, instr_bytes = store.retrieve_bytes(
            db,
            spec_instr_art_id,
            actor_user_id=owner_id,
            is_admin=True,
        )
        instruction_md = instr_bytes.decode("utf-8")

        criteria_payload: list[str] = cand_outline
        if spec_json_art_id:
            try:
                _, sjson = store.retrieve_bytes(
                    db,
                    spec_json_art_id,
                    actor_user_id=owner_id,
                    is_admin=True,
                )
                parsed_spec = json.loads(sjson.decode("utf-8"))
                criteria_payload = list(parsed_spec.get("acceptance_criteria") or criteria_payload)
            except Exception:
                pass

        slug_hint = re.sub(r"[^a-z0-9]+", "_", cand_title.lower()).strip("_")[:40]
        suggested_file = f"test_{slug_hint}.py" if not slug_hint.startswith("test_") else f"{slug_hint}.py"
        repo_ctx = self._build_spec_only_context(
            candidate=candidate,
            repo_query=repo_query,
            repo_path=repo_path,
        )

        tmpl = self.gateway.prompts.load("feature_test_generation", version="1.0.0")
        max_attempts = max(1, int(self.settings.testgen_max_repair_attempts))
        repair_feedback = "None (initial attempt)."
        attempt_history: list[dict[str, Any]] = []
        last_provider: Optional[str] = None
        last_model: Optional[str] = None
        last_errors: list[str] = []

        for attempt in range(1, max_attempts + 1):
            if cancel_check and cancel_check():
                raise TestGenerationError("Cancelled during feature test generation.")
            db.commit()
            if heartbeat_callback:
                heartbeat_callback()

            sys_p, user_p = tmpl.render(
                variables={
                    "repo_slug": repo_slug,
                    "commit_sha": base_commit,
                    "suggested_test_filename": suggested_file,
                    "instruction_md": instruction_md,
                    "criteria_json": json.dumps(criteria_payload, indent=2),
                    "repair_feedback": repair_feedback,
                    "repo_context": repo_ctx,
                }
            )
            llm_res = self.gateway.generate_structured(
                system_prompt=sys_p,
                user_message=user_p,
                response_model=GeneratedFeatureTestPayload,
                prompt_id=tmpl.prompt_id,
                prompt_version=tmpl.version,
                db=db,
                job_id=job_id,
                project_id=project_id,
                owner_id=owner_id,
                stage_name="feature_test_generation",
            )
            db.commit()
            last_provider = llm_res.provider
            last_model = llm_res.model
            payload: GeneratedFeatureTestPayload = llm_res.parsed  # type: ignore[assignment]

            safe_filename = _sanitize_test_filename(payload.test_file_name, slug_hint)
            if (repo_path / "tests" / safe_filename).exists():
                stem = safe_filename.removesuffix(".py")
                safe_filename = f"{stem}_{cand_id[:6]}.py"
            test_rel_path = f"tests/{safe_filename}"
            norm_code = payload.test_code.replace("\r\n", "\n").replace("\r", "\n")
            if not norm_code.endswith("\n"):
                norm_code += "\n"

            errs: list[str] = []
            if len(norm_code.encode("utf-8")) > self.settings.testgen_max_file_bytes:
                errs.append(
                    f"Generated test file exceeds testgen_max_file_bytes ({self.settings.testgen_max_file_bytes})."
                )

            ast_res = self.ast_checker.check_source(norm_code, filename=test_rel_path)
            if not ast_res.passed:
                errs.extend(
                    f"AST policy [{v.code}] line {v.line or '?'}: {v.message}"
                    for v in ast_res.violations
                )

            discovered_fns = set(ast_res.test_functions)
            if not payload.criteria_mapping:
                errs.append("criteria_mapping cannot be empty.")
            else:
                for crit, mapped_fns in payload.criteria_mapping.items():
                    valid_mapped = [fn for fn in mapped_fns if fn in discovered_fns]
                    if not valid_mapped:
                        errs.append(
                            f"Criterion '{crit}' references no valid AST-verified test_* functions."
                        )

            baseline_ok = False
            collected_nodeids: list[str] = []
            baseline_exec: dict[str, Any] = {}
            if not errs:
                baseline_ok, collected_nodeids, baseline_exec, exec_errs = self._check_baseline_fail_and_collect(
                    repo_path=repo_path,
                    test_rel_path=test_rel_path,
                    test_code=norm_code,
                    db=db,
                    job_id=job_id,
                    snapshot_id=snapshot_id,
                    owner_id=owner_id,
                    verify_in_docker=verify_in_docker,
                    cancel_check=cancel_check,
                    heartbeat_callback=heartbeat_callback,
                )
                errs.extend(exec_errs)
                if not collected_nodeids and not verify_in_docker:
                    collected_nodeids = [f"{test_rel_path}::{fn}" for fn in ast_res.test_functions]

            if not errs and baseline_ok and collected_nodeids:
                bundle = {
                    "test_files": {test_rel_path: norm_code},
                    "test_functions": ast_res.test_functions,
                    "rationale": payload.rationale,
                    "attempt_history": attempt_history,
                }
                bundle_bytes = json.dumps(bundle, indent=2).encode("utf-8")
                suite_sha = hashlib.sha256(norm_code.encode("utf-8")).hexdigest()
                art = store.store_bytes(
                    db,
                    owner_id=owner_id,
                    artifact_type="test_suite",
                    logical_name=f"feature_tests_{cand_id}.json",
                    data=bundle_bytes,
                    media_type="application/json",
                    project_id=project_id,
                    job_id=job_id,
                )
                return self._create_suite_with_retry(
                    db,
                    patch_id=patch_id,
                    fail_to_pass_json=collected_nodeids,
                    pass_to_pass_json=[],
                    test_files_artifact_id=str(art.id),
                    test_suite_sha256=suite_sha,
                    offline_policy_passed=True,
                    differential_status="pending",
                    criteria_mapping_json=payload.criteria_mapping,
                    baseline_execution_json=baseline_exec,
                    selection_report_json={"attempt_history": attempt_history},
                    provider=last_provider,
                    model=last_model,
                )

            last_errors = errs
            failed_art = store.store_bytes(
                db,
                owner_id=owner_id,
                artifact_type="validation_log",
                logical_name=f"failed_testgen_{cand_id}_attempt_{attempt}.py",
                data=norm_code.encode("utf-8"),
                media_type="text/plain; charset=utf-8",
                project_id=project_id,
                job_id=job_id,
            )
            attempt_history.append(
                {
                    "attempt": attempt,
                    "failed_test_artifact_id": str(failed_art.id),
                    "errors": errs,
                }
            )
            repair_feedback = (
                f"Attempt {attempt} failed verification:\n"
                + "\n".join(f"- {e}" for e in errs[:10])
            )

        raise TestGenerationError(
            f"Feature test generation failed after {max_attempts} attempt(s) for "
            f"'{cand_title}': {'; '.join(last_errors[:3])}"
        )

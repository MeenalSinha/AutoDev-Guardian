"""Strict classification and kill-rate computation for Phase 15 mutation executions."""
from __future__ import annotations

from typing import Optional

from services.baseline_service import parse_pytest_junit_xml, parse_pytest_summary_line
from services.execution_runner import ContainerExecutionResult
from services.quality.schemas import MutantExecutionRecord, MutantSpec


def classify_mutant_execution(
    *,
    mutant: MutantSpec,
    run_res: ContainerExecutionResult,
    junit_bytes: bytes,
    mutant_artifact_id: Optional[str] = None,
) -> MutantExecutionRecord:
    """Classify one Docker mutant test run into the strict 7-state taxonomy."""
    if not mutant.syntax_valid:
        return MutantExecutionRecord(
            mutant_id=mutant.mutant_id,
            operator_id=mutant.operator_id,
            file_path=mutant.file_path,
            symbol_name=mutant.symbol_name,
            line_number=mutant.line_number,
            classification="INVALID",
            duration_sec=run_res.duration_sec,
            execution_run_id=run_res.execution_run_id,
            mutant_artifact_id=mutant_artifact_id,
            exit_code=run_res.exit_code,
            failure_evidence=mutant.equivalent_evidence or "Mutant failed syntax check.",
            original_snippet=mutant.original_snippet,
            mutated_snippet=mutant.mutated_snippet,
        )

    if mutant.equivalent_evidence:
        return MutantExecutionRecord(
            mutant_id=mutant.mutant_id,
            operator_id=mutant.operator_id,
            file_path=mutant.file_path,
            symbol_name=mutant.symbol_name,
            line_number=mutant.line_number,
            classification="EQUIVALENT",
            duration_sec=run_res.duration_sec,
            execution_run_id=run_res.execution_run_id,
            mutant_artifact_id=mutant_artifact_id,
            exit_code=run_res.exit_code,
            failure_evidence=mutant.equivalent_evidence,
            original_snippet=mutant.original_snippet,
            mutated_snippet=mutant.mutated_snippet,
        )

    # Infrastructure errors, daemon failures, cancellation -> NEVER counted as killed
    if run_res.classification in ("INFRASTRUCTURE_ERROR", "BLOCKED", "CANCELLED"):
        return MutantExecutionRecord(
            mutant_id=mutant.mutant_id,
            operator_id=mutant.operator_id,
            file_path=mutant.file_path,
            symbol_name=mutant.symbol_name,
            line_number=mutant.line_number,
            classification="INFRASTRUCTURE_ERROR",
            duration_sec=run_res.duration_sec,
            execution_run_id=run_res.execution_run_id,
            mutant_artifact_id=mutant_artifact_id,
            exit_code=run_res.exit_code,
            failure_evidence=run_res.error_message or run_res.classification,
            original_snippet=mutant.original_snippet,
            mutated_snippet=mutant.mutated_snippet,
        )

    if run_res.classification == "TIMED_OUT":
        return MutantExecutionRecord(
            mutant_id=mutant.mutant_id,
            operator_id=mutant.operator_id,
            file_path=mutant.file_path,
            symbol_name=mutant.symbol_name,
            line_number=mutant.line_number,
            classification="TIMED_OUT",
            duration_sec=run_res.duration_sec,
            execution_run_id=run_res.execution_run_id,
            mutant_artifact_id=mutant_artifact_id,
            exit_code=run_res.exit_code,
            failure_evidence=run_res.error_message or "Mutant test run exceeded timeout.",
            original_snippet=mutant.original_snippet,
            mutated_snippet=mutant.mutated_snippet,
        )

    # Check container exit code marker emitted by test wrapper
    stdout_lines = set(run_res.stdout.splitlines())
    if "__RTF_MUTANT_INSTALL_FAILED__=1" in stdout_lines:
        evidence = (run_res.stderr or run_res.stdout or "Package editable install failed.")[-600:]
        return MutantExecutionRecord(
            mutant_id=mutant.mutant_id,
            operator_id=mutant.operator_id,
            file_path=mutant.file_path,
            symbol_name=mutant.symbol_name,
            line_number=mutant.line_number,
            classification="INVALID",
            duration_sec=run_res.duration_sec,
            execution_run_id=run_res.execution_run_id,
            mutant_artifact_id=mutant_artifact_id,
            exit_code=2,
            failure_evidence=evidence,
            original_snippet=mutant.original_snippet,
            mutated_snippet=mutant.mutated_snippet,
        )

    xml_text = junit_bytes.decode("utf-8", errors="replace").strip()
    counts = parse_pytest_junit_xml(xml_text) if xml_text else None
    if counts is None and run_res.classification == "SUCCESS":
        counts = parse_pytest_summary_line(run_res.stdout)

    rc_marker = None
    for line in run_res.stdout.splitlines():
        if line.startswith("__RTF_MUTANT_RC__="):
            try:
                rc_marker = int(line.split("=", 1)[1].strip())
            except ValueError:
                rc_marker = None

    if run_res.classification != "SUCCESS" or counts is None or counts.total_collected == 0:
        # Install/harness error (rc=2 from pip install -e .) is INVALID or INFRASTRUCTURE_ERROR
        cls_name = "INVALID" if rc_marker == 2 else "UNRESOLVED"
        evidence = (run_res.stderr or run_res.stdout or run_res.error_message or "")[-600:]
        return MutantExecutionRecord(
            mutant_id=mutant.mutant_id,
            operator_id=mutant.operator_id,
            file_path=mutant.file_path,
            symbol_name=mutant.symbol_name,
            line_number=mutant.line_number,
            classification=cls_name,
            duration_sec=run_res.duration_sec,
            execution_run_id=run_res.execution_run_id,
            mutant_artifact_id=mutant_artifact_id,
            exit_code=rc_marker if rc_marker is not None else run_res.exit_code,
            failure_evidence=evidence or f"Inconclusive run ({run_res.classification})",
            original_snippet=mutant.original_snippet,
            mutated_snippet=mutant.mutated_snippet,
        )

    # Collection / import error during pytest collection with 0 assertions failed
    if counts.errors > 0 and counts.failed == 0 and counts.passed == 0:
        return MutantExecutionRecord(
            mutant_id=mutant.mutant_id,
            operator_id=mutant.operator_id,
            file_path=mutant.file_path,
            symbol_name=mutant.symbol_name,
            line_number=mutant.line_number,
            classification="INVALID",
            duration_sec=run_res.duration_sec,
            execution_run_id=run_res.execution_run_id,
            mutant_artifact_id=mutant_artifact_id,
            exit_code=rc_marker if rc_marker is not None else 2,
            tests_total=counts.total_collected,
            tests_passed=counts.passed,
            tests_failed=counts.failed,
            tests_errors=counts.errors,
            failure_evidence=run_res.stdout[-600:],
            original_snippet=mutant.original_snippet,
            mutated_snippet=mutant.mutated_snippet,
        )

    if counts.failed > 0 or counts.errors > 0:
        return MutantExecutionRecord(
            mutant_id=mutant.mutant_id,
            operator_id=mutant.operator_id,
            file_path=mutant.file_path,
            symbol_name=mutant.symbol_name,
            line_number=mutant.line_number,
            classification="KILLED",
            duration_sec=run_res.duration_sec,
            execution_run_id=run_res.execution_run_id,
            mutant_artifact_id=mutant_artifact_id,
            exit_code=rc_marker if rc_marker is not None else 1,
            tests_total=counts.total_collected,
            tests_passed=counts.passed,
            tests_failed=counts.failed,
            tests_errors=counts.errors,
            failure_evidence=(
                f"Feature tests detected mutant behavior change "
                f"({counts.failed} failed, {counts.errors} errors of {counts.total_collected} tests)."
            ),
            original_snippet=mutant.original_snippet,
            mutated_snippet=mutant.mutated_snippet,
        )

    return MutantExecutionRecord(
        mutant_id=mutant.mutant_id,
        operator_id=mutant.operator_id,
        file_path=mutant.file_path,
        symbol_name=mutant.symbol_name,
        line_number=mutant.line_number,
        classification="SURVIVED",
        duration_sec=run_res.duration_sec,
        execution_run_id=run_res.execution_run_id,
        mutant_artifact_id=mutant_artifact_id,
        exit_code=rc_marker if rc_marker is not None else 0,
        tests_total=counts.total_collected,
        tests_passed=counts.passed,
        tests_failed=0,
        tests_errors=0,
        failure_evidence=(
            f"All {counts.passed} feature tests passed despite {mutant.operator_id} mutation "
            f"at {mutant.file_path}:{mutant.line_number} ({mutant.symbol_name})."
        ),
        original_snippet=mutant.original_snippet,
        mutated_snippet=mutant.mutated_snippet,
    )


def compute_mutation_kill_rate(records: list[MutantExecutionRecord]) -> Optional[float]:
    """Return KILLED / (KILLED + SURVIVED), or None when valid denominator is zero."""
    killed = sum(1 for r in records if r.classification == "KILLED")
    survived = sum(1 for r in records if r.classification == "SURVIVED")
    denom = killed + survived
    if denom == 0:
        return None
    return round(killed / denom, 6)

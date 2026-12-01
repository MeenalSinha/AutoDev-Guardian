"""
Baseline Verification Service (Phase 5 + Phase 6 Execution Integration).

Security Contract:
- Untrusted repository dependency installs and tests MUST NEVER execute directly
  on the host OS.
- When no isolated Docker `ExecutionRunner` is configured or available, baseline
  verification fails closed with explicit status `blocked` and classification
  `INFRASTRUCTURE_ERROR` rather than fabricating results or falling back to host
  `subprocess`.
- Collected pytest counts and node IDs are parsed deterministically from actual
  container execution outputs (`pytest --collect-only` and JUnit XML reports).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any, Callable, Optional, Protocol
import xml.etree.ElementTree as StdET

from defusedxml import ElementTree as DefusedET
from sqlalchemy.orm import Session

from core.artifacts import ArtifactStore
from core.config import Settings, get_settings
from core.models import BaselineVerification
from core.repo_allowlist import AllowedRepositoryConfig
from core.repositories import BaselineRepository


class BaselineExecutionBlockedError(RuntimeError):
    """Raised when isolated container execution is unavailable for baseline verification."""


class ContainerExecutorProtocol(Protocol):
    """Protocol satisfied by Phase 6 `ExecutionRunner`."""

    def execute_baseline(
        self,
        *,
        db: Session,
        repo_path: Path,
        allowed_cfg: AllowedRepositoryConfig,
        install_cmd: str,
        test_cmd: str,
        job_id: Optional[str] = None,
        snapshot_id: Optional[str] = None,
        owner_id: Optional[str] = None,
        heartbeat_callback: Optional[Callable[[], None]] = None,
    ) -> dict[str, Any]:
        ...


@dataclass(frozen=True)
class PytestCollectionStats:
    nodeids: list[str]
    deselected: int
    collection_errors: list[str]


@dataclass(frozen=True)
class PytestSummaryCounts:
    total_collected: int
    passed: int
    failed: int
    skipped: int
    xfailed: int
    errors: int
    deselected: int
    duration_sec: float


@dataclass
class BaselineRunOutcome:
    status: str  # "passed" | "failed" | "blocked"
    install_cmd: str
    test_cmd: str
    counts: PytestSummaryCounts
    collected_nodeids: list[str] = field(default_factory=list)
    failure_classification: Optional[str] = None
    failure_details: Optional[str] = None
    environment: dict[str, Any] = field(default_factory=dict)
    stdout_log: str = ""
    stderr_log: str = ""
    junit_xml: str = ""
    verification_record: Optional[BaselineVerification] = None
    nodeids_artifact_id: Optional[str] = None
    report_artifact_id: Optional[str] = None
    execution_run_id: Optional[str] = None


_PYTEST_NODEID_LINE_RE = re.compile(r"^([^\s:]+\.py::\S.*)\s*$")
_DESELECTED_RE = re.compile(r"(\d+)\s+deselected", re.IGNORECASE)
_COUNT_RE = re.compile(
    r"(\d+)\s+(passed|failed|skipped|xfailed|xpassed|error|errors|deselected)\b",
    re.IGNORECASE,
)


def parse_pytest_collect_output(stdout: str) -> PytestCollectionStats:
    """Parse `pytest --collect-only -q` output into exact node IDs and deselected count."""
    nodeids: list[str] = []
    errors: list[str] = []
    deselected = 0

    for raw_line in (stdout or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        des_match = _DESELECTED_RE.search(line)
        if des_match:
            deselected = int(des_match.group(1))
        if _PYTEST_NODEID_LINE_RE.match(line):
            nodeids.append(line)
        elif line.startswith(("ERROR ", "E   ")):
            errors.append(line)

    # Preserve order while deduplicating cleanly
    deduped = list(dict.fromkeys(nodeids))
    return PytestCollectionStats(
        nodeids=deduped,
        deselected=deselected,
        collection_errors=errors,
    )


def parse_pytest_junit_xml(xml_text: str) -> Optional[PytestSummaryCounts]:
    """Parse untrusted pytest JUnit XML safely with `defusedxml` against XXE/entity expansion."""
    raw = (xml_text or "").strip()
    if not raw:
        return None
    try:
        root = DefusedET.fromstring(raw)
    except (DefusedET.ParseError, StdET.ParseError, Exception):
        return None

    suites = [root] if root.tag == "testsuite" else list(root.findall(".//testsuite"))
    if not suites:
        return None

    tests_total = 0
    failures = 0
    errors = 0
    skipped_or_xfail = 0
    xfailed = 0
    duration = 0.0

    for suite in suites:
        tests_total += int(suite.attrib.get("tests", 0) or 0)
        failures += int(suite.attrib.get("failures", 0) or 0)
        errors += int(suite.attrib.get("errors", 0) or 0)
        skipped_or_xfail += int(suite.attrib.get("skipped", 0) or 0)
        try:
            duration += float(suite.attrib.get("time", 0.0) or 0.0)
        except ValueError:
            pass

        for case in suite.findall(".//testcase"):
            skip_el = case.find("skipped")
            if skip_el is not None:
                skip_type = (skip_el.attrib.get("type", "") or "").lower()
                if "xfail" in skip_type:
                    xfailed += 1

    skipped = max(0, skipped_or_xfail - xfailed)
    passed = max(0, tests_total - failures - errors - skipped_or_xfail)
    return PytestSummaryCounts(
        total_collected=tests_total,
        passed=passed,
        failed=failures,
        skipped=skipped,
        xfailed=xfailed,
        errors=errors,
        deselected=0,
        duration_sec=round(duration, 3),
    )


def parse_pytest_summary_line(stdout: str, *, fallback_duration: float = 0.0) -> PytestSummaryCounts:
    """Fallback summary parser from pytest stdout footer line."""
    counts = {
        "passed": 0,
        "failed": 0,
        "skipped": 0,
        "xfailed": 0,
        "error": 0,
        "deselected": 0,
    }
    for line in reversed((stdout or "").splitlines()):
        matches = _COUNT_RE.findall(line)
        if matches:
            for num_s, kind in matches:
                key = kind.lower()
                if key == "errors":
                    key = "error"
                elif key == "xpassed":
                    key = "passed"
                if key in counts:
                    counts[key] += int(num_s)
            break

    total = counts["passed"] + counts["failed"] + counts["skipped"] + counts["xfailed"] + counts["error"]
    return PytestSummaryCounts(
        total_collected=total,
        passed=counts["passed"],
        failed=counts["failed"],
        skipped=counts["skipped"],
        xfailed=counts["xfailed"],
        errors=counts["error"],
        deselected=counts["deselected"],
        duration_sec=round(fallback_duration, 3),
    )


def build_baseline_results_payload(
    *,
    repo_slug: str,
    git_ref: str,
    commit_sha: str,
    tag_object_sha: Optional[str],
    package_version: Optional[str],
    outcome: BaselineRunOutcome,
) -> dict[str, Any]:
    """Build reproducible `BASELINE_TEST_RESULTS.json` structure from observed run output."""
    return {
        "repository": repo_slug,
        "git_ref": git_ref,
        "commit_sha": commit_sha,
        "tag_object_sha": tag_object_sha,
        "package_version": package_version,
        "status": outcome.status,
        "install_cmd": outcome.install_cmd,
        "test_cmd": outcome.test_cmd,
        "counts": {
            "total_collected": outcome.counts.total_collected,
            "passed": outcome.counts.passed,
            "failed": outcome.counts.failed,
            "skipped": outcome.counts.skipped,
            "xfailed": outcome.counts.xfailed,
            "errors": outcome.counts.errors,
            "deselected": outcome.counts.deselected,
        },
        "duration_sec": outcome.counts.duration_sec,
        "failure_classification": outcome.failure_classification,
        "failure_details": outcome.failure_details,
        "collected_nodeid_count": len(outcome.collected_nodeids),
        "execution_run_id": outcome.execution_run_id,
        "artifacts": {
            "nodeids_artifact_id": outcome.nodeids_artifact_id,
            "report_artifact_id": outcome.report_artifact_id,
        },
        "environment": outcome.environment,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


class BaselineRunner:
    """
    Executes repository baseline install & test suite exclusively inside an isolated
    Docker `ExecutionRunner` container and persists `BaselineVerification` + artifacts.
    """

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        execution_runner: Optional[ContainerExecutorProtocol] = None,
        artifact_store: Optional[ArtifactStore] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.execution_runner = execution_runner
        self.artifact_store = artifact_store or ArtifactStore.from_settings(self.settings)

    def verify_baseline(
        self,
        db: Session,
        *,
        snapshot_id: str,
        repo_path: Path,
        allowed_cfg: AllowedRepositoryConfig,
        git_ref: str,
        commit_sha: str,
        owner_id: str,
        project_id: Optional[str] = None,
        job_id: Optional[str] = None,
        tag_object_sha: Optional[str] = None,
        package_version: Optional[str] = None,
        heartbeat_callback: Optional[Callable[[], None]] = None,
    ) -> BaselineRunOutcome:
        """
        Run baseline verification inside the configured isolated Docker container.
        Never falls back to running untrusted repository code on the host.
        """
        install_cmd = allowed_cfg.install_command
        test_cmd = allowed_cfg.test_command

        if self.execution_runner is None:
            details = (
                "Baseline execution blocked: isolated Docker ExecutionRunner (Phase 6) is "
                "not configured. Host execution of untrusted repository commands is prohibited."
            )
            record = BaselineRepository.record(
                db,
                snapshot_id=snapshot_id,
                status="blocked",
                install_cmd=install_cmd,
                test_cmd=test_cmd,
                failure_classification="INFRASTRUCTURE_ERROR",
                failure_details=details,
                environment_json={"execution_mode": "blocked_no_container_runner"},
            )
            return BaselineRunOutcome(
                status="blocked",
                install_cmd=install_cmd,
                test_cmd=test_cmd,
                counts=PytestSummaryCounts(0, 0, 0, 0, 0, 0, 0, 0.0),
                failure_classification="INFRASTRUCTURE_ERROR",
                failure_details=details,
                environment={"execution_mode": "blocked_no_container_runner"},
                verification_record=record,
            )

        raw_result = self.execution_runner.execute_baseline(
            db=db,
            repo_path=repo_path,
            allowed_cfg=allowed_cfg,
            install_cmd=install_cmd,
            test_cmd=test_cmd,
            job_id=job_id,
            snapshot_id=snapshot_id,
            owner_id=owner_id,
            heartbeat_callback=heartbeat_callback,
        )

        classification = raw_result.get("classification", "FAILED")
        stdout = str(raw_result.get("stdout", ""))
        stderr = str(raw_result.get("stderr", ""))
        collect_stdout = str(raw_result.get("collect_stdout", ""))
        junit_xml = str(raw_result.get("junit_xml", ""))
        duration_sec = float(raw_result.get("duration_sec", 0.0) or 0.0)
        environment = dict(raw_result.get("environment") or {})
        execution_run_id = raw_result.get("execution_run_id")

        collect_stats = parse_pytest_collect_output(collect_stdout or stdout)
        xml_counts = parse_pytest_junit_xml(junit_xml)
        summary_counts = parse_pytest_summary_line(stdout, fallback_duration=duration_sec)
        if xml_counts is not None:
            counts = PytestSummaryCounts(
                total_collected=xml_counts.total_collected,
                passed=xml_counts.passed,
                failed=xml_counts.failed,
                skipped=xml_counts.skipped,
                xfailed=xml_counts.xfailed,
                errors=xml_counts.errors,
                deselected=max(xml_counts.deselected, summary_counts.deselected, collect_stats.deselected),
                duration_sec=xml_counts.duration_sec,
            )
        else:
            counts = summary_counts

        collection_incomplete = (
            bool(collect_stats.collection_errors)
            or not collect_stats.nodeids
            or xml_counts is None
            or counts.total_collected <= 0
        )

        if (
            classification == "SUCCESS"
            and not collection_incomplete
            and counts.failed == 0
            and counts.errors == 0
        ):
            status = "passed"
            failure_classification = None
            failure_details = None
        elif classification in ("BLOCKED", "INFRASTRUCTURE_ERROR"):
            status = "blocked"
            failure_classification = classification
            failure_details = str(raw_result.get("error_message") or stderr or "Execution blocked")
        else:
            status = "failed"
            failure_classification = classification if classification != "SUCCESS" else "FAILED"
            if collection_incomplete and classification == "SUCCESS":
                base_err = (
                    "Baseline test collection or JUnit report incomplete: "
                    f"nodeids={len(collect_stats.nodeids)}, "
                    f"collection_errors={len(collect_stats.collection_errors)}, "
                    f"xml_present={xml_counts is not None}, total_collected={counts.total_collected}."
                )
            else:
                base_err = (
                    raw_result.get("error_message")
                    or f"Baseline tests failed (failed={counts.failed}, errors={counts.errors})."
                )
            stderr_tail = (stderr or stdout or "").strip()[-1200:]
            failure_details = f"{base_err} | output_tail={stderr_tail}" if stderr_tail else str(base_err)

        slug_safe = allowed_cfg.slug.replace("/", "_")
        nodeids_artifact_id: Optional[str] = None
        report_artifact_id: Optional[str] = None

        if collect_stats.nodeids:
            nodeids_bytes = ("\n".join(collect_stats.nodeids) + "\n").encode("utf-8")
            nodeids_art = self.artifact_store.store_bytes(
                db,
                data=nodeids_bytes,
                logical_name=f"{slug_safe}_{commit_sha[:12]}_nodeids.txt",
                artifact_type="validation_log",
                owner_id=owner_id,
                media_type="text/plain",
                project_id=project_id,
                job_id=job_id,
            )
            nodeids_artifact_id = nodeids_art.id

        outcome = BaselineRunOutcome(
            status=status,
            install_cmd=install_cmd,
            test_cmd=test_cmd,
            counts=counts,
            collected_nodeids=collect_stats.nodeids,
            failure_classification=failure_classification,
            failure_details=failure_details,
            environment=environment,
            stdout_log=stdout,
            stderr_log=stderr,
            junit_xml=junit_xml,
            nodeids_artifact_id=nodeids_artifact_id,
            execution_run_id=execution_run_id,
        )

        report_payload = build_baseline_results_payload(
            repo_slug=allowed_cfg.slug,
            git_ref=git_ref,
            commit_sha=commit_sha,
            tag_object_sha=tag_object_sha,
            package_version=package_version,
            outcome=outcome,
        )
        report_art = self.artifact_store.store_bytes(
            db,
            data=json.dumps(report_payload, indent=2).encode("utf-8"),
            logical_name=f"{slug_safe}_{commit_sha[:12]}_baseline_report.json",
            artifact_type="validation_log",
            owner_id=owner_id,
            media_type="application/json",
            project_id=project_id,
            job_id=job_id,
        )
        outcome.report_artifact_id = report_art.id

        record = BaselineRepository.record(
            db,
            snapshot_id=snapshot_id,
            status=status,
            install_cmd=install_cmd,
            test_cmd=test_cmd,
            total_collected=counts.total_collected,
            passed=counts.passed,
            failed=counts.failed,
            skipped=counts.skipped,
            xfailed=counts.xfailed,
            deselected=counts.deselected or collect_stats.deselected,
            duration_sec=counts.duration_sec,
            nodeids_artifact_id=nodeids_artifact_id,
            report_artifact_id=report_art.id,
            failure_classification=failure_classification,
            failure_details=failure_details,
            environment_json=environment,
        )
        outcome.verification_record = record
        return outcome

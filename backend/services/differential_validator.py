"""Differential Validator & Harbor `tests/test.sh` Reward Script Generator (Phase 12)."""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from sqlalchemy.orm import Session

from core.config import Settings, get_settings
from core.path_manager import PathManager
from services.baseline_service import parse_pytest_junit_xml, parse_pytest_summary_line
from services.execution_runner import ExecutionRunner


class DifferentialValidationError(RuntimeError):
    """Raised when fail-to-pass or pass-to-pass differential validation fails."""


@dataclass
class DifferentialRunMetrics:
    status: str
    passed: int
    failed: int
    errors: int
    skipped: int
    total: int
    execution_run_id: Optional[str] = None
    reward_computed: Optional[float] = 0.0
    raw_summary: dict[str, Any] = field(default_factory=dict)


@dataclass
class DifferentialValidationResult:
    passed: bool
    baseline_f2p: DifferentialRunMetrics
    baseline_p2p: DifferentialRunMetrics
    patched_f2p: DifferentialRunMetrics
    patched_p2p: DifferentialRunMetrics
    nop_reward: Optional[float]
    oracle_reward: Optional[float]
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "validation_mode": {
                "baseline": "NOP_EQUIVALENT",
                "patched": "ORACLE_EQUIVALENT",
            },
            "nop_reward": self.nop_reward,
            "oracle_reward": self.oracle_reward,
            "nop_equivalent_reward": self.nop_reward,
            "oracle_equivalent_reward": self.oracle_reward,
            "errors": list(self.errors),
            "baseline": {
                "label": "NOP_EQUIVALENT",
                "fail_to_pass": self.baseline_f2p.__dict__,
                "pass_to_pass": self.baseline_p2p.__dict__,
            },
            "patched": {
                "label": "ORACLE_EQUIVALENT",
                "fail_to_pass": self.patched_f2p.__dict__,
                "pass_to_pass": self.patched_p2p.__dict__,
            },
        }


def _rewrite_feature_nodeid_for_container(nodeid: str, feature_test_filenames: set[str]) -> str:
    """Map repo-relative `tests/test_feat.py::fn` to Harbor mounted `/tests/test_feat.py::fn`."""
    parts = nodeid.split("::", 1)
    file_part = parts[0].replace("\\", "/").lstrip("/")
    base_name = Path(file_part).name
    if base_name in feature_test_filenames:
        remapped = f"/tests/{base_name}"
        return f"{remapped}::{parts[1]}" if len(parts) == 2 else remapped
    return nodeid


def render_harbor_test_sh(
    *,
    fail_to_pass: list[str],
    pass_to_pass: list[str],
    feature_test_files: list[str],
) -> str:
    """
    Generate Harbor 0.25.0-compliant offline LF `tests/test.sh` computing exact reward.
    No pip/network commands are emitted; writes numeric JSON to `/logs/verifier/reward.json`
    and scalar 1/0 to `/logs/verifier/reward.txt`.
    """
    feat_names = {Path(p.replace("\\", "/")).name for p in feature_test_files}
    f2p_targets = [
        _rewrite_feature_nodeid_for_container(n, feat_names) for n in fail_to_pass
    ]
    p2p_targets = list(pass_to_pass)

    f2p_args = " ".join(shlex.quote(t) for t in f2p_targets)
    p2p_args = " ".join(shlex.quote(t) for t in p2p_targets)

    lines = [
        "#!/usr/bin/env bash",
        "set -uo pipefail",
        "",
        "mkdir -p /logs/verifier",
        'export PYTHONPATH="/workspace/src:/workspace:${PYTHONPATH:-}"',
        "export PYTHONDONTWRITEBYTECODE=1",
        "",
        "F2P_RC=0",
        "P2P_RC=0",
        "rm -f /tmp/rtf_f2p.xml /tmp/rtf_p2p.xml /logs/verifier/reward.txt",
        "",
        "set +e",
    ]
    if f2p_targets:
        lines.append(f"pytest -q --basetemp=/tmp/rtf_f2p --junitxml=/tmp/rtf_f2p.xml {f2p_args}")
        lines.append("F2P_RC=$?")
    else:
        lines.append("F2P_RC=2")

    if p2p_targets:
        lines.append(f"pytest -q --basetemp=/tmp/rtf_p2p --junitxml=/tmp/rtf_p2p.xml {p2p_args}")
        lines.append("P2P_RC=$?")

    has_p2p = "1" if p2p_targets else "0"
    lines.extend(
        [
            "set -e",
            "",
            f'F2P_RC="${{F2P_RC}}" P2P_RC="${{P2P_RC}}" HAS_P2P="{has_p2p}" python - <<\'PY\'',
            "import json, os, xml.etree.ElementTree as ET",
            "from pathlib import Path",
            "f2p_rc = int(os.environ['F2P_RC'])",
            "p2p_rc = int(os.environ['P2P_RC'])",
            "has_p2p = os.environ['HAS_P2P'] == '1'",
            "def _parse(path):",
            "    p = Path(path)",
            "    if not p.is_file():",
            "        return None",
            "    try:",
            "        root = ET.fromstring(p.read_text(encoding='utf-8', errors='replace'))",
            "    except ET.ParseError:",
            "        return None",
            "    suites = [root] if root.tag == 'testsuite' else root.findall('.//testsuite')",
            "    if not suites:",
            "        return None",
            "    total = sum(int(s.attrib.get('tests', 0)) for s in suites)",
            "    failed = sum(int(s.attrib.get('failures', 0)) for s in suites)",
            "    errors = sum(int(s.attrib.get('errors', 0)) for s in suites)",
            "    skipped = sum(int(s.attrib.get('skipped', 0)) for s in suites)",
            "    passed = max(0, total - failed - errors - skipped)",
            "    return total, passed, failed, errors",
            "f2p = _parse('/tmp/rtf_f2p.xml')",
            "p2p = _parse('/tmp/rtf_p2p.xml') if has_p2p else (0, 0, 0, 0)",
            "crashed = (",
            "    f2p_rc >= 2 or (has_p2p and p2p_rc >= 2) or f2p is None or p2p is None",
            "    or f2p[0] == 0 or (has_p2p and p2p[0] == 0)",
            "    or (f2p[3] > 0 and f2p[1] == 0 and f2p[2] == 0)",
            ")",
            "if crashed:",
            "    reward = None",
            "elif has_p2p and (p2p[2] > 0 or p2p[3] > 0):",
            "    reward = 0.0",
            "else:",
            "    reward = round(f2p[1] / f2p[0], 6)",
            "if reward is not None:",
            "    Path('/logs/verifier/reward.txt').write_text(f'{reward}\\n', encoding='utf-8')",
            "Path('/logs/verifier/reward.json').write_text(json.dumps({'reward': reward}) + '\\n', encoding='utf-8')",
            "Path('/logs/verifier/verifier_details.json').write_text(",
            "    json.dumps({'reward': reward, 'f2p_exit_code': f2p_rc, 'p2p_exit_code': p2p_rc, 'crashed': crashed}) + '\\n',",
            "    encoding='utf-8',",
            ")",
            "PY",
            "exit 0",
            "",
        ]
    )
    return "\n".join(lines)


def validate_harbor_test_sh(test_sh_text: str) -> list[str]:
    errors: list[str] = []
    if "\r" in test_sh_text:
        errors.append("tests/test.sh contains CR/CRLF characters; LF-only is required.")
    if not test_sh_text.startswith("#!/usr/bin/env bash\n"):
        errors.append("tests/test.sh must begin with '#!/usr/bin/env bash'.")
    if "/logs/verifier/reward.txt" not in test_sh_text or "/logs/verifier/reward.json" not in test_sh_text:
        errors.append("tests/test.sh must write both /logs/verifier/reward.txt and /logs/verifier/reward.json.")
    for forbidden in ("pip install", "curl ", "wget ", "git clone"):
        if forbidden in test_sh_text:
            errors.append(f"tests/test.sh contains forbidden runtime install/download command '{forbidden.strip()}'.")
    return errors


class DifferentialValidator:
    """Verifies NOP (baseline: F2P fail & P2P pass) vs ORACLE (patched: F2P pass & P2P pass) in Docker."""

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        execution_runner: Optional[ExecutionRunner] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.execution_runner = execution_runner or ExecutionRunner(settings=self.settings)
        self.path_manager = PathManager.from_settings(self.settings)

    @staticmethod
    def _git(args: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        return subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            shell=False,
            check=False,
        )

    def _run_subset_in_docker(
        self,
        *,
        workspace_dir: Path,
        nodeids: list[str],
        junit_name: str,
        db: Optional[Session],
        job_id: Optional[str],
        snapshot_id: Optional[str],
        owner_id: Optional[str],
        cancel_check: Optional[Callable[[], bool]],
        heartbeat_callback: Optional[Callable[[], None]],
    ) -> DifferentialRunMetrics:
        if not nodeids:
            return DifferentialRunMetrics(
                status="skipped",
                passed=0,
                failed=0,
                errors=0,
                skipped=0,
                total=0,
                reward_computed=1,
            )
        quoted_nodes = " ".join(shlex.quote(n) for n in nodeids)
        script = (
            "mkdir -p /tmp/pybase .rtf_tmp && "
            "python -m pip install --user --no-build-isolation --no-deps --no-index -e . >/tmp/install.log 2>&1 || "
            "(cat /tmp/install.log >&2; exit 2); "
            "set +e; "
            f"pytest --basetemp=.rtf_tmp -q --junitxml={shlex.quote(junit_name)} {quoted_nodes}; "
            "RC=$?; "
            "set -e; "
            "echo \"__RTF_SUBSET_RC__=${RC}\"; "
            "exit 0"
        )
        run_res, copied = self.execution_runner.run_command(
            command=["/bin/sh", "-ec", script],
            workspace_src=workspace_dir,
            db=db,
            job_id=job_id,
            snapshot_id=snapshot_id,
            owner_id=owner_id,
            timeout_sec=self.settings.regression_timeout_sec,
            cancel_check=cancel_check,
            heartbeat_callback=heartbeat_callback,
            copy_out_relpaths=[junit_name],
        )
        if run_res.classification == "INFRASTRUCTURE_ERROR":
            raise DifferentialValidationError(
                f"infrastructure_error: Docker execution error during differential validation: {run_res.error_message}"
            )
        xml_bytes = copied.get(junit_name, b"")
        counts = parse_pytest_junit_xml(xml_bytes.decode("utf-8", errors="replace"))
        if counts is None and run_res.classification == "SUCCESS":
            counts = parse_pytest_summary_line(run_res.stdout)
        if (
            counts is None
            or run_res.classification != "SUCCESS"
            or counts.total_collected == 0
            or (counts.errors > 0 and counts.passed == 0 and counts.failed == 0)
        ):
            return DifferentialRunMetrics(
                status="crashed",
                passed=counts.passed if counts else 0,
                failed=counts.failed if counts else 0,
                errors=counts.errors if counts else 1,
                skipped=counts.skipped if counts else 0,
                total=counts.total_collected if counts else 0,
                execution_run_id=run_res.execution_run_id,
                reward_computed=None,
                raw_summary={
                    "classification": run_res.classification,
                    "stdout": run_res.stdout[-1500:],
                    "stderr": run_res.stderr[-1500:],
                },
            )
        passed_all = counts.failed == 0 and counts.errors == 0 and counts.total_collected > 0
        return DifferentialRunMetrics(
            status="passed" if passed_all else "failed",
            passed=counts.passed,
            failed=counts.failed,
            errors=counts.errors,
            skipped=counts.skipped,
            total=counts.total_collected,
            execution_run_id=run_res.execution_run_id,
            reward_computed=round(counts.passed / counts.total_collected, 6),
            raw_summary={
                "classification": run_res.classification,
                "stdout": run_res.stdout[-1500:],
                "stderr": run_res.stderr[-1500:],
            },
        )

    def validate_differential(
        self,
        *,
        repo_path: Path,
        base_commit: str,
        diff_text: str,
        test_files: dict[str, str],
        fail_to_pass: list[str],
        pass_to_pass: list[str],
        db: Optional[Session] = None,
        job_id: Optional[str] = None,
        snapshot_id: Optional[str] = None,
        owner_id: Optional[str] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        heartbeat_callback: Optional[Callable[[], None]] = None,
    ) -> DifferentialValidationResult:
        scope_dir = self.path_manager.get_temp_dir(
            f"diffval_{uuid.uuid4().hex}", create=True
        )
        base_ws = scope_dir / "baseline"
        patched_ws = scope_dir / "patched"
        patch_file = scope_dir / "reference.patch"
        norm_diff = diff_text.replace("\r\n", "\n").replace("\r", "\n")
        if norm_diff and not norm_diff.endswith("\n"):
            norm_diff += "\n"
        patch_file.write_bytes(norm_diff.encode("utf-8"))

        try:
            # Build clean baseline copy with feature test files injected
            shutil.copytree(
                repo_path,
                base_ws,
                ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache"),
            )
            for rel, code in test_files.items():
                dest = self.path_manager.resolve_within(base_ws, rel)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(code.replace("\r\n", "\n"), encoding="utf-8", newline="\n")

            # Build patched isolated clone -> checkout -> git apply -> copy feature tests
            clone_proc = self._git(
                ["clone", "--quiet", "--local", "--no-hardlinks", str(repo_path), str(patched_ws)],
                cwd=scope_dir,
            )
            if clone_proc.returncode != 0:
                raise DifferentialValidationError(
                    f"Disposable clone failed in differential validator: {clone_proc.stderr.strip()}"
                )
            co_proc = self._git(["checkout", "--quiet", "--detach", base_commit], cwd=patched_ws)
            if co_proc.returncode != 0:
                raise DifferentialValidationError(
                    f"Failed checkout '{base_commit}': {co_proc.stderr.strip()}"
                )
            app_proc = self._git(["apply", "--whitespace=nowarn", str(patch_file)], cwd=patched_ws)
            if app_proc.returncode != 0:
                raise DifferentialValidationError(
                    f"Reference patch failed to apply in differential validator: {app_proc.stderr.strip()}"
                )
            for rel, code in test_files.items():
                dest = self.path_manager.resolve_within(patched_ws, rel)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(code.replace("\r\n", "\n"), encoding="utf-8", newline="\n")

            b_f2p = self._run_subset_in_docker(
                workspace_dir=base_ws,
                nodeids=fail_to_pass,
                junit_name=".rtf_b_f2p.xml",
                db=db,
                job_id=job_id,
                snapshot_id=snapshot_id,
                owner_id=owner_id,
                cancel_check=cancel_check,
                heartbeat_callback=heartbeat_callback,
            )
            b_p2p = self._run_subset_in_docker(
                workspace_dir=base_ws,
                nodeids=pass_to_pass,
                junit_name=".rtf_b_p2p.xml",
                db=db,
                job_id=job_id,
                snapshot_id=snapshot_id,
                owner_id=owner_id,
                cancel_check=cancel_check,
                heartbeat_callback=heartbeat_callback,
            )
            o_f2p = self._run_subset_in_docker(
                workspace_dir=patched_ws,
                nodeids=fail_to_pass,
                junit_name=".rtf_o_f2p.xml",
                db=db,
                job_id=job_id,
                snapshot_id=snapshot_id,
                owner_id=owner_id,
                cancel_check=cancel_check,
                heartbeat_callback=heartbeat_callback,
            )
            o_p2p = self._run_subset_in_docker(
                workspace_dir=patched_ws,
                nodeids=pass_to_pass,
                junit_name=".rtf_o_p2p.xml",
                db=db,
                job_id=job_id,
                snapshot_id=snapshot_id,
                owner_id=owner_id,
                cancel_check=cancel_check,
                heartbeat_callback=heartbeat_callback,
            )

            errors: list[str] = []
            if b_f2p.total == 0 or (b_f2p.failed == 0 and b_f2p.errors == 0):
                errors.append(
                    f"NOP baseline check failed: expected fail_to_pass tests to fail on baseline, got passed={b_f2p.passed}/{b_f2p.total}."
                )
            if pass_to_pass and (b_p2p.failed > 0 or b_p2p.errors > 0 or b_p2p.total == 0):
                errors.append(
                    f"NOP baseline regression check failed: pass={b_p2p.passed}, fail={b_p2p.failed}, err={b_p2p.errors}."
                )
            if o_f2p.total == 0 or o_f2p.failed > 0 or o_f2p.errors > 0:
                errors.append(
                    f"ORACLE patched fail_to_pass check failed: pass={o_f2p.passed}/{o_f2p.total}, fail={o_f2p.failed}, err={o_f2p.errors}."
                )
            if pass_to_pass and (o_p2p.failed > 0 or o_p2p.errors > 0 or o_p2p.total == 0):
                errors.append(
                    f"ORACLE patched regression check failed: pass={o_p2p.passed}, fail={o_p2p.failed}, err={o_p2p.errors}."
                )

            def _combine_reward(f2p: DifferentialRunMetrics, p2p: DifferentialRunMetrics) -> Optional[float]:
                if f2p.status == "crashed" or f2p.reward_computed is None:
                    return None
                if pass_to_pass and (p2p.status == "crashed" or p2p.reward_computed is None):
                    return None
                if pass_to_pass and (p2p.failed > 0 or p2p.errors > 0):
                    return 0.0
                return float(f2p.reward_computed)

            nop_reward = _combine_reward(b_f2p, b_p2p)
            oracle_reward = _combine_reward(o_f2p, o_p2p)
            if nop_reward != 0.0:
                errors.append(f"Expected NOP_EQUIVALENT reward == 0.0, got {nop_reward}.")
            if oracle_reward != 1.0:
                errors.append(f"Expected ORACLE_EQUIVALENT reward == 1.0, got {oracle_reward}.")

            return DifferentialValidationResult(
                passed=(len(errors) == 0),
                baseline_f2p=b_f2p,
                baseline_p2p=b_p2p,
                patched_f2p=o_f2p,
                patched_p2p=o_p2p,
                nop_reward=nop_reward,
                oracle_reward=oracle_reward,
                errors=errors,
            )
        finally:
            self.path_manager.cleanup_temp_dir(scope_dir)

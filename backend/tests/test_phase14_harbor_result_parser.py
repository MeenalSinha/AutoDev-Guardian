"""Unit tests for Phase 14 HarborResultParser & HarborRewardValidator."""
from __future__ import annotations

import json
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from services.harbor_validator import (
    HarborResultParser,
    HarborRewardValidator,
    HarborSubprocessOutcome,
)


def _ok_subproc(tmp_path: Path, rc: int = 0) -> HarborSubprocessOutcome:
    out_p = tmp_path / "cli_stdout.log"
    err_p = tmp_path / "cli_stderr.log"
    out_p.write_text("ok", encoding="utf-8")
    err_p.write_text("", encoding="utf-8")
    return HarborSubprocessOutcome(
        exit_code=rc,
        timed_out=False,
        cancelled=False,
        duration_sec=1.2,
        stdout_path=out_p,
        stderr_path=err_p,
        stdout_bytes=b"ok",
        stderr_bytes=b"",
    )


def _write_trial(
    out_base: Path,
    run_name: str,
    trial_name: str,
    payload: object,
    *,
    write_test_stdout: bool = True,
    test_stdout_text: str = "1 passed in 0.12s\n",
    verifier_details: dict | None = None,
) -> Path:
    trial_dir = out_base / run_name / trial_name
    verifier_dir = trial_dir / "verifier"
    verifier_dir.mkdir(parents=True, exist_ok=True)
    if isinstance(payload, str):
        (trial_dir / "result.json").write_text(payload, encoding="utf-8")
    else:
        (trial_dir / "result.json").write_text(json.dumps(payload), encoding="utf-8")
    if write_test_stdout:
        (verifier_dir / "test-stdout.txt").write_text(test_stdout_text, encoding="utf-8")
    if verifier_details is not None:
        (verifier_dir / "verifier_details.json").write_text(
            json.dumps(verifier_details), encoding="utf-8"
        )
    return trial_dir


def test_nop_exact_zero_passes_with_clean_regression(tmp_path: Path) -> None:
    parser = HarborResultParser()
    _write_trial(
        tmp_path,
        "run_nop_1",
        "task-a__abc123",
        {
            "id": "uuid-1",
            "trial_name": "task-a__abc123",
            "verifier_result": {"rewards": {"reward": 0.0}},
            "exception_info": None,
        },
        test_stdout_text="FAILED tests/test_feature.py::test_it\n",
        verifier_details={"f2p_exit_code": 1, "p2p_exit_code": 0},
    )
    parsed = parser.parse_run_output(out_base_dir=tmp_path, run_name="run_nop_1")
    assert parsed.valid_json is True
    assert parsed.reward == 0.0
    assert parsed.exception_type is None

    verdict = HarborRewardValidator.evaluate(
        mode="nop", subproc=_ok_subproc(tmp_path), parsed=parsed
    )
    assert verdict.passed is True
    assert verdict.status == "passed"
    assert verdict.reward == 0.0


def test_oracle_exact_one_passes(tmp_path: Path) -> None:
    parser = HarborResultParser()
    _write_trial(
        tmp_path,
        "run_ora_1",
        "task-a__xyz789",
        {
            "id": "uuid-2",
            "trial_name": "task-a__xyz789",
            "verifier_result": {"rewards": {"reward": 1.0}},
            "exception_info": None,
        },
        verifier_details={"f2p_exit_code": 0, "p2p_exit_code": 0},
    )
    parsed = parser.parse_run_output(out_base_dir=tmp_path, run_name="run_ora_1")
    verdict = HarborRewardValidator.evaluate(
        mode="oracle", subproc=_ok_subproc(tmp_path), parsed=parsed
    )
    assert verdict.passed is True
    assert verdict.status == "passed"
    assert verdict.reward == 1.0


def test_partial_oracle_reward_fails_strict_acceptance(tmp_path: Path) -> None:
    parser = HarborResultParser()
    _write_trial(
        tmp_path,
        "run_partial",
        "task-a__part",
        {
            "id": "uuid-3",
            "trial_name": "task-a__part",
            "verifier_result": {"rewards": {"reward": 0.5}},
            "exception_info": None,
        },
        verifier_details={"f2p_exit_code": 1, "p2p_exit_code": 0},
    )
    parsed = parser.parse_run_output(out_base_dir=tmp_path, run_name="run_partial")
    verdict = HarborRewardValidator.evaluate(
        mode="oracle", subproc=_ok_subproc(tmp_path), parsed=parsed
    )
    assert verdict.passed is False
    assert verdict.status == "failed"
    assert verdict.reward == 0.5
    assert verdict.failure_case == "oracle_feature_failure"


def test_nop_nonzero_reward_fails(tmp_path: Path) -> None:
    parser = HarborResultParser()
    _write_trial(
        tmp_path,
        "run_nop_pos",
        "task-a__pos",
        {
            "id": "uuid-4",
            "trial_name": "task-a__pos",
            "verifier_result": {"rewards": {"reward": 1.0}},
            "exception_info": None,
        },
        verifier_details={"f2p_exit_code": 0, "p2p_exit_code": 0},
    )
    parsed = parser.parse_run_output(out_base_dir=tmp_path, run_name="run_nop_pos")
    verdict = HarborRewardValidator.evaluate(
        mode="nop", subproc=_ok_subproc(tmp_path), parsed=parsed
    )
    assert verdict.passed is False
    assert verdict.status == "failed"
    assert verdict.reward == 1.0
    assert verdict.failure_case == "Case_A_feature_already_exists_or_weak_tests"


def test_null_reward_and_exception_info_marked_crashed_never_zero(tmp_path: Path) -> None:
    parser = HarborResultParser()
    _write_trial(
        tmp_path,
        "run_null",
        "task-a__null",
        {
            "id": "uuid-5",
            "trial_name": "task-a__null",
            "verifier_result": {"rewards": {"reward": None}},
            "exception_info": None,
        },
    )
    parsed_null = parser.parse_run_output(out_base_dir=tmp_path, run_name="run_null")
    v_null = HarborRewardValidator.evaluate(
        mode="nop", subproc=_ok_subproc(tmp_path), parsed=parsed_null
    )
    assert v_null.passed is False
    assert v_null.status == "crashed"
    assert v_null.reward is None

    _write_trial(
        tmp_path,
        "run_exc",
        "task-a__exc",
        {
            "id": "uuid-6",
            "trial_name": "task-a__exc",
            "verifier_result": None,
            "exception_info": {
                "exception_type": "VerifierOutputParseError",
                "exception_message": "reward is null",
            },
        },
        write_test_stdout=False,
    )
    parsed_exc = parser.parse_run_output(out_base_dir=tmp_path, run_name="run_exc")
    assert parsed_exc.exception_type == "VerifierOutputParseError"
    v_exc = HarborRewardValidator.evaluate(
        mode="oracle", subproc=_ok_subproc(tmp_path, rc=1), parsed=parsed_exc
    )
    assert v_exc.passed is False
    assert v_exc.status == "crashed"
    assert v_exc.reward is None


def test_missing_empty_malformed_and_invalid_reward_types(tmp_path: Path) -> None:
    parser = HarborResultParser()

    # Missing dir
    missing = parser.parse_run_output(out_base_dir=tmp_path, run_name="no_such_run")
    assert missing.valid_json is False
    assert HarborRewardValidator.evaluate(mode="nop", subproc=_ok_subproc(tmp_path), parsed=missing).status == "crashed"

    # Empty result.json
    _write_trial(tmp_path, "run_empty", "t__1", "", write_test_stdout=False)
    empty = parser.parse_run_output(out_base_dir=tmp_path, run_name="run_empty")
    assert empty.valid_json is False

    # Malformed JSON
    _write_trial(tmp_path, "run_badjson", "t__2", "{broken", write_test_stdout=False)
    badjson = parser.parse_run_output(out_base_dir=tmp_path, run_name="run_badjson")
    assert badjson.valid_json is False

    # Boolean / string / NaN rewards
    for idx, rval in enumerate([True, "1.0", "NaN"]):
        rname = f"run_invalid_{idx}"
        raw = (
            '{"trial_name":"t","verifier_result":{"rewards":{"reward":NaN}}}'
            if rval == "NaN"
            else {"trial_name": "t", "verifier_result": {"rewards": {"reward": rval}}}
        )
        _write_trial(tmp_path, rname, f"t__{idx}", raw)
        parsed = parser.parse_run_output(out_base_dir=tmp_path, run_name=rname)
        v = HarborRewardValidator.evaluate(mode="nop", subproc=_ok_subproc(tmp_path), parsed=parsed)
        assert v.status == "crashed"
        assert v.reward is None


def test_multiple_trial_dirs_missing_test_stdout_and_stale_run_isolation(tmp_path: Path) -> None:
    parser = HarborResultParser()

    # Stale older run has reward 1.0, active run is missing result.json -> must NOT leak stale reward
    _write_trial(
        tmp_path,
        "stale_run",
        "task__old",
        {"trial_name": "task__old", "verifier_result": {"rewards": {"reward": 1.0}}},
    )
    active = parser.parse_run_output(out_base_dir=tmp_path, run_name="active_run")
    assert active.valid_json is False
    assert active.reward is None

    # Multiple trial dirs under same -k 1 run -> rejected
    _write_trial(
        tmp_path,
        "multi_run",
        "task__1",
        {"trial_name": "task__1", "verifier_result": {"rewards": {"reward": 0.0}}},
    )
    _write_trial(
        tmp_path,
        "multi_run",
        "task__2",
        {"trial_name": "task__2", "verifier_result": {"rewards": {"reward": 0.0}}},
    )
    multi = parser.parse_run_output(out_base_dir=tmp_path, run_name="multi_run")
    assert multi.valid_json is False
    assert any("Expected exactly 1 trial" in e for e in multi.parse_errors)

    # Missing test-stdout.txt rejects even if reward JSON says 0.0
    _write_trial(
        tmp_path,
        "no_stdout_run",
        "task__nostd",
        {"trial_name": "task__nostd", "verifier_result": {"rewards": {"reward": 0.0}}},
        write_test_stdout=False,
    )
    no_std = parser.parse_run_output(out_base_dir=tmp_path, run_name="no_stdout_run")
    verdict = HarborRewardValidator.evaluate(mode="nop", subproc=_ok_subproc(tmp_path), parsed=no_std)
    assert verdict.passed is False
    assert verdict.status == "crashed"
    assert verdict.reward is None

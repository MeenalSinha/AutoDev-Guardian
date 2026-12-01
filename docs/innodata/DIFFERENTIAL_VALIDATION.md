# Phase 12 — Differential Validation & Harbor `tests/test.sh` Reward Scoring

## Differential Execution (`DifferentialValidator`)
Implemented in [differential_validator.py](../../backend/services/differential_validator.py) using disposable clones and hardened Docker containers (`ExecutionRunner`):
- **Unpatched Baseline (NOP equivalent)**: Runs `fail_to_pass` and `pass_to_pass` subsets cleanly. Enforces `fail_to_pass` fails (`nop_reward == 0`) while `pass_to_pass` regression tests pass (`0` failures, `0` errors).
- **Patched Workspace (ORACLE equivalent)**: Applies verified `reference.patch` via `git apply` inside a disposable clone and runs both subsets. Enforces 100% pass across BOTH `fail_to_pass` and `pass_to_pass` (`oracle_reward == 1`).

## Harbor `0.25.0` `tests/test.sh` Reward Script (`render_harbor_test_sh`)
- Emits deterministic LF-only bash (`#!/usr/bin/env bash`, `set -uo pipefail`) with zero `pip install` or network download commands.
- Remaps generated feature nodeids (`tests/test_*.py::fn`) to Harbor's mounted verifier path (`/tests/test_*.py::fn`) while keeping `pass_to_pass` tests pointed at `/workspace/tests/...` with `PYTHONPATH="/workspace/src:/workspace"`.
- Emits scalar reward `1` or `0` to `/logs/verifier/reward.txt` and numeric JSON `{"reward": 1|0}` to `/logs/verifier/reward.json`, plus `/logs/verifier/verifier_details.json`.

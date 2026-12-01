"""Phase 10 tests: Deterministic Anti-Leakage & Clarity SpecLinter."""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.config import load_settings, reset_settings_cache
from services.spec_linter import (
    GeneratedSpecificationPayload,
    SpecLinter,
    render_instruction_markdown,
)


def _linter_cfg(tmp_path: Path):
    reset_settings_cache()
    return load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{(tmp_path / 'p10l.db').as_posix()}",
            "data_root": str(tmp_path / "var"),
            "jwt_secret_key": "phase10-linter-jwt-secret-32-chars-minimum",
        }
    )


def _clean_payload(**overrides) -> GeneratedSpecificationPayload:
    base = {
        "title": "Structured JSON help output mode for Command",
        "problem_statement": "Automated CLI tooling currently has to scrape text-formatted help pages. Adding a deterministic JSON help representation makes option inspection reliable.",
        "user_facing_requirements": [
            "Add `Command.format_help_json(ctx)` returning a JSON-serializable dictionary of command metadata and options.",
            "Support recursive serialization of subcommands on `Group` instances.",
        ],
        "public_api_contract": [
            "Command.format_help_json(self, ctx: Context) -> dict[str, Any]",
            "HelpFormatter.write_json_help(self, payload: dict[str, Any]) -> None",
        ],
        "usage_examples": [
            "@click.command()\n@click.option('--count', default=1, help='Repeat count')\ndef greet(count: int):\n    pass\n# greet.format_help_json(ctx) -> {'name': 'greet', 'params': [...]}"
        ],
        "edge_cases_and_errors": [
            "Hidden options (`hidden=True`) must carry `hidden: true` or respect explicit visibility toggle cleanly.",
            "Commands with zero parameters return an empty `params` list without raising.",
        ],
        "compatibility_constraints": [
            "Default plain-text `--help` rendering remains completely unchanged.",
        ],
        "non_goals": [
            "Do not alter argument parsing semantics or shell completion scripts.",
        ],
        "acceptance_criteria": [
            "`Command.format_help_json(ctx)` returns command name, help text, and ordered parameter metadata.",
            "`Group` instances include nested subcommand schemas keyed by command name.",
            "Existing `--help` plain-text CLI behavior remains identical when JSON output is not requested.",
        ],
        "referenced_existing_symbols": ["Command", "Group", "Context"],
    }
    base.update(overrides)
    return GeneratedSpecificationPayload(**base)


def test_clean_specification_with_public_usage_examples_passes(tmp_path: Path):
    cfg = _linter_cfg(tmp_path)
    linter = SpecLinter(cfg)
    payload = _clean_payload()
    md = render_instruction_markdown(payload, repo_slug="pallets/click", target_subsystem="click.core")
    res = linter.lint(instruction_md=md, spec=payload)
    assert res.passed is True
    assert res.leakage_check_passed is True
    assert res.clarity_score >= cfg.spec_min_clarity_score
    assert res.findings == []


def test_rejects_hidden_test_code_diffs_verifier_paths_and_vague_criteria(tmp_path: Path):
    cfg = _linter_cfg(tmp_path)
    linter = SpecLinter(cfg)

    # 1. Hidden pytest function & test path leak
    leak_test_md = (
        "# Feature\n\n## Problem Statement\nAdd feature.\n"
        "## Requirements & Public API Contract\n- Add API.\n"
        "## Edge Cases & Error Handling\n- Handle empty.\n- Handle invalid.\n"
        "## Compatibility & Non-Goals\n- Compatible.\n"
        "## Acceptance Criteria\n1. Works\n2. Fast\n3. Safe\n\n"
        "```python\nimport pytest\ndef test_hidden_feature():\n    assert 1 == 1\n```\n"
        "Verified in `tests/test_core.py`.\n"
    )
    res_test = linter.lint(instruction_md=leak_test_md)
    assert res_test.passed is False
    assert res_test.leakage_check_passed is False
    assert any(f.rule_id == "LEAK_HIDDEN_TEST" for f in res_test.findings)

    # 2. Diff / reference patch hunk leak
    leak_diff_md = (
        "# Feature\n\n## Problem Statement\nAdd feature cleanly.\n"
        "## Requirements & Public API Contract\n- Add helper.\n"
        "## Edge Cases & Error Handling\n- Empty.\n- Invalid.\n"
        "## Compatibility & Non-Goals\n- Safe.\n"
        "## Acceptance Criteria\n1. Exact\n2. Tested\n3. Clean\n\n"
        "diff --git a/src/click/core.py b/src/click/core.py\n"
        "--- a/src/click/core.py\n+++ b/src/click/core.py\n@@ -10,2 +10,3 @@\n"
    )
    res_diff = linter.lint(instruction_md=leak_diff_md)
    assert res_diff.passed is False
    assert res_diff.leakage_check_passed is False
    assert any(f.rule_id == "LEAK_REFERENCE_PATCH" for f in res_diff.findings)

    # 3. Harbor verifier / internal path leaks & vague criteria
    leak_verifier_md = (
        "# Feature\n\n## Problem Statement\nWrite reward to /logs/verifier/reward.txt and read fail_to_pass.json.\n"
        "## Requirements & Public API Contract\n- Handle appropriately TBD.\n"
        "## Edge Cases & Error Handling\n- Edge case.\n"
        "## Compatibility & Non-Goals\n- Kept.\n"
        "## Acceptance Criteria\n1. Works properly TODO.\n"
    )
    res_ver = linter.lint(instruction_md=leak_verifier_md)
    assert res_ver.passed is False
    assert res_ver.leakage_check_passed is False
    rules = {f.rule_id for f in res_ver.findings}
    assert "LEAK_VERIFIER_INTERNALS" in rules
    assert "VAGUE_SPEC_LANGUAGE" in rules
    assert "INSUFFICIENT_ACCEPTANCE_CRITERIA" in rules

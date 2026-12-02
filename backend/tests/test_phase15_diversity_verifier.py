"""Tests for Phase 15 DiversityVerifier: AST/file/semantic/behavioral duplicate & 5-task selection."""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.config import Settings
from services.quality.diversity_features import build_task_diversity_profile
from services.quality.diversity_verifier import DiversityVerifier


def _make_profile(
    tid: str,
    slug: str,
    subsystem: str,
    file_path: str,
    fn_name: str,
    summary: str,
    body: str,
    test_code: str,
    quality: float = 0.9,
):
    diff = (
        f"diff --git a/{file_path} b/{file_path}\n"
        f"--- a/{file_path}\n+++ b/{file_path}\n@@ -1,1 +1,4 @@\n line\n"
        + "\n".join(f"+{ln}" for ln in body.splitlines())
    )
    return build_task_diversity_profile(
        harbor_task_id=tid,
        task_slug=slug,
        candidate_id=f"c_{tid}",
        title=summary,
        proposal_summary=summary,
        subsystem=subsystem,
        spec_markdown=f"# {summary}\n\nImplement `{fn_name}` behavior cleanly.\n",
        diff_text=diff,
        files_changed=[file_path],
        test_files={f"tests/test_{slug}.py": test_code},
        quality_score=quality,
        mutation_kill_rate=0.9,
    )


def test_diversity_detects_behavioral_duplicate_and_selects_distinct_five() -> None:
    # 5 genuinely diverse tasks + 1 behavioral duplicate with renamed API/file but same behavior
    t1 = _make_profile(
        "t1", "json-help", "click.core", "src/click/core.py", "format_help_json",
        "Structured JSON help metadata exporter for commands",
        "def format_help_json(cmd):\n    import json\n    return json.dumps({'name': cmd.name, 'params': []})",
        "def test_help_json():\n    import json\n    res = json.loads(format_help_json(cmd))\n    assert 'name' in res\n",
        quality=0.95,
    )
    # Behavioral duplicate of t1 masquerading under different file & symbol name!
    t1_dup = _make_profile(
        "t1d", "export-schema-cli", "click.core", "src/click/core.py", "export_command_json_schema",
        "Structured JSON help metadata exporter for Click commands",
        "def export_command_json_schema(cmd):\n    import json\n    return json.dumps({'name': cmd.name, 'params': []})",
        "def test_export_schema_json():\n    import json\n    res = json.loads(export_command_json_schema(cmd))\n    assert 'name' in res\n",
        quality=0.96,
    )
    t2 = _make_profile(
        "t2", "nushell-comp", "click.shell_completion", "src/click/shell_completion.py", "NushellComplete",
        "Nushell extern completion generator for shell scripts",
        "class NushellComplete:\n    def format_completion(self, item):\n        return f'{item.value}\\t{item.help}'",
        "def test_nushell_source():\n    out = comp.source()\n    assert 'extern' in out\n",
        quality=0.91,
    )
    t3 = _make_profile(
        "t3", "duration-type", "click.types", "src/click/types.py", "DurationParamType",
        "Human duration string parser returning datetime timedelta",
        "def parse_duration(val):\n    if val.endswith('ms'):\n        return int(val[:-2])\n    return int(val) * 1000",
        "def test_duration_millis():\n    assert DurationParamType().convert('500ms', None, None).total_seconds() == 0.5\n",
        quality=0.90,
    )
    t4 = _make_profile(
        "t4", "osc8-link", "click.termui", "src/click/termui.py", "format_hyperlink",
        "OSC 8 ANSI terminal clickable hyperlink escape sequence formatter",
        "def format_hyperlink(url, label):\n    return f'\\x1b]8;;{url}\\x1b\\\\{label}\\x1b]8;;\\x1b\\\\'",
        "def test_hyperlink_escape():\n    assert '\\x1b]8;;https://example.com' in format_hyperlink('https://example.com', 'docs')\n",
        quality=0.89,
    )
    t5 = _make_profile(
        "t5", "unknown-suggest", "click.parser", "src/click/parser.py", "suggest_unknown_option",
        "Difflib closest option suggestion formatter on parse errors",
        "def suggest_unknown_option(flag, valid):\n    import difflib\n    return difflib.get_close_matches(flag, valid, n=3)",
        "def test_difflib_match():\n    assert '--verbose' in suggest_unknown_option('--verbos', ['--verbose'])\n",
        quality=0.88,
    )

    verifier = DiversityVerifier(settings=Settings())
    res = verifier.verify_and_select(profiles=[t1, t1_dup, t2, t3, t4, t5], target_count=5)
    assert res.passed is True
    assert len(res.selected_task_ids) == 5
    # t1 and t1_dup must NEVER both be selected!
    assert not ("t1" in res.selected_task_ids and "t1d" in res.selected_task_ids)
    assert len(res.distinct_subsystems) == 5
    dup_pair = next(p for p in res.pairwise_comparisons if {p.task_a_id, p.task_b_id} == {"t1", "t1d"})
    assert dup_pair.is_behavioral_duplicate is True

    # Pool with duplicate and only 4 distinct tasks -> MUST fail rather than silently accepting duplicate!
    res_fail = verifier.verify_and_select(profiles=[t1, t1_dup, t2, t3, t4], target_count=5)
    assert res_fail.passed is False
    assert res_fail.selected_task_ids == []
    assert any("Behavioral duplicate" in r or "pairwise" in r for r in res_fail.failure_reasons)

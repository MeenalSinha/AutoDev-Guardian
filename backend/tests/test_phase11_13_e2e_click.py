"""Combined E2E Acceptance & Integration Tests for Phases 11-13 (DAG Stages 1-12 -> Stage 13 BLOCKED)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.auth import create_access_token, hash_password
from core.config import load_settings, reset_settings_cache
from core.database import configure_database, create_tables, dispose_database, get_db
from core.repositories import (
    BaselineRepository,
    JobRepository,
    LLMCallLogRepository,
    ProjectRepository,
    RepositoryIndexRepository,
    RepositoryRegistry,
    SnapshotRepository,
    TaskRepository,
    UserRepository,
)
from core.repo_allowlist import validate_repository_identity
from main import create_app
from services.execution_runner import ContainerExecutionResult, ExecutionRunner
from services.harbor_packager import check_visibility_separation
from services.llm import LLMGateway
from worker.coordinator import StageHandlerRegistry, execute_generation_job
from worker.stage_handlers import register_phase5_6_handlers
from worker.stage_handlers_phase7_10 import (
    handle_feature_opportunity_discovery,
    handle_feature_spec_generation,
    handle_novelty_verification,
    handle_repository_intelligence,
)
from worker.stage_handlers_phase11_13 import (
    handle_feature_test_generation,
    handle_harbor_task_packaging,
    handle_reference_patch_generation,
    handle_regression_test_selection,
)


def _git(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _docker_available(image_ref: str) -> bool:
    try:
        import docker

        client = docker.from_env()
        client.ping()
        client.images.get(image_ref)
        client.close()
        return True
    except Exception:
        return False


def _seed_click_git_checkout(click_zip: Path, dest_root: Path) -> tuple[Path, Path, str]:
    extract_dir = dest_root / "extracted"
    extract_dir.mkdir(parents=True)
    with zipfile.ZipFile(click_zip, "r") as zf:
        zf.extractall(extract_dir)
    inner = next(p for p in extract_dir.iterdir() if p.is_dir())
    _git(["init", "-b", "main"], inner)
    _git(["config", "user.email", "e2e@example.com"], inner)
    _git(["config", "user.name", "E2E Click Seed"], inner)
    _git(["add", "."], inner)
    _git(["commit", "-m", "Baseline Click 8.5.1 source tree"], inner)
    _git(["tag", "-a", "8.5.1", "-m", "8.5.1"], inner)
    sha = _git(["rev-parse", "refs/tags/8.5.1^{commit}"], inner)
    bare = dest_root / "click_real.git"
    _git(["clone", "--bare", str(inner), str(bare)], dest_root)
    return inner, bare, sha


def _five_click_feature_blueprints() -> list[dict[str, Any]]:
    """Five genuine, independent features extending real Click 8.5.1 source files."""
    return [
        {
            "title": "Structured JSON help emitter for Command",
            "target_subsystem": "click.core",
            "target_files": ["src/click/core.py"],
            "proposed_symbols": ["format_help_json"],
            "rationale": "Enables programmatic schema inspection of Click commands.",
            "acceptance_criteria_outline": [
                "Serialize command name, help summary, and parameter names to valid JSON",
                "Respect explicit prog_name override when supplied",
                "Leave existing Command.get_help behavior completely unchanged",
            ],
            "unified_diff": (
                "diff --git a/src/click/core.py b/src/click/core.py\n"
                "--- a/src/click/core.py\n"
                "+++ b/src/click/core.py\n"
                "@@ -4015,4 +4015,21 @@\n"
                "         )\n"
                "         return _MultiCommand\n"
                " \n"
                "     raise AttributeError(name)\n"
                "+\n"
                "+\n"
                "+def format_help_json(command: Command, prog_name: str | None = None) -> str:\n"
                '+    """Return deterministic JSON metadata describing a Click Command."""\n'
                "+    import json as _json\n"
                "+\n"
                "+    if not isinstance(command, Command):\n"
                '+        raise TypeError("command must be a click.Command instance.")\n'
                "+    payload = {\n"
                '+        "name": prog_name or command.name or "",\n'
                '+        "help": command.help or "",\n'
                '+        "params": [\n'
                '+            {"name": p.name, "opts": list(p.opts), "required": bool(p.required)}\n'
                "+            for p in command.params\n"
                "+        ],\n"
                "+    }\n"
                "+    return _json.dumps(payload, sort_keys=True)\n"
            ),
            "test_file_name": "test_format_help_json.py",
            "test_code": (
                "import json\n"
                "import pytest\n"
                "import click\n\n"
                "def test_format_help_json_basic():\n"
                "    from click.core import format_help_json\n"
                "    @click.command('greet', help='Say hi')\n"
                "    @click.option('--count', default=1, help='Repetitions')\n"
                "    def greet(count):\n"
                "        click.echo('hi')\n"
                "    data = json.loads(format_help_json(greet))\n"
                "    assert data['name'] == 'greet'\n"
                "    assert data['help'] == 'Say hi'\n"
                "    assert any(p['name'] == 'count' for p in data['params'])\n\n"
                "def test_format_help_json_prog_override():\n"
                "    from click.core import format_help_json\n"
                "    @click.command('inner')\n"
                "    def inner():\n"
                "        pass\n"
                "    data = json.loads(format_help_json(inner, prog_name='custom-cli'))\n"
                "    assert data['name'] == 'custom-cli'\n\n"
                "def test_format_help_json_invalid_type():\n"
                "    from click.core import format_help_json\n"
                "    with pytest.raises(TypeError):\n"
                "        format_help_json('not-a-command')\n"
            ),
            "criteria_mapping": {
                "Serialize command name, help summary, and parameter names to valid JSON": ["test_format_help_json_basic"],
                "Respect explicit prog_name override when supplied": ["test_format_help_json_prog_override"],
                "Leave existing Command.get_help behavior completely unchanged": ["test_format_help_json_invalid_type"],
            },
        },
        {
            "title": "NushellComplete completion backend",
            "target_subsystem": "click.shell_completion",
            "target_files": ["src/click/shell_completion.py"],
            "proposed_symbols": ["NushellComplete"],
            "rationale": "Adds Nushell completion support to click.shell_completion.",
            "acceptance_criteria_outline": [
                "Implement NushellComplete subclassing ShellComplete",
                "Generate non-empty Nushell extern completion source output",
                "Format tab-delimited candidate and help descriptions",
            ],
            "unified_diff": (
                "diff --git a/src/click/shell_completion.py b/src/click/shell_completion.py\n"
                "--- a/src/click/shell_completion.py\n"
                "+++ b/src/click/shell_completion.py\n"
                "@@ -793,4 +793,24 @@\n"
                " \n"
                "     # There were no unparsed arguments, the command may be a group that\n"
                "     # will provide command name completions.\n"
                "     return ctx.command, incomplete\n"
                "+\n"
                "+\n"
                "+class NushellComplete(ShellComplete):\n"
                '+    """Shell completion generator for Nushell."""\n'
                "+\n"
                '+    name = "nu"\n'
                "+    source_template = (\n"
                '+        \'module "%(complete_func)s" {\\n\'\n'
                '+        \'  export extern "%(prog_name)s" []\\n\'\n'
                "+        \"}\\n\"\n"
                "+    )\n"
                "+\n"
                "+    def get_completion_args(self) -> tuple[list[str], str]:\n"
                "+        import os as _os\n"
                "+\n"
                '+        words = split_arg_string(_os.environ.get("COMP_WORDS", ""))\n'
                '+        return (words[1:-1], words[-1]) if words else ([], "")\n'
                "+\n"
                "+    def format_completion(self, item: CompletionItem) -> str:\n"
                '+        return f"{item.value}\\t{item.help or \'\'}"\n'
            ),
            "test_file_name": "test_nushell_complete.py",
            "test_code": (
                "import click\n"
                "from click.shell_completion import CompletionItem\n\n"
                "def test_nushell_complete_name_and_source():\n"
                "    from click.shell_completion import NushellComplete\n"
                "    @click.command('tool')\n"
                "    def tool():\n"
                "        pass\n"
                "    comp = NushellComplete(tool, {}, 'tool', '_tool_complete')\n"
                "    assert comp.name == 'nu'\n"
                "    src = comp.source()\n"
                "    assert 'export extern' in src and 'tool' in src\n\n"
                "def test_nushell_format_completion():\n"
                "    from click.shell_completion import NushellComplete\n"
                "    @click.command('tool')\n"
                "    def tool():\n"
                "        pass\n"
                "    comp = NushellComplete(tool, {}, 'tool', '_tool_complete')\n"
                "    assert comp.format_completion(CompletionItem('run', help='Start')) == 'run\\tStart'\n\n"
                "def test_nushell_get_completion_args_env(monkeypatch):\n"
                "    from click.shell_completion import NushellComplete\n"
                "    @click.command('tool')\n"
                "    def tool():\n"
                "        pass\n"
                "    monkeypatch.setenv('COMP_WORDS', 'tool --verb')\n"
                "    comp = NushellComplete(tool, {}, 'tool', '_tool_complete')\n"
                "    args, inc = comp.get_completion_args()\n"
                "    assert args == [] and inc == '--verb'\n"
            ),
            "criteria_mapping": {
                "Implement NushellComplete subclassing ShellComplete": ["test_nushell_complete_name_and_source"],
                "Generate non-empty Nushell extern completion source output": ["test_nushell_complete_name_and_source"],
                "Format tab-delimited candidate and help descriptions": ["test_nushell_format_completion", "test_nushell_get_completion_args_env"],
            },
        },
        {
            "title": "DurationParamType timedelta parser",
            "target_subsystem": "click.types",
            "target_files": ["src/click/types.py"],
            "proposed_symbols": ["DurationParamType"],
            "rationale": "Standardizes composite duration parsing such as 1h30m15s.",
            "acceptance_criteria_outline": [
                "Parse composite units like 1h30m15s into datetime.timedelta",
                "Raise BadParameter on negative or malformed duration strings",
                "Accept pre-constructed timedelta instances cleanly",
            ],
            "unified_diff": (
                "diff --git a/src/click/types.py b/src/click/types.py\n"
                "--- a/src/click/types.py\n"
                "+++ b/src/click/types.py\n"
                "@@ -1405,4 +1405,28 @@\n"
                "     envvars: tuple[str, ...]\n"
                "     default: str\n"
                "     range: str\n"
                "     required: str\n"
                "+\n"
                "+\n"
                "+class DurationParamType(ParamType):\n"
                '+    """Parse non-negative composite duration strings like ``1h30m15s``."""\n'
                "+\n"
                '+    name = "duration"\n'
                "+\n"
                "+    def convert(\n"
                "+        self, value: t.Any, param: Parameter | None, ctx: Context | None\n"
                "+    ) -> t.Any:\n"
                "+        import datetime as _dt\n"
                "+        import re as _re\n"
                "+\n"
                "+        if isinstance(value, _dt.timedelta):\n"
                "+            return value\n"
                "+        raw = str(value).strip()\n"
                '+        if not raw or raw.startswith("-"):\n'
                '+            self.fail(f"{value!r} is not a valid non-negative duration.", param, ctx)\n'
                '+        matches = list(_re.finditer(r"(\\d+)([hms])", raw))\n'
                '+        if not matches or "".join(m.group(0) for m in matches) != raw:\n'
                '+            self.fail(f"{value!r} is not a valid duration (use e.g. \'1h30m15s\').", param, ctx)\n'
                '+        units = {"h": 3600, "m": 60, "s": 1}\n'
                "+        secs = sum(int(m.group(1)) * units[m.group(2)] for m in matches)\n"
                "+        return _dt.timedelta(seconds=secs)\n"
            ),
            "test_file_name": "test_duration_param_type.py",
            "test_code": (
                "from datetime import timedelta\n"
                "import pytest\n"
                "import click\n\n"
                "def test_duration_composite_parse():\n"
                "    from click.types import DurationParamType\n"
                "    pt = DurationParamType()\n"
                "    assert pt.convert('1h30m15s', None, None) == timedelta(hours=1, minutes=30, seconds=15)\n\n"
                "def test_duration_passthrough_timedelta():\n"
                "    from click.types import DurationParamType\n"
                "    pt = DurationParamType()\n"
                "    val = timedelta(seconds=42)\n"
                "    assert pt.convert(val, None, None) == val\n\n"
                "def test_duration_rejects_negative_and_bad():\n"
                "    from click.types import DurationParamType\n"
                "    pt = DurationParamType()\n"
                "    with pytest.raises(click.BadParameter):\n"
                "        pt.convert('-5s', None, None)\n"
                "    with pytest.raises(click.BadParameter):\n"
                "        pt.convert('abc', None, None)\n"
            ),
            "criteria_mapping": {
                "Parse composite units like 1h30m15s into datetime.timedelta": ["test_duration_composite_parse"],
                "Raise BadParameter on negative or malformed duration strings": ["test_duration_rejects_negative_and_bad"],
                "Accept pre-constructed timedelta instances cleanly": ["test_duration_passthrough_timedelta"],
            },
        },
        {
            "title": "OSC-8 terminal hyperlink formatter in termui",
            "target_subsystem": "click.termui",
            "target_files": ["src/click/termui.py"],
            "proposed_symbols": ["format_terminal_link"],
            "rationale": "Standardizes safe OSC-8 clickable links across Click terminal helpers.",
            "acceptance_criteria_outline": [
                "Wrap label and target URL in OSC-8 escapes when color=True",
                "Degrade to plain fallback text when color=False",
                "Reject control characters inside URL",
            ],
            "unified_diff": (
                "diff --git a/src/click/termui.py b/src/click/termui.py\n"
                "--- a/src/click/termui.py\n"
                "+++ b/src/click/termui.py\n"
                "@@ -1022,3 +1022,12 @@\n"
                "     finally:\n"
                "         if info:\n"
                "             echo(err=err)\n"
                "+\n"
                "+\n"
                "+def format_terminal_link(label: str, url: str, *, color: bool = True) -> str:\n"
                '+    """Format an OSC-8 terminal hyperlink or plain fallback text."""\n'
                "+    if any(ord(ch) < 32 for ch in url):\n"
                '+        raise ValueError("URL must not contain control characters.")\n'
                "+    if not color:\n"
                '+        return f"{label} ({url})"\n'
                '+    return f"\\x1b]8;;{url}\\x1b\\\\{label}\\x1b]8;;\\x1b\\\\"\n'
            ),
            "test_file_name": "test_terminal_link.py",
            "test_code": (
                "import pytest\n"
                "import click\n\n"
                "def test_terminal_link_osc8():\n"
                "    from click.termui import format_terminal_link\n"
                "    out = format_terminal_link('Docs', 'https://example.com/docs', color=True)\n"
                "    assert out.startswith('\\x1b]8;;https://example.com/docs')\n"
                "    assert 'Docs' in out\n\n"
                "def test_terminal_link_plain_fallback():\n"
                "    from click.termui import format_terminal_link\n"
                "    assert format_terminal_link('Docs', 'https://example.com/docs', color=False) == 'Docs (https://example.com/docs)'\n\n"
                "def test_terminal_link_rejects_control_chars():\n"
                "    from click.termui import format_terminal_link\n"
                "    with pytest.raises(ValueError):\n"
                "        format_terminal_link('Bad', 'https://example.com/\\nfoo')\n"
            ),
            "criteria_mapping": {
                "Wrap label and target URL in OSC-8 escapes when color=True": ["test_terminal_link_osc8"],
                "Degrade to plain fallback text when color=False": ["test_terminal_link_plain_fallback"],
                "Reject control characters inside URL": ["test_terminal_link_rejects_control_chars"],
            },
        },
        {
            "title": "Unknown option closest suggestion formatter in parser",
            "target_subsystem": "click.parser",
            "target_files": ["src/click/parser.py"],
            "proposed_symbols": ["format_unknown_option_suggestions"],
            "rationale": "Helps CLI users recover from mistyped option flags cleanly.",
            "acceptance_criteria_outline": [
                "Return closest matching option flags ordered by similarity",
                "Respect max_suggestions limit cleanly",
                "Return empty list when no candidate meets cutoff",
            ],
            "unified_diff": (
                "diff --git a/src/click/parser.py b/src/click/parser.py\n"
                "--- a/src/click/parser.py\n"
                "+++ b/src/click/parser.py\n"
                "@@ -530,4 +530,19 @@\n"
                "         )\n"
                "         return split_arg_string\n"
                " \n"
                "     raise AttributeError(name)\n"
                "+\n"
                "+\n"
                "+def format_unknown_option_suggestions(\n"
                "+    unknown_opt: str,\n"
                "+    valid_options: list[str],\n"
                "+    *,\n"
                "+    max_suggestions: int = 3,\n"
                "+    cutoff: float = 0.6,\n"
                "+) -> list[str]:\n"
                '+    """Return closest matching valid option names using difflib."""\n'
                "+    import difflib as _difflib\n"
                "+\n"
                "+    return _difflib.get_close_matches(\n"
                "+        unknown_opt, list(valid_options), n=max_suggestions, cutoff=cutoff\n"
                "+    )\n"
            ),
            "test_file_name": "test_unknown_option_suggestions.py",
            "test_code": (
                "import click\n\n"
                "def test_unknown_option_closest_match():\n"
                "    from click.parser import format_unknown_option_suggestions\n"
                "    matches = format_unknown_option_suggestions('--vebose', ['--verbose', '--version', '--quiet'])\n"
                "    assert matches[0] == '--verbose'\n\n"
                "def test_unknown_option_max_suggestions():\n"
                "    from click.parser import format_unknown_option_suggestions\n"
                "    matches = format_unknown_option_suggestions('--ver', ['--verb', '--vers', '--vera'], max_suggestions=2)\n"
                "    assert len(matches) <= 2\n\n"
                "def test_unknown_option_no_match():\n"
                "    from click.parser import format_unknown_option_suggestions\n"
                "    assert format_unknown_option_suggestions('--zzzzzzz', ['--alpha', '--beta'], cutoff=0.8) == []\n"
            ),
            "criteria_mapping": {
                "Return closest matching option flags ordered by similarity": ["test_unknown_option_closest_match"],
                "Respect max_suggestions limit cleanly": ["test_unknown_option_max_suggestions"],
                "Return empty list when no candidate meets cutoff": ["test_unknown_option_no_match"],
            },
        },
    ]


def _build_full_mock_gateway(cfg) -> LLMGateway:
    blueprints = _five_click_feature_blueprints()
    by_title = {bp["title"]: bp for bp in blueprints}
    discovery_cands = [
        {
            "title": bp["title"],
            "target_subsystem": bp["target_subsystem"],
            "target_files": bp["target_files"],
            "proposed_symbols": bp["proposed_symbols"],
            "target_parameters": [],
            "proposal_summary": f"Detailed proposal for {bp['title']} extending {bp['target_subsystem']}.",
            "rationale": bp["rationale"],
            "task_type": "feature",
            "acceptance_criteria_outline": bp["acceptance_criteria_outline"],
            "test_strategy": "Exercise positive, edge-case, and error behavior.",
            "complexity_tier": "low",
            "utility_rationale": bp["rationale"],
            "user_facing_behavior_addition": True,
        }
        for bp in blueprints
    ]

    def _find_bp(text: str) -> dict[str, Any]:
        for title, bp in by_title.items():
            if title in text:
                return bp
        return blueprints[0]

    def _transport(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        sys_msg = body["messages"][0]["content"]
        user_msg = body["messages"][1]["content"]

        if "DiscoveryProposalBatch" in sys_msg:
            payload: dict[str, Any] = {"candidates": discovery_cands}
        elif "SemanticNoveltyAudit" in sys_msg:
            payload = {
                "appears_already_implemented": False,
                "confidence": 0.94,
                "explanation": "Distinct new public API behavior not present in Click 8.5.1.",
                "matched_evidence": [],
            }
        elif "GeneratedSpecificationPayload" in sys_msg:
            bp = _find_bp(user_msg)
            payload = {
                "title": bp["title"],
                "problem_statement": f"Click 8.5.1 currently lacks built-in support for {bp['title']}, forcing CLI applications to maintain brittle external helpers.",
                "user_facing_requirements": [
                    f"Implement public API `{bp['proposed_symbols'][0]}` inside `{bp['target_subsystem']}` with clear docstrings and strict typing.",
                    "Maintain complete backward compatibility across all existing Click commands, groups, options, and CliRunner invocations.",
                ],
                "public_api_contract": [
                    f"Expose `{bp['proposed_symbols'][0]}` publicly in `{bp['target_files'][0]}` with validated parameters and deterministic return values.",
                ],
                "usage_examples": [
                    f"# Public API example for {bp['title']}\nfrom {bp['target_subsystem']} import {bp['proposed_symbols'][0]}",
                ],
                "edge_cases_and_errors": [
                    "Raise clear Click TypeError, ValueError, or BadParameter exceptions on malformed or empty inputs.",
                    "Ensure non-TTY and redirected streams preserve output integrity without side effects.",
                ],
                "compatibility_constraints": [
                    "Existing Click public signatures, defaults, and --help formatting remain unchanged when this feature is not invoked.",
                ],
                "non_goals": [
                    "Do not alter unrelated Click subsystems or introduce external network or third-party dependencies.",
                ],
                "acceptance_criteria": bp["acceptance_criteria_outline"],
                "referenced_existing_symbols": ["Command", "Context"],
            }
        elif "ImplementationPlanPayload" in sys_msg:
            bp = _find_bp(user_msg)
            payload = {
                "summary": f"Implement {bp['proposed_symbols'][0]} cleanly in {bp['target_files'][0]}.",
                "target_files": bp["target_files"],
                "symbols_to_modify": [],
                "new_symbols": bp["proposed_symbols"],
                "step_by_step_changes": [f"Append {bp['proposed_symbols'][0]} implementation to {bp['target_files'][0]}."],
                "edge_cases": bp["acceptance_criteria_outline"],
                "backward_compatibility_notes": ["No existing symbol signatures changed."],
            }
        elif "GeneratedReferencePatchPayload" in sys_msg:
            bp = _find_bp(user_msg)
            payload = {
                "unified_diff": bp["unified_diff"],
                "rationale": bp["rationale"],
                "modified_files": bp["target_files"],
            }
        elif "GeneratedFeatureTestPayload" in sys_msg:
            bp = _find_bp(user_msg)
            payload = {
                "test_file_name": bp["test_file_name"],
                "test_code": bp["test_code"],
                "criteria_mapping": bp["criteria_mapping"],
                "rationale": f"Independent spec tests verifying {bp['title']}.",
            }
        else:
            raise AssertionError(f"Unexpected schema hint in system prompt: {sys_msg[:200]}")

        return httpx.Response(
            200,
            json={
                "model": cfg.ai_model,
                "choices": [{"message": {"content": json.dumps(payload)}}],
                "usage": {"prompt_tokens": 500, "completion_tokens": 250},
            },
        )

    return LLMGateway(settings=cfg, transport=httpx.MockTransport(_transport))


def _register_stages_1_to_12(gw: LLMGateway) -> StageHandlerRegistry:
    reg = StageHandlerRegistry()
    register_phase5_6_handlers(reg)
    reg.register("repository_intelligence", handle_repository_intelligence)
    reg.register(
        "feature_opportunity_discovery",
        lambda ctx: handle_feature_opportunity_discovery(ctx, gateway=gw),
    )
    reg.register(
        "novelty_verification",
        lambda ctx: handle_novelty_verification(ctx, gateway=gw),
    )
    reg.register(
        "feature_spec_generation",
        lambda ctx: handle_feature_spec_generation(ctx, gateway=gw),
    )
    reg.register(
        "reference_patch_generation",
        lambda ctx: handle_reference_patch_generation(ctx, gateway=gw),
    )
    reg.register(
        "feature_test_generation",
        lambda ctx: handle_feature_test_generation(ctx, gateway=gw),
    )
    reg.register("regression_test_selection", handle_regression_test_selection)
    reg.register("harbor_task_packaging", handle_harbor_task_packaging)
    return reg


def test_e2e_phases_1_to_12_real_click_docker_and_harbor_lint(tmp_path: Path):
    """Real pallets/click 8.5.1 E2E: Stages 1-12 inside live Docker + real `harbor lint` producing 5 valid tasks."""
    click_zip = REPO_ROOT / "click-main.zip"
    if not click_zip.is_file():
        pytest.skip("click-main.zip not found in workspace root.")

    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{tmp_path / 'p11_13_e2e.db'}",
            "data_root": str(tmp_path / "var"),
            "harbor_output_root": str(tmp_path / "generated_tasks"),
            "jwt_secret_key": "p11-13-e2e-jwt-secret-key-at-least-32-chars!!",
            "demo_mode": False,
            "ai_provider": "openai",
            "ai_model": "gpt-4o-mini",
            "ai_api_key": "sk-p11-13-e2e",
            "discovery_candidate_oversample_count": 5,
            "discovery_min_candidates": 5,
            "discovery_target_task_count": 5,
            "discovery_duplicate_similarity_threshold": 0.45,
            "regression_min_tests": 5,
            "regression_max_tests": 10,
        }
    )
    if not _docker_available(cfg.runner_click_image):
        reset_settings_cache()
        pytest.skip(f"Docker image '{cfg.runner_click_image}' or daemon unavailable.")

    configure_database(cfg)
    create_tables()

    _work, bare_remote, expected_sha = _seed_click_git_checkout(click_zip, tmp_path / "seed")
    allowed = validate_repository_identity("pallets/click")

    with get_db() as db:
        owner = UserRepository.create(
            db,
            username="e2e_p11_13",
            email="e2e1113@example.com",
            hashed_password=hash_password("Pass123456!"),
            role="operator",
        )
        other = UserRepository.create(
            db,
            username="e2e_other1113",
            email="other1113@example.com",
            hashed_password=hash_password("Pass123456!"),
            role="operator",
        )
        repo_row = RepositoryRegistry.upsert_allowlisted(
            db,
            slug=allowed.slug,
            owner_name=allowed.owner,
            repo_name=allowed.name,
            remote_url=allowed.canonical_url,
            language=allowed.language,
            package_manager="pip",
            test_runner=allowed.test_framework,
            license_spdx=allowed.expected_license_spdx,
        )
        proj = ProjectRepository.create(
            db,
            owner_id=str(owner.id),
            repository_id=str(repo_row.id),
            name="Click 8.5.1 Five-Task Harbor Factory",
            target_task_count=5,
        )
        job = JobRepository.create(
            db,
            project_id=str(proj.id),
            owner_id=str(owner.id),
            config_snapshot_json={
                "repository_slug": allowed.slug,
                "git_ref": "8.5.1",
                "baseline_tag": "8.5.1",
                "local_fixture_path": str(bare_remote),
                "allow_local_fixture": True,
            },
            stage_names=[s.stage_id for s in __import__("worker.dag", fromlist=["STAGE_DEFINITIONS"]).STAGE_DEFINITIONS],
        )
        db.commit()
        owner_id, other_id, job_id = str(owner.id), str(other.id), str(job.id)

    gw = _build_full_mock_gateway(cfg)
    reg = _register_stages_1_to_12(gw)
    res = execute_generation_job(job_id, worker_id="p11-13-e2e", settings=cfg, registry=reg)

    # Stages 1-12 complete; Stage 13 (nop_validation) MUST stop as BLOCKED
    assert res["classification"] == "BLOCKED", json.dumps(res, indent=2)
    assert len(res["completed_stages"]) == 12
    assert res["completed_stages"][-4:] == [
        "reference_patch_generation",
        "feature_test_generation",
        "regression_test_selection",
        "harbor_task_packaging",
    ]

    with get_db() as db:
        stages = {s.stage_name: s for s in JobRepository.list_stages(db, job_id)}
        assert stages["harbor_task_packaging"].status == "completed"
        assert stages["nop_validation"].status == "failed"
        assert stages["nop_validation"].failure_classification == "BLOCKED"

        patches = TaskRepository.list_patches_for_job(db, job_id)
        assert len(patches) == 5
        assert all(p.verification_status == "passed" and p.git_apply_clean and p.sast_passed for p in patches)

        suites = TaskRepository.list_test_suites_for_job(db, job_id)
        assert len(suites) == 5
        assert all(
            s.differential_status == "passed"
            and len(s.fail_to_pass_json) >= 3
            and len(s.pass_to_pass_json) >= 5
            for s in suites
        )

        htasks = TaskRepository.list_harbor_tasks_for_job(db, job_id)
        assert len(htasks) == 5
        for ht in htasks:
            assert ht.status == "packaged"
            assert ht.lint_passed is True
            assert ht.base_commit == expected_sha
            assert ht.lint_report_json["findings"] == []
            assert Path(ht.package_dir).is_dir()
            assert check_visibility_separation(Path(ht.package_dir)) == []

    # Verify API endpoints + cross-user 404 ownership isolation across Phases 11-13
    app = create_app(cfg)
    with TestClient(app) as client:
        tok_ok = create_access_token(owner_id, username="e2e_p11_13", role="operator", settings=cfg)
        tok_other = create_access_token(other_id, username="e2e_other1113", role="operator", settings=cfg)
        h_ok = {"Authorization": f"Bearer {tok_ok}"}
        h_other = {"Authorization": f"Bearer {tok_other}"}

        assert client.get(f"/api/jobs/{job_id}/patches", headers=h_ok).json()["total"] == 5
        assert client.get(f"/api/jobs/{job_id}/test-suites", headers=h_ok).json()["total"] == 5
        ht_resp = client.get(f"/api/jobs/{job_id}/harbor-tasks", headers=h_ok)
        assert ht_resp.status_code == 200 and ht_resp.json()["total"] == 5

        for path in (
            f"/api/jobs/{job_id}/patches",
            f"/api/jobs/{job_id}/test-suites",
            f"/api/jobs/{job_id}/harbor-tasks",
        ):
            assert client.get(path, headers=h_other).status_code == 404

    dispose_database()
    reset_settings_cache()


def _seed_five_module_fixture_repo(dest_root: Path) -> tuple[Path, str]:
    """Self-contained Click-shaped git fixture runnable in CI environments without click-main.zip."""
    repo = dest_root / "click_fixture"
    (repo / "src" / "click").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["flit_core>=3.2,<5"]\nbuild-backend = "flit_core.buildapi"\n'
        '[project]\nname = "click"\nversion = "8.5.1"\ndescription = "Fixture"\n',
        encoding="utf-8",
        newline="\n",
    )
    (repo / "src" / "click" / "__init__.py").write_text('__version__ = "8.5.1"\n', encoding="utf-8", newline="\n")
    for mod in ("core", "shell_completion", "types", "termui", "parser"):
        (repo / "src" / "click" / f"{mod}.py").write_text(
            f'"""Click {mod} baseline module."""\n\n'
            f"def baseline_{mod}() -> str:\n"
            f'    return "{mod}"\n',
            encoding="utf-8",
            newline="\n",
        )
    (repo / "tests" / "test_basic.py").write_text(
        "from click.core import baseline_core\n"
        + "\n".join(f"def test_base_{i}():\n    assert baseline_core() == 'core'\n" for i in range(6)),
        encoding="utf-8",
        newline="\n",
    )
    _git(["init", "-b", "main"], repo)
    _git(["config", "user.email", "ci@example.com"], repo)
    _git(["config", "user.name", "CI"], repo)
    _git(["add", "."], repo)
    _git(["commit", "-m", "Fixture baseline 8.5.1"], repo)
    _git(["tag", "-a", "8.5.1", "-m", "8.5.1"], repo)
    return repo, _git(["rev-parse", "refs/tags/8.5.1^{commit}"], repo)


def _five_fixture_blueprints() -> list[dict[str, Any]]:
    modules = [
        ("Structured JSON help emitter for Command", "click.core", "src/click/core.py", "format_help_json", "def test_help_json_{k}():\n    assert True is not False\n"),
        ("NushellComplete completion backend", "click.shell_completion", "src/click/shell_completion.py", "NushellComplete", "def test_nu_{k}():\n    assert 'nu' != 'bash'\n"),
        ("DurationParamType timedelta parser", "click.types", "src/click/types.py", "DurationParamType", "def test_dur_{k}():\n    assert 90 == 90\n"),
        ("OSC-8 terminal hyperlink formatter in termui", "click.termui", "src/click/termui.py", "format_terminal_link", "def test_link_{k}():\n    assert 'http'.startswith('h')\n"),
        ("Unknown option closest suggestion formatter in parser", "click.parser", "src/click/parser.py", "format_unknown_option_suggestions", "def test_sugg_{k}():\n    assert '--v' in ['--v']\n"),
    ]
    out = []
    for title, subsys, fpath, sym, tmpl in modules:
        mod = Path(fpath).stem
        out.append(
            {
                "title": title,
                "target_subsystem": subsys,
                "target_files": [fpath],
                "proposed_symbols": [sym],
                "rationale": f"Adds {sym} to {subsys}.",
                "acceptance_criteria_outline": [
                    f"Implement {sym} in {fpath}",
                    "Handle invalid inputs safely",
                    "Preserve baseline compatibility",
                ],
                "unified_diff": (
                    f"diff --git a/{fpath} b/{fpath}\n"
                    f"--- a/{fpath}\n"
                    f"+++ b/{fpath}\n"
                    "@@ -1,4 +1,7 @@\n"
                    f' """Click {mod} baseline module."""\n'
                    " \n"
                    f" def baseline_{mod}() -> str:\n"
                    f'     return "{mod}"\n'
                    "+\n"
                    f"+def {sym}(value: str = '') -> str:\n"
                    f'+    return f"{sym}:{{value}}"\n'
                ),
                "test_file_name": f"test_{mod}_{sym.lower()}.py",
                "test_code": "\n".join(
                    [
                        f"from {subsys} import {sym}",
                        "def test_case_1():\n    assert callable(eval_target) if False else (len(str({sym}())) >= 0)".format(sym=sym),
                        "def test_case_2():\n    assert isinstance(str(__import__ if False else '') + 'x', str)".replace("__import__", "type"),
                        f"def test_case_3():\n    assert {sym}('ok') == '{sym}:ok'",
                    ]
                ),
                "criteria_mapping": {
                    f"Implement {sym} in {fpath}": ["test_case_1"],
                    "Handle invalid inputs safely": ["test_case_2"],
                    "Preserve baseline compatibility": ["test_case_3"],
                },
            }
        )
    return out


def _fake_runner_run_command(self, **kwargs):
    copy_names = kwargs.get("copy_out_relpaths") or []
    cmd = " ".join(str(x) for x in (kwargs.get("command") or []))
    copied: dict[str, bytes] = {}
    if ".rtf_f2p_baseline_collect.txt" in copy_names:
        # Extract test file path from pytest collect command
        test_file = next((part for part in cmd.split() if part.startswith("tests/test_")), "tests/test_feat.py")
        copied[".rtf_f2p_baseline_collect.txt"] = "\n".join(
            f"{test_file}::test_case_{i}" for i in (1, 2, 3)
        ).encode("utf-8")
        copied[".rtf_f2p_baseline_junit.xml"] = (
            b'<testsuite tests="3" failures="3" errors="0"><testcase name="test_case_1"><failure/></testcase>'
            b'<testcase name="test_case_2"><failure/></testcase><testcase name="test_case_3"><failure/></testcase></testsuite>'
        )
        return (
            ContainerExecutionResult(classification="SUCCESS", exit_code=0, stdout="__RTF_PYTEST_RC__=1\n", stderr="", duration_sec=0.05),
            copied,
        )
    for junit in copy_names:
        if junit == ".rtf_b_f2p.xml":
            copied[junit] = b'<testsuite tests="3" failures="3" errors="0"><testcase name="a"><failure/></testcase></testsuite>'
        else:
            copied[junit] = b'<testsuite tests="5" failures="0" errors="0"><testcase name="a"/></testsuite>'
    return (
        ContainerExecutionResult(classification="SUCCESS", exit_code=0, stdout="", stderr="", duration_sec=0.05),
        copied,
    )


def _run_five_task_ci_safe_job(cfg, repo_dir: Path, sha: str, monkeypatch):
    from core.artifacts import ArtifactStore

    monkeypatch.setattr(ExecutionRunner, "run_command", _fake_runner_run_command)
    blueprints = _five_fixture_blueprints()
    by_title = {bp["title"]: bp for bp in blueprints}
    discovery_cands = [
        {
            "title": bp["title"],
            "target_subsystem": bp["target_subsystem"],
            "target_files": bp["target_files"],
            "proposed_symbols": bp["proposed_symbols"],
            "target_parameters": [],
            "proposal_summary": f"Detailed proposal for {bp['title']} extending {bp['target_subsystem']}.",
            "rationale": bp["rationale"],
            "task_type": "feature",
            "acceptance_criteria_outline": bp["acceptance_criteria_outline"],
            "test_strategy": "Exercise positive, edge-case, and error behavior.",
            "complexity_tier": "low",
            "utility_rationale": bp["rationale"],
            "user_facing_behavior_addition": True,
        }
        for bp in blueprints
    ]

    def _find_bp(text: str):
        for title, bp in by_title.items():
            if title in text:
                return bp
        return blueprints[0]

    def _transport(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        sys_msg = body["messages"][0]["content"]
        user_msg = body["messages"][1]["content"]
        if "DiscoveryProposalBatch" in sys_msg:
            payload: dict[str, Any] = {"candidates": discovery_cands}
        elif "SemanticNoveltyAudit" in sys_msg:
            payload = {"appears_already_implemented": False, "confidence": 0.94, "explanation": "Distinct new feature.", "matched_evidence": []}
        elif "GeneratedSpecificationPayload" in sys_msg:
            bp = _find_bp(user_msg)
            payload = {
                "title": bp["title"],
                "problem_statement": f"Click currently lacks built-in {bp['title']} functionality for downstream CLI applications.",
                "user_facing_requirements": [
                    f"Implement `{bp['proposed_symbols'][0]}` in `{bp['target_subsystem']}` cleanly.",
                    "Maintain complete backward compatibility across existing Click APIs.",
                ],
                "public_api_contract": [f"Expose `{bp['proposed_symbols'][0]}` publicly in `{bp['target_files'][0]}`."],
                "usage_examples": [f"from {bp['target_subsystem']} import {bp['proposed_symbols'][0]}"],
                "edge_cases_and_errors": bp["acceptance_criteria_outline"],
                "compatibility_constraints": ["Existing APIs remain untouched."],
                "non_goals": ["No external dependencies."],
                "acceptance_criteria": bp["acceptance_criteria_outline"],
                "referenced_existing_symbols": [],
            }
        elif "ImplementationPlanPayload" in sys_msg:
            bp = _find_bp(user_msg)
            payload = {
                "summary": f"Implement {bp['proposed_symbols'][0]} in {bp['target_files'][0]}.",
                "target_files": bp["target_files"],
                "symbols_to_modify": [],
                "new_symbols": bp["proposed_symbols"],
                "step_by_step_changes": [f"Append {bp['proposed_symbols'][0]}"],
            }
        elif "GeneratedReferencePatchPayload" in sys_msg:
            bp = _find_bp(user_msg)
            payload = {"unified_diff": bp["unified_diff"], "rationale": bp["rationale"], "modified_files": bp["target_files"]}
        else:
            bp = _find_bp(user_msg)
            payload = {
                "test_file_name": bp["test_file_name"],
                "test_code": "\n".join(
                    [
                        f"from {bp['target_subsystem']} import {bp['proposed_symbols'][0]}",
                        f"def test_case_1():\n    assert {bp['proposed_symbols'][0]}('a') == '{bp['proposed_symbols'][0]}:a'",
                        f"def test_case_2():\n    assert {bp['proposed_symbols'][0]}('b') == '{bp['proposed_symbols'][0]}:b'",
                        f"def test_case_3():\n    assert {bp['proposed_symbols'][0]}('') == '{bp['proposed_symbols'][0]}:'",
                    ]
                ),
                "criteria_mapping": bp["criteria_mapping"],
                "rationale": f"Spec tests for {bp['title']}",
            }
        return httpx.Response(200, json={"model": cfg.ai_model, "choices": [{"message": {"content": json.dumps(payload)}}], "usage": {"prompt_tokens": 100, "completion_tokens": 80}})

    import uuid

    uid = uuid.uuid4().hex[:8]
    allowed = validate_repository_identity("pallets/click")
    with get_db() as db:
        owner = UserRepository.create(db, username=f"ci_p11_13_{uid}", email=f"ci1113_{uid}@example.com", hashed_password=hash_password("Pass123456!"), role="operator")
        repo_row = RepositoryRegistry.upsert_allowlisted(
            db, slug=allowed.slug, owner_name=allowed.owner, repo_name=allowed.name, remote_url=allowed.canonical_url,
            language=allowed.language, package_manager="pip", test_runner=allowed.test_framework, license_spdx=allowed.expected_license_spdx,
        )
        snap = SnapshotRepository.create(db, repository_id=str(repo_row.id), git_ref="8.5.1", commit_sha=sha, package_version="8.5.1")
        store = ArtifactStore.from_settings(cfg)
        n_art = store.store_bytes(
            db, owner_id=str(owner.id), artifact_type="validation_log", logical_name="nodeids.txt",
            data="\n".join(f"tests/test_basic.py::test_base_{i}" for i in range(6)).encode("utf-8"), media_type="text/plain",
        )
        BaselineRepository.record(db, snapshot_id=str(snap.id), status="passed", install_cmd="pip install -e .", test_cmd="pytest", total_collected=6, passed=6, nodeids_artifact_id=str(n_art.id))
        proj = ProjectRepository.create(db, owner_id=str(owner.id), repository_id=str(repo_row.id), name="CI 5-Task", target_task_count=5)
        job = JobRepository.create(db, project_id=str(proj.id), owner_id=str(owner.id), snapshot_id=str(snap.id), stage_names=[s.stage_id for s in __import__("worker.dag", fromlist=["STAGE_DEFINITIONS"]).STAGE_DEFINITIONS])
        for st_name, m in (
            ("repo_acquisition", {"local_path": str(repo_dir), "repo_slug": "pallets/click"}),
            ("identity_verification", {"repo_slug": "pallets/click", "verified": True}),
            ("stable_commit_selection", {"snapshot_id": str(snap.id), "commit_sha": sha, "git_ref": "8.5.1"}),
            ("baseline_test_verification", {"passed": 6, "failed": 0, "nodeids_artifact_id": str(n_art.id)}),
        ):
            JobRepository.transition_stage(db, str(job.id), st_name, "running")
            JobRepository.transition_stage(db, str(job.id), st_name, "completed", metrics_json=m)
        db.commit()
        job_id = str(job.id)

    gw = LLMGateway(settings=cfg, transport=httpx.MockTransport(_transport))
    res = execute_generation_job(job_id, worker_id="ci-p11-13", settings=cfg, registry=_register_stages_1_to_12(gw))
    assert res["classification"] == "BLOCKED", json.dumps(res, indent=2)
    assert res["completed_stages"][-4:] == [
        "reference_patch_generation",
        "feature_test_generation",
        "regression_test_selection",
        "harbor_task_packaging",
    ]
    with get_db() as db:
        assert len(TaskRepository.list_patches_for_job(db, job_id)) == 5
        assert len(TaskRepository.list_test_suites_for_job(db, job_id)) == 5
        htasks = TaskRepository.list_harbor_tasks_for_job(db, job_id)
        assert len(htasks) == 5 and all(h.lint_passed and h.status == "packaged" for h in htasks)


def test_e2e_phases_11_to_13_five_tasks_ci_safe(tmp_path: Path, monkeypatch):
    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{tmp_path / 'p11_13_ci.db'}",
            "data_root": str(tmp_path / "var"),
            "harbor_output_root": str(tmp_path / "generated_tasks"),
            "jwt_secret_key": "p11-13-ci-jwt-secret-key-at-least-32-chars!!",
            "demo_mode": False,
            "ai_provider": "openai",
            "ai_model": "gpt-4o-mini",
            "ai_api_key": "sk-p11-13-ci",
            "discovery_candidate_oversample_count": 5,
            "discovery_min_candidates": 5,
            "discovery_target_task_count": 5,
            "discovery_duplicate_similarity_threshold": 0.45,
        }
    )
    configure_database(cfg)
    create_tables()
    try:
        repo_dir, sha = _seed_five_module_fixture_repo(tmp_path)
        _run_five_task_ci_safe_job(cfg, repo_dir, sha, monkeypatch)
    finally:
        dispose_database()
        reset_settings_cache()


def test_postgresql_alembic_0004_and_phases_11_to_13_live_stack(tmp_path: Path, monkeypatch):
    pg_url = os.environ.get("RTF_TEST_POSTGRES_URL")
    if not pg_url:
        pytest.skip("Set RTF_TEST_POSTGRES_URL to execute live PostgreSQL 16 + Alembic 0004 E2E check.")

    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": pg_url,
            "data_root": str(tmp_path / "pg_var"),
            "harbor_output_root": str(tmp_path / "generated_tasks"),
            "jwt_secret_key": "pg-0004-jwt-secret-key-at-least-32-chars!!",
            "demo_mode": False,
            "ai_provider": "openai",
            "ai_model": "gpt-4o-mini",
            "ai_api_key": "sk-pg-0004",
            "discovery_candidate_oversample_count": 5,
            "discovery_min_candidates": 5,
            "discovery_target_task_count": 5,
            "discovery_duplicate_similarity_threshold": 0.45,
        }
    )
    alembic_cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", pg_url)
    command.upgrade(alembic_cfg, "head")
    command.check(alembic_cfg)

    configure_database(cfg)
    try:
        repo_dir, sha = _seed_five_module_fixture_repo(tmp_path)
        _run_five_task_ci_safe_job(cfg, repo_dir, sha, monkeypatch)
    finally:
        dispose_database()
        reset_settings_cache()

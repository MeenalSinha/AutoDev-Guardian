"""E2E tests for Phase 15 DAG Stages 15 (task_quality_assessment) and 16 (diversity_verification)."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.artifacts import ArtifactStore
from core.config import load_settings, reset_settings_cache
from core.database import configure_database, create_tables, dispose_database, get_db
from core.repositories import (
    JobRepository,
    ProjectRepository,
    RepositoryRegistry,
    SnapshotRepository,
    TaskRepository,
    UserRepository,
)
from services.execution_runner import ContainerExecutionResult
from services.quality.mutation_tester import MutationTester
from tests.test_phase15_mutation_tester import _seed_pkg
from worker.coordinator import StageHandlerRegistry, execute_generation_job
from worker.dag import STAGE_DEFINITIONS
from worker.stage_handlers_phase15 import register_phase15_handlers


def test_stages_15_and_16_complete_through_coordinator_and_block_at_17(tmp_path: Path) -> None:
    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{(tmp_path / 'p15_e2e.db').as_posix()}",
            "data_root": (tmp_path / "data").as_posix(),
            "jwt_secret_key": "p15-e2e-jwt-secret-key-at-least-32chars!",
            "mutation_max_attempts_per_task": 2,
            "mutation_min_kill_rate": 0.60,
        }
    )
    configure_database(cfg)
    create_tables()

    try:
        repo_path, commit_sha = _seed_pkg(tmp_path)
        store = ArtifactStore.from_settings(cfg)
        with get_db() as db:
            u = UserRepository.create(db, username="e2e15", email="e2e15@example.com", hashed_password="x", role="operator")
            r = RepositoryRegistry.upsert_allowlisted(
                db, slug="pallets/click", owner_name="pallets", repo_name="click",
                remote_url="https://github.com/pallets/click.git", language="python",
                package_manager="pip", test_runner="pytest", license_spdx="BSD-3-Clause",
            )
            p = ProjectRepository.create(
                db, owner_id=str(u.id), repository_id=str(r.id), name="e2e15", target_task_count=5
            )
            s = SnapshotRepository.create(db, repository_id=str(r.id), git_ref="8.5.1", commit_sha=commit_sha, is_clean=True)
            j = JobRepository.create(
                db, project_id=str(p.id), owner_id=str(u.id), snapshot_id=str(s.id),
                stage_names=[sd.stage_id for sd in STAGE_DEFINITIONS],
            )
            for sname, m in (
                ("repo_acquisition", {"slug": "pallets/click", "local_path": str(repo_path)}),
                ("identity_verification", {"slug": "pallets/click"}),
                ("stable_commit_selection", {"commit_sha": commit_sha, "snapshot_id": str(s.id)}),
                ("baseline_test_verification", {"passed": 1}),
                ("repository_intelligence", {"index_id": "idx"}),
                ("feature_opportunity_discovery", {}),
                ("novelty_verification", {}),
                ("feature_spec_generation", {}),
                ("reference_patch_generation", {}),
                ("feature_test_generation", {}),
                ("regression_test_selection", {}),
                ("harbor_task_packaging", {"total_packaged": 5}),
                ("nop_validation", {"passed_count": 5}),
                ("oracle_validation", {"passed_count": 5}),
            ):
                JobRepository.transition_stage(db, str(j.id), sname, "running")
                JobRepository.transition_stage(db, str(j.id), sname, "completed", metrics_json=m)

            task_blueprints = [
                (
                    "core",
                    "core-envvar-prefix-map",
                    "Support prefix-scoped environment variable dictionary extraction",
                    "Parse CLICK_ prefixed environment entries into normalized uppercase configuration keys.",
                    "Implement `resolve_prefixed_env(env, prefix)` iterating items and filtering prefixes.",
                    (
                        "+def resolve_prefixed_env(env: dict[str, str], prefix: str) -> dict[str, str]:\n"
                        "+    out: dict[str, str] = {}\n"
                        "+    for key, val in env.items():\n"
                        "+        if key.startswith(prefix):\n"
                        "+            out[key[len(prefix):].lower()] = val.strip()\n"
                        "+    return out\n"
                    ),
                    (
                        "def test_env_prefix_mapping():\n"
                        "    from mini.mod_core import resolve_prefixed_env\n"
                        "    mapped = resolve_prefixed_env({'APP_HOST': ' localhost ', 'OTHER': '1'}, 'APP_')\n"
                        "    assert mapped == {'host': 'localhost'}\n"
                    ),
                    "tests/test_core.py::test_env_prefix_mapping",
                ),
                (
                    "shell_completion",
                    "shell-zsh-escape-tokens",
                    "Escape Zsh completion descriptions with safe quoting",
                    "Sanitize colon delimiters inside Zsh autocomplete help strings cleanly.",
                    "Implement `escape_zsh_help(text)` escaping colons and backslashes for shell output.",
                    (
                        "+def escape_zsh_help(text: str) -> str:\n"
                        "+    escaped = text.replace('\\\\', '\\\\\\\\').replace(':', '\\\\:')\n"
                        "+    return f\"'{escaped}'\"\n"
                    ),
                    (
                        "def test_zsh_colon_escaping():\n"
                        "    from mini.mod_shell_completion import escape_zsh_help\n"
                        "    rendered = escape_zsh_help('path:dir')\n"
                        "    assert rendered.endswith(\"path\\\\:dir'\")\n"
                    ),
                    "tests/test_shell_completion.py::test_zsh_colon_escaping",
                ),
                (
                    "types",
                    "types-clamped-int-range",
                    "Clamp integer option ranges safely with boundary telemetry",
                    "Coerce numeric strings into bounded integer intervals without throwing on clamp mode.",
                    "Create `BoundedRange` dataclass validating min/max bounds and clamping values.",
                    (
                        "+class BoundedRange:\n"
                        "+    def __init__(self, low: int, high: int) -> None:\n"
                        "+        self.low = low\n"
                        "+        self.high = high\n"
                        "+    def clamp(self, raw: int) -> int:\n"
                        "+        return max(self.low, min(self.high, raw))\n"
                    ),
                    (
                        "def test_bounded_range_clamp():\n"
                        "    from mini.mod_types import BoundedRange\n"
                        "    rng = BoundedRange(10, 20)\n"
                        "    assert (rng.clamp(3), rng.clamp(99)) == (10, 20)\n"
                    ),
                    "tests/test_types.py::test_bounded_range_clamp",
                ),
                (
                    "termui",
                    "termui-progress-eta-format",
                    "Format deterministic MM:SS countdown timers for terminal bars",
                    "Convert remaining seconds into fixed-width duration strings for progress displays.",
                    "Provide `format_eta(seconds)` dividing minutes/seconds with fallback placeholder.",
                    (
                        "+def format_eta(seconds: float) -> str:\n"
                        "+    whole = int(seconds) if seconds >= 0 else 0\n"
                        "+    mins, secs = divmod(whole, 60)\n"
                        "+    return f'{mins:02d}:{secs:02d}'\n"
                    ),
                    (
                        "def test_eta_mmss_formatting():\n"
                        "    from mini.mod_termui import format_eta\n"
                        "    assert format_eta(125.9) == '02:05'\n"
                        "    assert format_eta(-4.0) == '00:00'\n"
                    ),
                    "tests/test_termui.py::test_eta_mmss_formatting",
                ),
                (
                    "parser",
                    "parser-short-flag-cluster",
                    "Expand combined POSIX short flag clusters into separate tokens",
                    "Split grouped flags like -abc into individual switches during argv tokenization.",
                    "Implement generator-free tuple builder `split_flag_cluster(arg)` using list comprehension.",
                    (
                        "+def split_flag_cluster(token: str) -> list[str]:\n"
                        "+    if token.startswith('-') and not token.startswith('--') and len(token) > 2:\n"
                        "+        return [f'-{ch}' for ch in token[1:]]\n"
                        "+    return [token]\n"
                    ),
                    (
                        "def test_posix_cluster_expansion():\n"
                        "    from mini.mod_parser import split_flag_cluster\n"
                        "    assert split_flag_cluster('-xyz') == ['-x', '-y', '-z']\n"
                        "    assert split_flag_cluster('--help') == ['--help']\n"
                    ),
                    "tests/test_parser.py::test_posix_cluster_expansion",
                ),
            ]
            for sub, *_ in task_blueprints:
                mod_rel = f"src/mini/mod_{sub}.py"
                (repo_path / "src" / "mini" / f"mod_{sub}.py").write_text("x = 1\n", encoding="utf-8")
                import subprocess
                subprocess.run(["git", "add", "."], cwd=str(repo_path), check=True)
                subprocess.run(["git", "commit", "-m", f"prep {sub}"], cwd=str(repo_path), check=True)

            base_sha = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=str(repo_path), capture_output=True, text=True, check=True
            ).stdout.strip()
            s.commit_sha = base_sha
            st_sel = JobRepository.get_stage(db, str(j.id), "stable_commit_selection")
            assert st_sel is not None
            st_sel.metrics_json = {"commit_sha": base_sha, "snapshot_id": str(s.id)}

            for idx, (sub, slug_id, title, summary, spec_body, body_lines, t_code, nodeid) in enumerate(task_blueprints, start=1):
                mod_rel = f"src/mini/mod_{sub}.py"
                line_cnt = len(body_lines.strip().splitlines())
                diff_text = (
                    f"diff --git a/{mod_rel} b/{mod_rel}\n"
                    f"--- a/{mod_rel}\n+++ b/{mod_rel}\n"
                    f"@@ -1 +1,{1 + line_cnt} @@\n"
                    " x = 1\n"
                    + body_lines
                )
                cand = TaskRepository.create_candidate(
                    db, job_id=str(j.id), snapshot_id=str(s.id),
                    title=title, target_subsystem=f"click.{sub}",
                    task_type="feature", proposal_summary=summary,
                    target_files_json=[mod_rel], novelty_status="verified_novel", rank_score=0.92,
                )
                spec_b = f"# {title}\n\n{spec_body}\n".encode()
                spec_art = store.store_bytes(
                    db, owner_id=str(u.id), artifact_type="feature_spec",
                    logical_name=f"spec_{sub}.md", data=spec_b, project_id=str(p.id), job_id=str(j.id),
                )
                spec = TaskRepository.create_specification(
                    db, candidate_id=str(cand.id), version=1, instruction_md_artifact_id=str(spec_art.id),
                    leakage_check_passed=True, lint_status="passed", clarity_score=0.92,
                    immutable_locked=True, content_sha256=hashlib.sha256(spec_b).hexdigest(),
                )
                p_art = store.store_bytes(
                    db, owner_id=str(u.id), artifact_type="reference_patch",
                    logical_name=f"p_{sub}.diff", data=diff_text.encode(), project_id=str(p.id), job_id=str(j.id),
                )
                patch = TaskRepository.create_reference_patch(
                    db, spec_id=str(spec.id), snapshot_id=str(s.id), version=1, base_commit=base_sha,
                    patch_artifact_id=str(p_art.id), patch_sha256=hashlib.sha256(diff_text.encode()).hexdigest(),
                    git_apply_clean=True, sast_passed=True, verification_status="passed",
                    files_changed_json=[mod_rel], lines_added=line_cnt,
                )
                t_art = store.store_bytes(
                    db, owner_id=str(u.id), artifact_type="test_suite", logical_name=f"t_{sub}.json",
                    data=json.dumps({"test_files": {f"tests/test_{sub}.py": t_code}}).encode(),
                    project_id=str(p.id), job_id=str(j.id),
                )
                suite = TaskRepository.create_test_suite(
                    db, patch_id=str(patch.id), version=1,
                    fail_to_pass_json=[nodeid],
                    pass_to_pass_json=["tests/test_base.py::test_base"] * 5,
                    test_files_artifact_id=str(t_art.id), test_suite_sha256=hashlib.sha256(t_code.encode()).hexdigest(),
                    offline_policy_passed=True, differential_status="passed",
                )
                ht = TaskRepository.create_harbor_task(
                    db, job_id=str(j.id), candidate_id=str(cand.id), test_suite_id=str(suite.id),
                    task_slug=f"task-00{idx}-{slug_id}", task_version=1, base_commit=base_sha,
                    status="packaged", lint_passed=True, package_checksum_sha256=hashlib.sha256(sub.encode()).hexdigest(),
                )
                TaskRepository.record_validation_run(
                    db, harbor_task_id=str(ht.id), job_id=str(j.id), mode="nop",
                    harbor_version="0.25.0", cli_command="harbor run", status="passed", reward=0.0,
                )
                TaskRepository.record_validation_run(
                    db, harbor_task_id=str(ht.id), job_id=str(j.id), mode="oracle",
                    harbor_version="0.25.0", cli_command="harbor run", status="passed", reward=1.0,
                )
            job_id = str(j.id)
            db.commit()

        # Controlled deterministic runner returning killed JUnit XML without requiring Docker image pull
        class _DeterministicKilledRunner:
            def run_command(self, **kwargs):
                res = ContainerExecutionResult(
                    classification="SUCCESS",
                    exit_code=0,
                    stdout="__RTF_MUTANT_RC__=1\n",
                    stderr="",
                    duration_sec=0.5,
                    execution_run_id="exec-mut-1",
                )
                xml = b'<testsuite tests="2" failures="1" errors="0" skipped="0"></testsuite>'
                return res, {"_rtf_mutant_junit.xml": xml}

        tester = MutationTester(settings=cfg, execution_runner=_DeterministicKilledRunner())
        reg = StageHandlerRegistry()
        for sd in STAGE_DEFINITIONS[:14]:
            reg.register(sd.stage_id, lambda ctx: None)
        register_phase15_handlers(reg, mutation_tester=tester)

        out = execute_generation_job(job_id, worker_id="w15", settings=cfg, registry=reg)
        assert out["classification"] == "BLOCKED", json.dumps(out, indent=2)
        assert out["completed_stages"] == ["task_quality_assessment", "diversity_verification"]

        with get_db() as db:
            qrs = TaskRepository.list_quality_reports_for_job(db, job_id)
            assert len(qrs) == 5
            assert all(q.verdict == "accepted" for q in qrs)
            assert all(q.selection_status == "selected" for q in qrs)
            assert all(q.mutation_kill_rate == 1.0 for q in qrs)
            hts = TaskRepository.list_harbor_tasks_for_job(db, job_id)
            assert all(ht.is_final_selected is True for ht in hts)
    finally:
        dispose_database()
        reset_settings_cache()

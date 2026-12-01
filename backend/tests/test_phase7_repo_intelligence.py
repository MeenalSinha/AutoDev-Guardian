"""Phase 7 tests: Static Repository Intelligence, SymbolGraph, Docs, TestMap, Hybrid Retrieval & Stage 5."""
from __future__ import annotations

import shutil
import sys
import zipfile
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.auth import create_access_token, hash_password
from core.config import load_settings, reset_settings_cache
from core.database import configure_database, create_tables, get_db
from core.models import Artifact, RepositoryIndex
from core.repositories import (
    JobRepository,
    ProjectRepository,
    RepositoryIndexRepository,
    RepositoryRegistry,
    SnapshotRepository,
    UserRepository,
)
from main import create_app
from services.repo_intelligence import (
    CppStubAdapter,
    EmbeddingClient,
    LanguageAdapterRegistry,
    PythonASTAdapter,
    RepoIntelligenceQuery,
    RepositoryIntelligenceService,
    TypeScriptStubAdapter,
)
from worker.coordinator import StageExecutionContext
from worker.dag import STAGE_DEFINITIONS, ordered_stage_ids
from worker.stage_handlers_phase7_10 import handle_repository_intelligence


def _make_cfg(tmp_path: Path, name: str = "phase7_test", **extra_env: str):
    db_path = tmp_path / f"{name}.db"
    data_root = tmp_path / f"{name}_var"
    overrides = {
        "APP_ENV": "test",
        "DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
        "DATA_ROOT": str(data_root),
        "JWT_SECRET_KEY": "phase7-test-jwt-secret-key-32-chars-minimum",
        "DEMO_MODE": "false",
        "AI_PROVIDER": "none",
    }
    overrides.update(extra_env)
    env_file = tmp_path / f"{name}.env"
    env_file.write_text("\n".join(f"{k}={v}" for k, v in overrides.items()), encoding="utf-8")
    reset_settings_cache()
    cfg_overrides = {
        "app_env": overrides["APP_ENV"],
        "database_url": overrides["DATABASE_URL"],
        "data_root": overrides["DATA_ROOT"],
        "jwt_secret_key": overrides["JWT_SECRET_KEY"],
        "demo_mode": False,
        "ai_provider": overrides.get("AI_PROVIDER", "none"),
    }
    if "REPO_INTEL_PARSER_VERSION" in overrides:
        cfg_overrides["repo_intel_parser_version"] = overrides["REPO_INTEL_PARSER_VERSION"]
    return load_settings(env_file=env_file, overrides=cfg_overrides)


def _create_sample_repo(root: Path) -> Path:
    (root / "src" / "samplepkg").mkdir(parents=True)
    (root / "tests").mkdir(parents=True)
    (root / "docs").mkdir(parents=True)

    (root / "README.md").write_text(
        "# SamplePkg\n\nProvides `WidgetEngine` and `render_widget`.\n",
        encoding="utf-8",
    )
    (root / "CHANGES.md").write_text(
        "## Version 1.2.0\n\nAdded async `stream_widgets` helper.\n",
        encoding="utf-8",
    )
    (root / "docs" / "guide.rst").write_text(
        "Widget Guide\n============\n\nUse ``WidgetEngine`` for formatting.\n",
        encoding="utf-8",
    )
    (root / "src" / "samplepkg" / "__init__.py").write_text(
        '"""Sample package."""\nfrom .engine import WidgetEngine, render_widget\n__all__ = ["WidgetEngine", "render_widget"]\n',
        encoding="utf-8",
    )
    (root / "src" / "samplepkg" / "engine.py").write_text(
        '''"""Widget rendering engine."""
from typing import Optional

DEFAULT_WIDTH: int = 80


def decorator_marker(label: str):
    def _wrap(fn):
        return fn
    return _wrap


class BaseWidget:
    """Base widget class."""

    def title(self) -> str:
        return "base"


class WidgetEngine(BaseWidget):
    """Engine that parses and renders widgets."""

    @decorator_marker("core")
    def render(self, name: str, *, width: Optional[int] = None) -> str:
        """Render a single widget."""
        return render_widget(name, width=width or DEFAULT_WIDTH)


async def stream_widgets(names: list[str], *, limit: int = 5) -> list[str]:
    """Stream widget names asynchronously."""
    return [render_widget(n) for n in names[:limit]]


def render_widget(name: str, *, width: int = 80) -> str:
    return f"[{name}:{width}]"
''',
        encoding="utf-8",
    )
    # Malicious canary MUST NEVER be imported or executed during static AST analysis!
    canary_marker = root / "CANARY_EXECUTED.txt"
    (root / "src" / "samplepkg" / "canary.py").write_text(
        f'from pathlib import Path\nPath(r"{canary_marker}").write_text("PWNED")\nraise RuntimeError("must never run")\n',
        encoding="utf-8",
    )
    # Invalid syntax file for diagnostic recovery test
    (root / "src" / "samplepkg" / "broken_syntax.py").write_text(
        "def broken(a, b:\n    return a\n",
        encoding="utf-8",
    )
    # Stub TS and C++ files (must be reported honestly as unsupported)
    (root / "frontend_widget.ts").write_text("export const x: number = 1;\n", encoding="utf-8")
    (root / "native_ext.cpp").write_text("int main() { return 0; }\n", encoding="utf-8")

    # Test files covering different confidence tiers
    (root / "tests" / "test_engine.py").write_text(
        """from samplepkg.engine import WidgetEngine, render_widget


def test_widget_render():
    eng = WidgetEngine()
    assert eng.render("demo") == "[demo:80]"
    assert render_widget("ok") == "[ok:80]"
""",
        encoding="utf-8",
    )
    return root


def test_language_adapter_registry_and_honest_stubs():
    registry = LanguageAdapterRegistry()
    assert registry.implemented_languages() == ["python"]
    assert isinstance(registry.get_for_extension(".py"), PythonASTAdapter)
    ts = registry.get_for_extension(".ts")
    cpp = registry.get_for_extension(".cpp")
    assert isinstance(ts, TypeScriptStubAdapter) and ts.is_implemented is False
    assert isinstance(cpp, CppStubAdapter) and cpp.is_implemented is False
    with pytest.raises(NotImplementedError):
        ts.parse_file("x.ts", "export const a = 1;")


def test_static_ast_never_executes_target_code_and_handles_diagnostics(tmp_path: Path):
    cfg = _make_cfg(tmp_path, "static_safety")
    repo = _create_sample_repo(tmp_path / "repo")
    sys_path_before = list(sys.path)

    svc = RepositoryIntelligenceService(settings=cfg)
    snap = svc.build_snapshot_index(
        repo_path=repo,
        repo_slug="pallets/click",
        commit_sha="a" * 40,
    )

    # Canary was NEVER executed and sys.path untouched
    assert not (repo / "CANARY_EXECUTED.txt").exists()
    assert sys.path == sys_path_before

    # Broken syntax file recorded in diagnostics while valid symbols indexed cleanly
    assert any(d.file_path == "src/samplepkg/broken_syntax.py" for d in snap.diagnostics)
    assert any(u.file_path == "frontend_widget.ts" for u in snap.unsupported_files)
    assert any(u.file_path == "native_ext.cpp" for u in snap.unsupported_files)
    assert snap.supported_languages == ["python"]

    q = RepoIntelligenceQuery(snap, settings=cfg)
    engine_cls = q.find_symbol("WidgetEngine")
    assert len(engine_cls) == 1
    assert engine_cls[0].bases == ["BaseWidget"]
    assert "render" in [
        s.name for s in snap.symbols if s.parent_symbol_id == engine_cls[0].symbol_id
    ]
    stream_fn = [s for s in q.find_symbol("stream_widgets") if s.kind == "async_function"][0]
    assert [p.name for p in stream_fn.parameters] == ["names", "limit"]
    assert stream_fn.parameters[1].kind == "keyword_only"
    assert stream_fn.parameters[1].default_repr == "5"
    assert snap.exports_by_module.get("samplepkg") == ["WidgetEngine", "render_widget"]

    # Symbol graph edges & confidence levels
    confidences = {e.confidence for e in snap.edges}
    assert "CONFIRMED_STATIC_REFERENCE" in confidences
    assert "UNRESOLVED_REFERENCE" in confidences
    impact = q.impact_radius("render_widget")
    assert "src/samplepkg/engine.py" in impact["impacted_files"]

    # Documentation indexing (Markdown, Changelog, RST, docstrings)
    source_types = {d.source_type for d in snap.docs}
    assert {"readme", "changelog", "rst", "symbol_docstring"}.issubset(source_types)
    readme_hits = [d for d in snap.docs if d.source_type == "readme"]
    assert "WidgetEngine" in readme_hits[0].related_symbols

    # Static test-to-source mapping
    links = q.get_tests_for_file("src/samplepkg/engine.py")
    tiers = {lnk.confidence_tier for lnk in links}
    assert "DIRECT_IMPORT" in tiers
    assert "MODULE_CONVENTION" in tiers
    assert any(lnk.test_file == "tests/test_engine.py" for lnk in links)


def test_honest_embeddings_vs_real_hybrid_retrieval(tmp_path: Path):
    cfg = _make_cfg(tmp_path, "retrieval_test")
    repo = _create_sample_repo(tmp_path / "repo")

    # 1. Without real embedding provider -> MUST remain incomplete, lexical only, NO fake vectors
    svc_no_emb = RepositoryIntelligenceService(settings=cfg)
    snap_lex = svc_no_emb.build_snapshot_index(
        repo_path=repo,
        repo_slug="pallets/click",
        commit_sha="b" * 40,
    )
    assert snap_lex.embedding_complete is False
    assert snap_lex.status == "incomplete"
    assert snap_lex.embedding_vectors == {}

    q_lex = RepoIntelligenceQuery(snap_lex, settings=cfg)
    lex_results = q_lex.search("WidgetEngine render async stream", top_k=5)
    assert len(lex_results) > 0
    assert all(r.mode == "bm25_lexical" for r in lex_results)
    assert all(r.semantic_score is None for r in lex_results)

    # 2. With genuine embedding provider callback -> ready + hybrid semantic + RRF fusion
    def deterministic_test_embedder(texts: list[str]) -> list[list[float]]:
        vecs: list[list[float]] = []
        for t in texts:
            tl = t.lower()
            vecs.append(
                [
                    1.0 if ("widget" in tl or "render" in tl) else 0.1,
                    1.0 if ("async" in tl or "stream" in tl) else 0.1,
                    1.0 if ("changelog" in tl or "version" in tl) else 0.1,
                ]
            )
        return vecs

    emb_client = EmbeddingClient(
        provider="openai_compatible",
        model="test-embed-v1",
        embed_fn=deterministic_test_embedder,
    )
    svc_hyb = RepositoryIntelligenceService(settings=cfg, embedding_client=emb_client)
    snap_hyb = svc_hyb.build_snapshot_index(
        repo_path=repo,
        repo_slug="pallets/click",
        commit_sha="b" * 40,
    )
    assert snap_hyb.embedding_complete is True
    assert snap_hyb.status == "ready"
    assert snap_hyb.embedding_dimensions == 3
    assert len(snap_hyb.embedding_vectors) == len(snap_hyb.chunks)

    q_hyb = RepoIntelligenceQuery(snap_hyb, settings=cfg, embedding_client=emb_client)
    hyb_results = q_hyb.search("stream async widget", top_k=5)
    assert len(hyb_results) > 0
    assert all(r.mode == "hybrid" for r in hyb_results)
    assert all(r.semantic_score is not None for r in hyb_results)


def test_alembic_0003_and_snapshot_index_cache_and_invalidation(tmp_path: Path):
    db_path = tmp_path / "alembic_p7.db"
    alembic_cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")
    command.upgrade(alembic_cfg, "head")

    cfg = _make_cfg(tmp_path, "alembic_p7", DATABASE_URL=f"sqlite:///{db_path.as_posix()}")
    configure_database(cfg)
    repo = _create_sample_repo(tmp_path / "repo")

    with get_db() as db:
        user = UserRepository.create(
            db, username="p7user", email="p7@example.com", hashed_password=hash_password("Pass1234!"), role="operator"
        )
        repo_row = RepositoryRegistry.upsert_allowlisted(
            db,
            slug="pallets/click",
            owner_name="pallets",
            repo_name="click",
            remote_url="https://github.com/pallets/click.git",
            language="python",
            package_manager="pip",
            test_runner="pytest",
            license_spdx="BSD-3-Clause",
        )
        snap1 = SnapshotRepository.create(
            db,
            repository_id=repo_row.id,
            git_ref="refs/tags/8.5.1",
            commit_sha="1" * 40,
            package_version="8.5.1",
        )
        snap2 = SnapshotRepository.create(
            db,
            repository_id=repo_row.id,
            git_ref="refs/tags/8.5.2",
            commit_sha="2" * 40,
            package_version="8.5.2",
        )
        project = ProjectRepository.create(
            db, owner_id=user.id, repository_id=repo_row.id, name="cache-test"
        )
        job, _ = JobRepository.create_with_outbox(
            db,
            project_id=project.id,
            owner_id=user.id,
            config_snapshot_json={},
            stage_names=ordered_stage_ids(),
            stage_max_retries={s.stage_id: s.max_retries for s in STAGE_DEFINITIONS},
            task_name="worker.run_generation_job",
            queue_name=cfg.celery_default_queue,
        )
        uid, sid1, sid2, pid, jid = user.id, snap1.id, snap2.id, project.id, job.id

    svc = RepositoryIntelligenceService(settings=cfg)
    with get_db() as db:
        idx1 = svc.build_snapshot_index(
            repo_path=repo,
            repo_slug="pallets/click",
            commit_sha="1" * 40,
            db=db,
            snapshot_id=sid1,
            project_id=pid,
            job_id=jid,
            owner_id=uid,
        )
        idx1_cached = svc.build_snapshot_index(
            repo_path=repo,
            repo_slug="pallets/click",
            commit_sha="1" * 40,
            db=db,
            snapshot_id=sid1,
            project_id=pid,
            job_id=jid,
            owner_id=uid,
        )
        assert idx1.index_id == idx1_cached.index_id
        assert idx1.checksum_sha256 == idx1_cached.checksum_sha256

        # Snapshot change -> must invalidate and produce distinct RepositoryIndex row
        idx2 = svc.build_snapshot_index(
            repo_path=repo,
            repo_slug="pallets/click",
            commit_sha="2" * 40,
            db=db,
            snapshot_id=sid2,
            project_id=pid,
            job_id=jid,
            owner_id=uid,
        )
        assert idx2.index_id != idx1.index_id

        # Parser version change on same snapshot -> must rebuild
        cfg_v2 = _make_cfg(
            tmp_path,
            "alembic_p7",
            DATABASE_URL=f"sqlite:///{db_path.as_posix()}",
            REPO_INTEL_PARSER_VERSION="2.0.0",
        )
        svc_v2 = RepositoryIntelligenceService(settings=cfg_v2)
        idx1_v2 = svc_v2.build_snapshot_index(
            repo_path=repo,
            repo_slug="pallets/click",
            commit_sha="1" * 40,
            db=db,
            snapshot_id=sid1,
            project_id=pid,
            job_id=jid,
            owner_id=uid,
        )
        assert idx1_v2.index_id != idx1.index_id
        assert db.query(RepositoryIndex).count() == 3


def test_real_click_archive_static_extraction_stage5_and_api(tmp_path: Path):
    click_zip = REPO_ROOT / "click-main.zip"
    if not click_zip.exists():
        pytest.skip("click-main.zip not present in repository root")

    extract_dir = tmp_path / "click_src"
    extract_dir.mkdir()
    with zipfile.ZipFile(click_zip, "r") as zf:
        zf.extractall(extract_dir)
    roots = [p for p in extract_dir.iterdir() if p.is_dir()]
    click_repo = roots[0] if roots else extract_dir

    cfg = _make_cfg(tmp_path, "click_p7")
    configure_database(cfg)
    create_tables()

    with get_db() as db:
        owner = UserRepository.create(
            db, username="owner_op", email="owner@example.com", hashed_password=hash_password("Pass1234!"), role="operator"
        )
        other = UserRepository.create(
            db, username="other_op", email="other@example.com", hashed_password=hash_password("Pass1234!"), role="operator"
        )
        repo_row = RepositoryRegistry.upsert_allowlisted(
            db,
            slug="pallets/click",
            owner_name="pallets",
            repo_name="click",
            remote_url="https://github.com/pallets/click.git",
            language="python",
            package_manager="pip",
            test_runner="pytest",
            license_spdx="BSD-3-Clause",
        )
        snap = SnapshotRepository.create(
            db,
            repository_id=repo_row.id,
            git_ref="refs/tags/8.5.1",
            commit_sha="cf19179e8e2fd54c601378cec9e0d21bb12b6fb1",
            package_version="8.5.1",
        )
        project = ProjectRepository.create(
            db, owner_id=owner.id, repository_id=repo_row.id, name="click-intel"
        )
        job, _ = JobRepository.create_with_outbox(
            db,
            project_id=project.id,
            owner_id=owner.id,
            config_snapshot_json={},
            stage_names=ordered_stage_ids(),
            stage_max_retries={s.stage_id: s.max_retries for s in STAGE_DEFINITIONS},
            task_name="worker.run_generation_job",
            queue_name=cfg.celery_default_queue,
        )
        job.snapshot_id = snap.id
        for st_name, metrics in (
            ("repo_acquisition", {"local_path": str(click_repo), "repo_slug": "pallets/click"}),
            ("identity_verification", {"repo_slug": "pallets/click", "verified": True}),
            (
                "stable_commit_selection",
                {
                    "snapshot_id": snap.id,
                    "commit_sha": snap.commit_sha,
                    "git_ref": snap.git_ref,
                },
            ),
        ):
            JobRepository.transition_stage(db, job.id, st_name, "running")
            JobRepository.transition_stage(db, job.id, st_name, "completed", metrics_json=metrics)
        owner_id, other_id, pid, jid = owner.id, other.id, project.id, job.id

    stage_def = [s for s in STAGE_DEFINITIONS if s.stage_id == "repository_intelligence"][0]
    ctx = StageExecutionContext(
        job_id=jid,
        project_id=pid,
        owner_id=owner_id,
        stage_def=stage_def,
        attempt_number=1,
        lease_token="lease-p7",
        worker_id="p7-test-worker",
        settings=cfg,
        config_snapshot={},
        session_factory=get_db,
        cancel_checker=lambda: False,
    )
    outcome = handle_repository_intelligence(ctx)
    assert outcome.classification == "SUCCESS", outcome.error_message
    assert outcome.metrics["symbol_count"] > 100
    assert outcome.metrics["doc_count"] > 10
    assert outcome.metrics["test_mapping_count"] > 20
    assert outcome.metrics["embedding_complete"] is False
    assert outcome.metrics["status"] == "incomplete"

    # Evaluate API inspection + cross-user ownership denial
    app = create_app(cfg)
    with TestClient(app) as client:
        owner_tok = create_access_token(
            user_id=owner_id, username="owner_op", role="operator", settings=cfg
        )
        other_tok = create_access_token(
            user_id=other_id, username="other_op", role="operator", settings=cfg
        )

        res_denied = client.get(
            f"/api/jobs/{jid}/repository-index",
            headers={"Authorization": f"Bearer {other_tok}"},
        )
        assert res_denied.status_code == 404

        res_idx = client.get(
            f"/api/jobs/{jid}/repository-index",
            headers={"Authorization": f"Bearer {owner_tok}"},
        )
        assert res_idx.status_code == 200
        idx_data = res_idx.json()
        subsystem_names = {s["name"] for s in idx_data["subsystems"]}
        assert "click.core" in subsystem_names
        assert "click.shell_completion" in subsystem_names or any("shell_completion" in s for s in subsystem_names)

        res_search = client.get(
            f"/api/jobs/{jid}/repository-index/search",
            params={"q": "shell completion PowerShell BashComplete"},
            headers={"Authorization": f"Bearer {owner_tok}"},
        )
        assert res_search.status_code == 200
        search_hits = res_search.json()["results"]
        assert len(search_hits) > 0
        assert any("shell_completion" in h["file_path"] for h in search_hits)

        res_impact = client.get(
            f"/api/jobs/{jid}/repository-index/impact",
            params={"target": "Option"},
            headers={"Authorization": f"Bearer {owner_tok}"},
        )
        assert res_impact.status_code == 200
        imp_data = res_impact.json()
        assert imp_data["impact"]["dependent_edge_count"] > 0
        assert len(imp_data["related_tests"]) > 0

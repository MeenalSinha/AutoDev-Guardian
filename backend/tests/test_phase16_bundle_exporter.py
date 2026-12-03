"""Tests for Phase 16 BundleExporter: profiles, deterministic ZIP, round-trip SHA256, secret gate & DB persistence."""
from __future__ import annotations

import hashlib
import json
import sys
import zipfile
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.artifacts import ArtifactStore
from core.config import load_settings, reset_settings_cache
from core.database import configure_database, create_tables, dispose_database, get_db
from core.repositories import EvidenceBundleRepository, TaskRepository
from services.bundle_exporter import BundleExporter, BundleExportError
from tests.test_phase16_evidence_reporter import seed_complete_validated_job


def test_bundle_exporter_profiles_round_trip_and_copy_redaction(tmp_path: Path) -> None:
    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{(tmp_path / 'p16_exp.db').as_posix()}",
            "data_root": (tmp_path / "data").as_posix(),
            "jwt_secret_key": "p16-exp-jwt-secret-key-at-least-32chars!",
        }
    )
    configure_database(cfg)
    create_tables()
    try:
        job_id = seed_complete_validated_job(cfg, inject_secret_in_log=True)
        exporter = BundleExporter(settings=cfg)

        with get_db() as db:
            out_rev = exporter.export_job_bundle(db, job_id=job_id, export_profile="reviewer")
            out_pub = exporter.export_job_bundle(db, job_id=job_id, export_profile="public")
            db.commit()
            assert out_rev.bundle.version == 1
            assert out_pub.bundle.version == 2
            assert out_rev.round_trip_verified is True
            assert out_pub.round_trip_verified is True
            assert out_rev.secret_scan.passed is True
            assert out_rev.secret_scan.redacted_files >= 1

            # Verify internal ValidationRun artifact was NOT mutated in place (copy-only redaction)
            tasks = TaskRepository.list_harbor_tasks_for_job(db, job_id)
            nop_vr = next(
                v for v in TaskRepository.list_validation_runs_for_task(db, str(tasks[0].id)) if v.mode == "nop"
            )
            store = ArtifactStore.from_settings(cfg)
            _, orig_bytes = store.retrieve_bytes(
                db, str(nop_vr.result_json_artifact_id), actor_user_id="sys", is_admin=True
            )
            assert b"ghp_" in orig_bytes

        # Inspect reviewer ZIP: deterministic timestamps + clean SHA256SUMS + redacted copy
        with zipfile.ZipFile(out_rev.export_zip_path, "r") as zf:
            infos = zf.infolist()
            assert all(i.date_time == (1980, 1, 1, 0, 0, 0) for i in infos)
            names = [i.filename for i in infos]
            assert "JOB_EVIDENCE.json" in names
            assert "VALIDATION_REPORT.md" in names
            assert "SHA256SUMS.json" in names
            assert "evidence/diversity/DIVERSITY_REPORT.json" in names
            assert any("harbor_tasks/task-001-core/instruction.md" == n for n in names)
            sums = json.loads(zf.read("SHA256SUMS.json").decode("utf-8"))
            for rel, exp_sha in sums["files"].items():
                assert hashlib.sha256(zf.read(rel)).hexdigest() == exp_sha
            val_copy = zf.read("evidence/validation/task-001-core_nop_a1_result.json")
            assert b"ghp_" not in val_copy

        # Inspect public ZIP: omits internal validation/diversity/call logs
        with zipfile.ZipFile(out_pub.export_zip_path, "r") as zf:
            pub_names = zf.namelist()
            assert not any(n.startswith("evidence/validation/") for n in pub_names)
            pub_ev = json.loads(zf.read("JOB_EVIDENCE.json").decode("utf-8"))
            assert pub_ev["llm_usage"]["calls"] == []

        # Restart simulation: dispose DB & reload persisted EvidenceBundle records
        dispose_database()
        configure_database(cfg)
        with get_db() as db:
            rows = EvidenceBundleRepository.list_for_job(db, job_id)
            assert len(rows) == 2
            assert rows[0].archive_sha256 == out_pub.archive_sha256
    finally:
        dispose_database()
        reset_settings_cache()


def test_bundle_exporter_rejects_path_traversal_and_size_limits(tmp_path: Path) -> None:
    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{(tmp_path / 'p16_lim.db').as_posix()}",
            "data_root": (tmp_path / "data").as_posix(),
            "jwt_secret_key": "p16-lim-jwt-secret-key-at-least-32chars!",
            "evidence_max_file_count": 12,
        }
    )
    configure_database(cfg)
    create_tables()
    try:
        job_id = seed_complete_validated_job(cfg)
        exporter = BundleExporter(settings=cfg)
        with pytest.raises(BundleExportError):
            exporter._validate_arcname("../etc/passwd")
        with get_db() as db:
            with pytest.raises(BundleExportError, match="evidence_max_file_count"):
                exporter.export_job_bundle(db, job_id=job_id)
    finally:
        dispose_database()
        reset_settings_cache()


def test_bundle_exporter_deterministic_identical_archives(tmp_path: Path) -> None:
    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{(tmp_path / 'p16_det.db').as_posix()}",
            "data_root": (tmp_path / "data").as_posix(),
            "jwt_secret_key": "p16-det-jwt-secret-key-at-least-32chars!",
        }
    )
    configure_database(cfg)
    create_tables()
    try:
        job_id = seed_complete_validated_job(cfg, inject_secret_in_log=False)
        exporter = BundleExporter(settings=cfg)
        with get_db() as db:
            first = exporter.export_job_bundle(db, job_id=job_id, export_profile="reviewer")
            second = exporter.export_job_bundle(db, job_id=job_id, export_profile="reviewer")
            db.commit()
            assert first.archive_sha256 == second.archive_sha256
            assert first.archive_size_bytes == second.archive_size_bytes
            assert first.export_zip_path.read_bytes() == second.export_zip_path.read_bytes()
    finally:
        dispose_database()
        reset_settings_cache()

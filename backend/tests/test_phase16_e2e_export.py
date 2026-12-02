"""E2E tests for Phase 16 DAG Stages 17 (validated_package_assembly) & 18 (evidence_reports_generation)."""
from __future__ import annotations

import hashlib
import json
import sys
import zipfile
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.artifacts import ArtifactStore
from core.config import load_settings, reset_settings_cache
from core.database import configure_database, create_tables, dispose_database, get_db
from core.repositories import EvidenceBundleRepository, JobRepository
from tests.test_phase16_evidence_reporter import seed_complete_validated_job
from worker.coordinator import StageHandlerRegistry, execute_generation_job
from worker.dag import STAGE_DEFINITIONS
from worker.stage_handlers_phase16 import register_phase16_handlers


def test_stages_17_and_18_complete_full_job_through_coordinator(tmp_path: Path) -> None:
    cfg = load_settings(
        overrides={
            "app_env": "test",
            "database_url": f"sqlite:///{(tmp_path / 'p16_e2e.db').as_posix()}",
            "data_root": (tmp_path / "data").as_posix(),
            "jwt_secret_key": "p16-e2e-jwt-secret-key-at-least-32chars!",
        }
    )
    configure_database(cfg)
    create_tables()
    try:
        job_id = seed_complete_validated_job(cfg, inject_secret_in_log=True)
        reg = StageHandlerRegistry()
        for sd in STAGE_DEFINITIONS[:16]:
            reg.register(sd.stage_id, lambda ctx: None)
        register_phase16_handlers(reg)

        out = execute_generation_job(job_id, worker_id="w16", settings=cfg, registry=reg)
        assert out["classification"] == "SUCCESS", json.dumps(out, indent=2)
        assert out["status"] == "completed"
        assert out["completed_stages"] == ["validated_package_assembly", "evidence_reports_generation"]

        with get_db() as db:
            job = JobRepository.get(db, job_id)
            assert job is not None and job.status == "completed"
            bundles = EvidenceBundleRepository.list_for_job(db, job_id)
            assert len(bundles) == 1
            b = bundles[0]
            assert b.status == "final"
            assert b.archive_sha256 is not None
            assert b.secret_scan_report_json.get("passed") is True

            store = ArtifactStore.from_settings(cfg)
            _, zip_bytes = store.retrieve_bytes(
                db, str(b.bundle_artifact_id), actor_user_id=str(job.owner_id), is_admin=True
            )
            assert hashlib.sha256(zip_bytes).hexdigest() == b.archive_sha256

        # Re-open stored ZIP bytes & verify every member matches SHA256SUMS.json
        zip_copy = tmp_path / "verify_out.zip"
        zip_copy.write_bytes(zip_bytes)
        with zipfile.ZipFile(zip_copy, "r") as zf:
            sums = json.loads(zf.read("SHA256SUMS.json").decode("utf-8"))
            assert sums["file_count"] == len(sums["files"])
            for rel, sha in sums["files"].items():
                assert hashlib.sha256(zf.read(rel)).hexdigest() == sha
    finally:
        dispose_database()
        reset_settings_cache()

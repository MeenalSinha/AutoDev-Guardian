"""Phase 16 BundleExporter: deterministic ZIP packaging, SHA256SUMS, secret gate & round-trip verify."""
from __future__ import annotations

import hashlib
import io
import json
import os
import posixpath
import shutil
import tarfile
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Optional

from sqlalchemy.orm import Session

from core.artifacts import ArtifactStore
from core.config import Settings, get_settings
from core.models import Artifact, EvidenceBundle, HarborTask
from core.path_manager import PathManager, PathSecurityError
from core.repositories import EvidenceBundleRepository, JobRepository, TaskRepository
from services.evidence_reporter import EvidenceReportResult, EvidenceReporter
from services.secret_scanner import SecretScanBlockedError, SecretScanReport, SecretScanner


class BundleExportError(RuntimeError):
    """Raised on bundle boundary, profile, limit, or round-trip verification failures."""


@dataclass
class BundleExportOutcome:
    bundle: EvidenceBundle
    export_zip_path: Path
    archive_sha256: str
    archive_size_bytes: int
    file_count: int
    secret_scan: SecretScanReport
    round_trip_verified: bool


class BundleExporter:
    """Builds verifiable, deterministic, secret-scanned evidence ZIP bundles."""

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        reporter: Optional[EvidenceReporter] = None,
        scanner: Optional[SecretScanner] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.reporter = reporter or EvidenceReporter(settings=self.settings)
        self.scanner = scanner or SecretScanner(settings=self.settings)
        self.path_manager = PathManager.from_settings(self.settings)

    def _validate_arcname(self, raw_path: str) -> str:
        if not raw_path or "\x00" in raw_path or "\\" in raw_path:
            raise BundleExportError(f"Unsafe archive member path '{raw_path}'.")
        rel = raw_path
        if rel.startswith("/"):
            raise BundleExportError(f"Absolute archive member path rejected '{raw_path}'.")
        while rel.startswith("./"):
            rel = rel[2:]
        if not rel or ":" in rel.split("/")[0]:
            raise BundleExportError(f"Unsafe or drive-prefixed archive path '{raw_path}'.")
        raw_parts = PurePosixPath(rel).parts
        if ".." in raw_parts:
            raise BundleExportError(f"Path traversal rejected in archive path '{raw_path}'.")
        norm = posixpath.normpath(rel)
        parts = PurePosixPath(norm).parts
        if not parts or ".." in parts or norm.startswith("/"):
            raise BundleExportError(f"Path traversal rejected in archive path '{raw_path}'.")
        if len(norm) > int(self.settings.evidence_max_path_length):
            raise BundleExportError(
                f"Archive path exceeds max length ({len(norm)} > {self.settings.evidence_max_path_length}): {norm}"
            )
        if len(parts) > int(self.settings.evidence_max_nesting_depth):
            raise BundleExportError(
                f"Archive nesting depth exceeds limit ({len(parts)} > {self.settings.evidence_max_nesting_depth}): {norm}"
            )
        return norm

    def _write_staged_bytes(self, staging_root: Path, rel_path: str, data: bytes) -> None:
        norm = self._validate_arcname(rel_path)
        if len(data) > int(self.settings.evidence_max_artifact_bytes):
            raise BundleExportError(
                f"Artifact '{norm}' size ({len(data)} bytes) exceeds evidence_max_artifact_bytes "
                f"({self.settings.evidence_max_artifact_bytes})."
            )
        dest = self.path_manager.resolve_within(staging_root, norm, allow_symlinks=False)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)

    def _extract_tar_gz_safely(self, archive_bytes: bytes, dest_root: Path, rel_prefix: str) -> int:
        """Extract inspectable Harbor task files (excluding bulk environment/repo) + store tarball."""
        extracted = 0
        self._write_staged_bytes(dest_root, f"{rel_prefix}/package.tar.gz", archive_bytes)
        extracted += 1
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tf:
            for member in tf.getmembers():
                if member.issym() or member.islnk() or member.isdev():
                    raise BundleExportError(
                        f"Refusing symlink/special tar entry '{member.name}' in Harbor package."
                    )
                if not member.isfile():
                    continue
                clean_member = member.name.replace("\\", "/").lstrip("./")
                if clean_member.startswith("environment/repo/"):
                    fileobj = tf.extractfile(member)
                    if fileobj is not None:
                        decoded = fileobj.read().decode("utf-8", errors="ignore")
                        if self.scanner.scan_high_confidence_secrets(decoded, rel_path=clean_member):
                            raise SecretScanBlockedError(
                                f"Bundle export blocked: secret pattern inside packaged repo file '{clean_member}'."
                            )
                    continue
                arc = self._validate_arcname(f"{rel_prefix}/{clean_member}")
                fileobj = tf.extractfile(member)
                if fileobj is None:
                    continue
                payload = fileobj.read()
                self._write_staged_bytes(dest_root, arc, payload)
                extracted += 1
        return extracted

    def _verify_zip_round_trip(self, zip_path: Path, expected_sums: dict[str, str]) -> bool:
        verify_scope = f"ev_verify_{uuid.uuid4().hex[:10]}"
        verify_dir = self.path_manager.get_temp_dir(verify_scope)
        try:
            with zipfile.ZipFile(zip_path, mode="r") as zf:
                infos = zf.infolist()
                for info in infos:
                    if info.is_dir():
                        continue
                    mode = (info.external_attr >> 16) & 0o170000
                    if mode == 0o120000:
                        raise BundleExportError(f"Symlink entry rejected in ZIP verification: '{info.filename}'.")
                    norm = self._validate_arcname(info.filename)
                    target = self.path_manager.resolve_within(verify_dir, norm, allow_symlinks=False)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    data = zf.read(info.filename)
                    target.write_bytes(data)

            manifest_file = verify_dir / "SHA256SUMS.json"
            if not manifest_file.is_file():
                raise BundleExportError("Extracted bundle archive missing SHA256SUMS.json.")
            sums_obj = json.loads(manifest_file.read_text(encoding="utf-8"))
            recorded_files = dict(sums_obj.get("files") or {})
            if recorded_files != expected_sums:
                raise BundleExportError("Extracted SHA256SUMS.json entries differ from written manifest.")

            for rel_path, exp_sha in recorded_files.items():
                extracted_file = self.path_manager.resolve_within(verify_dir, rel_path, allow_symlinks=False)
                if not extracted_file.is_file():
                    raise BundleExportError(f"Missing extracted file '{rel_path}' during round-trip verification.")
                actual_sha = hashlib.sha256(extracted_file.read_bytes()).hexdigest()
                if actual_sha != exp_sha:
                    raise BundleExportError(
                        f"Round-trip SHA-256 mismatch for '{rel_path}': expected {exp_sha}, got {actual_sha}."
                    )
            return True
        finally:
            self.path_manager.cleanup_temp_dir(verify_dir)

    def export_job_bundle(
        self,
        db: Session,
        *,
        job_id: str,
        export_profile: Optional[str] = None,
        allow_incomplete_diagnostic: bool = False,
    ) -> BundleExportOutcome:
        """Assemble, secret-scan, zip, round-trip verify, and persist an immutable EvidenceBundle."""
        job = JobRepository.get(db, job_id)
        if job is None:
            raise LookupError(f"GenerationJob '{job_id}' not found.")

        profile = export_profile or self.settings.evidence_export_profile
        report_res: EvidenceReportResult = self.reporter.build_and_persist(
            db,
            job_id=job_id,
            export_profile=profile,
            allow_incomplete_diagnostic=allow_incomplete_diagnostic,
            persist_artifacts=True,
        )
        doc = report_res.document
        store = ArtifactStore.from_settings(self.settings)

        stage_scope = f"ev_stage_{uuid.uuid4().hex[:10]}"
        staging_root = self.path_manager.get_temp_dir(stage_scope)
        try:
            self._write_staged_bytes(staging_root, "JOB_EVIDENCE.json", report_res.json_bytes)
            self._write_staged_bytes(staging_root, "VALIDATION_REPORT.md", report_res.markdown_bytes)
            readme_text = (
                f"# RepoTask Forge Evidence Bundle\n\n"
                f"- **Job ID:** `{doc.job_id}`\n"
                f"- **Export Profile:** `{profile}`\n"
                f"- **Evidence Status:** `{doc.evidence_status}`\n"
                f"- **Schema / Exporter Version:** `{doc.schema_version}` / `{doc.exporter_version}`\n"
                f"- **Base Commit SHA:** `{doc.repository.commit_sha if doc.repository else 'unknown'}`\n"
                f"- **Selected Tasks:** {doc.selected_task_count} / {doc.target_task_count}\n\n"
                "Verify integrity of all files via `SHA256SUMS.json`.\n"
            )
            self._write_staged_bytes(staging_root, "README.md", readme_text.encode("utf-8"))

            selected_tasks = [
                ht for ht in TaskRepository.list_harbor_tasks_for_job(db, job_id) if bool(ht.is_final_selected)
            ]
            for ht in sorted(selected_tasks, key=lambda t: t.task_slug):
                pkg_prefix = f"harbor_tasks/{ht.task_slug}"
                if ht.package_artifact_id:
                    _, tar_bytes = store.retrieve_bytes(
                        db, str(ht.package_artifact_id), actor_user_id=str(job.owner_id), is_admin=True
                    )
                    self._extract_tar_gz_safely(tar_bytes, staging_root, pkg_prefix)
                elif ht.package_dir and Path(ht.package_dir).is_dir():
                    base_dir = Path(ht.package_dir)
                    for item in sorted(base_dir.rglob("*")):
                        if item.is_symlink():
                            raise BundleExportError(f"Symlink rejected in package_dir '{item}'.")
                        if item.is_file():
                            rel = item.relative_to(base_dir).as_posix()
                            self._write_staged_bytes(staging_root, f"{pkg_prefix}/{rel}", item.read_bytes())

                mut_bytes = (report_res.mutation_reports_by_slug or {}).get(ht.task_slug)
                if mut_bytes is not None:
                    self._write_staged_bytes(
                        staging_root, f"evidence/mutation/{ht.task_slug}_MUTATION_REPORT.json", mut_bytes
                    )

                if profile != "public":
                    for vr in TaskRepository.list_validation_runs_for_task(db, str(ht.id)):
                        if vr.result_json_artifact_id:
                            art = db.get(Artifact, str(vr.result_json_artifact_id))
                            if art is not None and store.verify_artifact(db, str(art.id), allow_system_access=True):
                                _, vbytes = store.retrieve_bytes(
                                    db, str(art.id), actor_user_id=str(job.owner_id), is_admin=True
                                )
                                self._write_staged_bytes(
                                    staging_root,
                                    f"evidence/validation/{ht.task_slug}_{vr.mode}_a{vr.attempt_number}_result.json",
                                    vbytes,
                                )

            if profile != "public" and report_res.diversity_report_data is not None:
                div_bytes = (json.dumps(report_res.diversity_report_data, indent=2) + "\n").encode("utf-8")
                self._write_staged_bytes(staging_root, "evidence/diversity/DIVERSITY_REPORT.json", div_bytes)

            scan_report = self.scanner.scan_and_redact_directory(staging_root)
            if scan_report.blocked:
                raise SecretScanBlockedError(
                    f"Bundle export blocked by THR-06 secret scanner: files={scan_report.blocked_files}"
                )

            staged_files = sorted(
                (p for p in staging_root.rglob("*") if p.is_file()),
                key=lambda p: p.relative_to(staging_root).as_posix(),
            )
            if len(staged_files) + 2 > int(self.settings.evidence_max_file_count):
                raise BundleExportError(
                    f"Bundle file count ({len(staged_files) + 2}) exceeds evidence_max_file_count "
                    f"({self.settings.evidence_max_file_count})."
                )

            manifest_obj = {
                "schema_version": doc.schema_version,
                "exporter_version": doc.exporter_version,
                "job_id": doc.job_id,
                "export_profile": profile,
                "evidence_status": doc.evidence_status,
                "selected_task_ids": [t.harbor_task_id for t in doc.selected_tasks],
                "secret_scan_summary": scan_report.to_dict(),
            }
            self._write_staged_bytes(
                staging_root,
                "BUNDLE_MANIFEST.json",
                (json.dumps(manifest_obj, indent=2) + "\n").encode("utf-8"),
            )

            all_for_sums = sorted(
                (p for p in staging_root.rglob("*") if p.is_file() and p.name != "SHA256SUMS.json"),
                key=lambda p: p.relative_to(staging_root).as_posix(),
            )
            sums_map: dict[str, str] = {}
            for fp in all_for_sums:
                rel = self._validate_arcname(fp.relative_to(staging_root).as_posix())
                sums_map[rel] = hashlib.sha256(fp.read_bytes()).hexdigest()

            sums_payload = {
                "algorithm": "sha256",
                "file_count": len(sums_map),
                "files": sums_map,
            }
            self._write_staged_bytes(
                staging_root,
                "SHA256SUMS.json",
                (json.dumps(sums_payload, indent=2) + "\n").encode("utf-8"),
            )

            next_ver = EvidenceBundleRepository.next_version_for_job(db, job_id)
            assert self.settings.evidence_export_root is not None
            export_dir = self.path_manager.mkdir_safe(
                self.settings.evidence_export_root, job_id, f"v{next_ver}"
            )
            zip_filename = f"evidence_bundle_{profile}_v{next_ver}.zip"
            zip_path = self.path_manager.resolve_within(export_dir, zip_filename, allow_symlinks=False)

            all_staged = sorted(
                (p for p in staging_root.rglob("*") if p.is_file()),
                key=lambda p: p.relative_to(staging_root).as_posix(),
            )
            with zipfile.ZipFile(
                zip_path,
                mode="w",
                compression=zipfile.ZIP_DEFLATED,
                compresslevel=int(self.settings.evidence_zip_compress_level),
            ) as zf:
                for fp in all_staged:
                    rel = self._validate_arcname(fp.relative_to(staging_root).as_posix())
                    info = zipfile.ZipInfo(filename=rel, date_time=(1980, 1, 1, 0, 0, 0))
                    info.external_attr = (0o644 & 0xFFFF) << 16
                    zf.writestr(info, fp.read_bytes())

            zip_bytes = zip_path.read_bytes()
            if len(zip_bytes) > int(self.settings.evidence_max_archive_bytes):
                zip_path.unlink(missing_ok=True)
                raise BundleExportError(
                    f"ZIP archive size ({len(zip_bytes)} bytes) exceeds evidence_max_archive_bytes "
                    f"({self.settings.evidence_max_archive_bytes})."
                )

            round_trip_ok = self._verify_zip_round_trip(zip_path, sums_map)
            archive_sha = hashlib.sha256(zip_bytes).hexdigest()

            bundle_art = store.store_bytes(
                db,
                owner_id=str(job.owner_id),
                artifact_type="evidence_bundle",
                logical_name=zip_filename,
                data=zip_bytes,
                media_type="application/zip",
                project_id=str(job.project_id),
                job_id=job_id,
            )
            manifest_art = store.store_bytes(
                db,
                owner_id=str(job.owner_id),
                artifact_type="evidence_bundle",
                logical_name=f"SHA256SUMS_{profile}_v{next_ver}.json",
                data=(json.dumps(sums_payload, indent=2) + "\n").encode("utf-8"),
                media_type="application/json; charset=utf-8",
                project_id=str(job.project_id),
                job_id=job_id,
            )

            base_commit = (
                doc.repository.commit_sha
                if doc.repository
                else (selected_tasks[0].base_commit if selected_tasks else ("0" * 40))
            )
            bundle_row = EvidenceBundleRepository.create(
                db,
                job_id=job_id,
                version=next_ver,
                export_profile=profile,
                status=doc.evidence_status,
                schema_version=doc.schema_version,
                exporter_version=doc.exporter_version,
                base_commit=base_commit,
                selected_task_ids_json=[t.harbor_task_id for t in doc.selected_tasks],
                bundle_artifact_id=str(bundle_art.id),
                job_evidence_artifact_id=report_res.job_evidence_artifact_id,
                validation_report_artifact_id=report_res.validation_report_artifact_id,
                manifest_artifact_id=str(manifest_art.id),
                secret_scan_report_json=scan_report.to_dict(),
                archive_sha256=archive_sha,
                archive_size_bytes=len(zip_bytes),
            )
            return BundleExportOutcome(
                bundle=bundle_row,
                export_zip_path=zip_path,
                archive_sha256=archive_sha,
                archive_size_bytes=len(zip_bytes),
                file_count=len(all_staged),
                secret_scan=scan_report,
                round_trip_verified=round_trip_ok,
            )
        finally:
            self.path_manager.cleanup_temp_dir(staging_root)

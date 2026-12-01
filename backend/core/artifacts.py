"""
Content-addressed, integrity-verified ArtifactStore service.

Layout under configured `artifact_storage_root`:
    sha256/
        <digest[:2]>/
            <digest[2:4]>/
                <digest>

Guarantees:
- SHA-256 content addressing and deduplication.
- Atomic temp-file writes with fsync + os.replace and cleanup on interruption.
- Recomputed SHA-256 verification on read (detects on-disk corruption/tampering).
- Path traversal and symlink-escape rejection via `PathManager`.
- Maximum artifact size enforcement.
- Ownership/project access boundary support (enforced across API in Phase 3).
"""
from __future__ import annotations

import hashlib
import os
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional

from sqlalchemy.orm import Session

from core.config import Settings, get_settings
from core.models import ARTIFACT_TYPES, RETENTION_POLICIES, Artifact
from core.path_manager import PathManager, PathSecurityError, validate_filename
from core.repositories import ArtifactRepository


class ArtifactError(RuntimeError):
    """Base error for artifact storage operations."""


class ArtifactNotFoundError(ArtifactError):
    """Raised when an artifact metadata record or backing blob is missing."""


class ArtifactIntegrityError(ArtifactError):
    """Raised when stored artifact size or SHA-256 digest fails verification."""


class ArtifactSizeLimitError(ArtifactError):
    """Raised when an artifact exceeds the configured maximum size."""


class ArtifactAccessDeniedError(ArtifactError):
    """Raised when an actor attempts to access another user's artifact."""


class ArtifactStore:
    """Content-addressed filesystem + database-backed artifact store."""

    _locks_guard = threading.Lock()
    _digest_locks: dict[str, threading.Lock] = {}

    @classmethod
    def _lock_for_digest(cls, digest: str) -> threading.Lock:
        with cls._locks_guard:
            lock = cls._digest_locks.get(digest)
            if lock is None:
                lock = threading.Lock()
                cls._digest_locks[digest] = lock
            return lock

    def __init__(
        self,
        *,
        path_manager: Optional[PathManager] = None,
        max_artifact_size_bytes: Optional[int] = None,
    ) -> None:
        cfg = get_settings()
        self.path_manager = path_manager or PathManager.from_settings(cfg)
        self.max_artifact_size_bytes = (
            max_artifact_size_bytes
            if max_artifact_size_bytes is not None
            else cfg.max_artifact_size_bytes
        )

    @classmethod
    def from_settings(cls, settings: Optional[Settings] = None) -> "ArtifactStore":
        cfg = settings or get_settings()
        return cls(
            path_manager=PathManager.from_settings(cfg),
            max_artifact_size_bytes=cfg.max_artifact_size_bytes,
        )

    @staticmethod
    def compute_sha256(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    @staticmethod
    def build_storage_key(digest: str) -> str:
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("Invalid SHA-256 digest.")
        return f"sha256/{digest[:2]}/{digest[2:4]}/{digest}"

    def resolve_storage_path(self, storage_key: str) -> Path:
        """Resolve a logical storage key strictly inside `artifact_storage_root`."""
        try:
            return self.path_manager.resolve_within(
                self.path_manager.artifact_storage_root, storage_key
            )
        except PathSecurityError as exc:
            raise ArtifactIntegrityError(f"Unsafe artifact storage key: {exc}") from exc

    def _atomic_write_blob(self, data: bytes, digest: str) -> tuple[str, Path, bool]:
        storage_key = self.build_storage_key(digest)
        dest_path = self.resolve_storage_path(storage_key)

        try:
            dest_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ArtifactError(
                f"Configured artifact storage root is unavailable: {exc}"
            ) from exc

        with self._lock_for_digest(digest):
            if dest_path.exists():
                # Verify existing deduplicated blob integrity before reusing it
                existing_bytes = dest_path.read_bytes()
                if self.compute_sha256(existing_bytes) != digest:
                    raise ArtifactIntegrityError(
                        f"Existing content-addressed blob for {digest} failed SHA-256 verification."
                    )
                return storage_key, dest_path, False

            fd, tmp_name = tempfile.mkstemp(
                prefix=f".tmp_{digest[:12]}_",
                dir=str(dest_path.parent),
            )
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_path, dest_path)
            except Exception as exc:
                if tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass
                # If another process replaced dest_path first, verify its hash
                if dest_path.exists() and self.compute_sha256(dest_path.read_bytes()) == digest:
                    return storage_key, dest_path, False
                raise ArtifactError(f"Failed atomic artifact write: {exc}") from exc

        return storage_key, dest_path, True

    def store_bytes(
        self,
        db: Session,
        *,
        data: bytes,
        logical_name: str,
        artifact_type: str,
        owner_id: str,
        media_type: str = "application/octet-stream",
        project_id: Optional[str] = None,
        job_id: Optional[str] = None,
        parent_artifact_id: Optional[str] = None,
        retention_policy: str = "retain",
        expires_at: Optional[datetime] = None,
    ) -> Artifact:
        """Persist bytes atomically to content-addressed storage and flush metadata."""
        if not isinstance(data, (bytes, bytearray)):
            raise TypeError("Artifact data must be bytes.")
        raw = bytes(data)
        if len(raw) > self.max_artifact_size_bytes:
            raise ArtifactSizeLimitError(
                f"Artifact size {len(raw)} bytes exceeds limit {self.max_artifact_size_bytes}."
            )
        if artifact_type not in ARTIFACT_TYPES:
            raise ValueError(f"Unsupported artifact_type '{artifact_type}'.")
        if retention_policy not in RETENTION_POLICIES:
            raise ValueError(f"Unsupported retention_policy '{retention_policy}'.")

        safe_name = validate_filename(logical_name)
        digest = self.compute_sha256(raw)
        storage_key, dest_path, created_new_blob = self._atomic_write_blob(raw, digest)

        try:
            return ArtifactRepository.create(
                db,
                owner_id=owner_id,
                project_id=project_id,
                job_id=job_id,
                parent_artifact_id=parent_artifact_id,
                artifact_type=artifact_type,
                logical_name=safe_name,
                storage_key=storage_key,
                sha256=digest,
                size_bytes=len(raw),
                media_type=media_type,
                retention_policy=retention_policy,
                expires_at=expires_at,
            )
        except Exception:
            if created_new_blob:
                with self._lock_for_digest(digest):
                    try:
                        bind = db.get_bind()
                        if bind is not None:
                            with Session(bind) as check_db:
                                refs = ArtifactRepository.count_by_sha256(check_db, digest)
                        else:
                            refs = 0
                        if refs == 0 and dest_path.is_file():
                            dest_path.unlink()
                    except Exception:
                        pass
            raise

    def store_text(
        self,
        db: Session,
        *,
        text: str,
        logical_name: str,
        artifact_type: str,
        owner_id: str,
        media_type: str = "text/plain; charset=utf-8",
        project_id: Optional[str] = None,
        job_id: Optional[str] = None,
        parent_artifact_id: Optional[str] = None,
        retention_policy: str = "retain",
        expires_at: Optional[datetime] = None,
    ) -> Artifact:
        return self.store_bytes(
            db,
            data=text.encode("utf-8"),
            logical_name=logical_name,
            artifact_type=artifact_type,
            owner_id=owner_id,
            media_type=media_type,
            project_id=project_id,
            job_id=job_id,
            parent_artifact_id=parent_artifact_id,
            retention_policy=retention_policy,
            expires_at=expires_at,
        )

    @staticmethod
    def _authorize_access(
        artifact: Artifact,
        *,
        actor_user_id: Optional[str],
        is_admin: bool,
        allow_system_access: bool = False,
    ) -> None:
        if allow_system_access:
            return
        if not actor_user_id:
            raise ArtifactAccessDeniedError(
                "Actor identity is required to access artifact content."
            )
        if is_admin:
            return
        if str(artifact.owner_id) != str(actor_user_id):
            raise ArtifactAccessDeniedError(
                "Actor is not authorized to access this artifact."
            )

    def retrieve_bytes(
        self,
        db: Session,
        artifact_id: str,
        *,
        actor_user_id: Optional[str] = None,
        is_admin: bool = False,
        allow_system_access: bool = False,
    ) -> tuple[Artifact, bytes]:
        """Retrieve and verify SHA-256 integrity of an artifact."""
        record = ArtifactRepository.get(db, artifact_id)
        if not record:
            raise ArtifactNotFoundError(f"Artifact '{artifact_id}' not found.")

        self._authorize_access(
            record,
            actor_user_id=actor_user_id,
            is_admin=is_admin,
            allow_system_access=allow_system_access,
        )

        blob_path = self.resolve_storage_path(record.storage_key)
        if not blob_path.is_file():
            raise ArtifactNotFoundError(
                f"Backing content missing for artifact '{artifact_id}'."
            )
        data = blob_path.read_bytes()
        actual_digest = self.compute_sha256(data)
        if actual_digest != record.sha256 or len(data) != record.size_bytes:
            raise ArtifactIntegrityError(
                f"Integrity mismatch for artifact '{artifact_id}': "
                f"expected sha256={record.sha256}, actual={actual_digest}."
            )
        return record, data

    def verify_artifact(
        self,
        db: Session,
        artifact_id: str,
        *,
        actor_user_id: Optional[str] = None,
        is_admin: bool = False,
        allow_system_access: bool = False,
    ) -> bool:
        """Verify artifact existence and SHA-256 digest."""
        self.retrieve_bytes(
            db,
            artifact_id,
            actor_user_id=actor_user_id,
            is_admin=is_admin,
            allow_system_access=allow_system_access,
        )
        return True

    def delete_artifact(
        self,
        db: Session,
        artifact_id: str,
        *,
        actor_user_id: Optional[str] = None,
        is_admin: bool = False,
        allow_system_access: bool = False,
    ) -> bool:
        """
        Delete artifact metadata and unlink content blob ONLY if no remaining
        Artifact rows reference the same SHA-256 digest.
        """
        record = ArtifactRepository.get(db, artifact_id)
        if not record:
            return False
        self._authorize_access(
            record,
            actor_user_id=actor_user_id,
            is_admin=is_admin,
            allow_system_access=allow_system_access,
        )

        digest = record.sha256
        storage_key = record.storage_key
        with self._lock_for_digest(digest):
            db.delete(record)
            db.flush()

            remaining = ArtifactRepository.count_by_sha256(db, digest)
            if remaining == 0:
                blob_path = self.resolve_storage_path(storage_key)
                if blob_path.is_file():
                    blob_path.unlink()
        return True

"""
Centralized workspace, temporary directory, and artifact path isolation manager.

Enforces:
- Canonical path containment within configured root directories.
- Path traversal rejection (`..`, absolute paths, drive letters, UNC paths, null bytes).
- Symlink escape detection and optional strict symlink rejection.
- Validated filenames and identifiers.
- Safe directory creation and bounded temporary directory cleanup.
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import Optional

from core.config import Settings, get_settings

_SAFE_IDENTIFIER_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$")
_SAFE_FILENAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,254}$")
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


class PathSecurityError(ValueError):
    """Raised on path traversal, symlink escape, or invalid path/filename input."""


def validate_identifier(value: str, label: str = "identifier") -> str:
    """Validate a path-safe identifier (project ID, job ID, scope name)."""
    if not isinstance(value, str) or not value:
        raise PathSecurityError(f"{label} cannot be empty.")
    if "\x00" in value or "/" in value or "\\" in value or ".." in value:
        raise PathSecurityError(f"Unsafe {label}: contains illegal path characters.")
    if not _SAFE_IDENTIFIER_RE.match(value):
        raise PathSecurityError(
            f"Invalid {label} '{value}': must match {_SAFE_IDENTIFIER_RE.pattern}."
        )
    return value


def validate_filename(filename: str) -> str:
    """Validate a single basename (no directory separators, traversal, or reserved names)."""
    if not isinstance(filename, str) or not filename:
        raise PathSecurityError("Filename cannot be empty.")
    if "\x00" in filename or "/" in filename or "\\" in filename:
        raise PathSecurityError("Filename must not contain path separators or null bytes.")
    if filename in (".", "..") or ".." in filename:
        raise PathSecurityError("Filename must not contain traversal sequences.")
    if not _SAFE_FILENAME_RE.match(filename):
        raise PathSecurityError(f"Unsafe filename '{filename}'.")
    stem = filename.split(".")[0].upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        raise PathSecurityError(f"Filename '{filename}' uses a reserved OS device name.")
    return filename


def _validate_relative_segment(segment: str) -> list[str]:
    """Split and validate relative path segments, rejecting absolute/traversal syntax."""
    if not isinstance(segment, str) or not segment:
        raise PathSecurityError("Path segment cannot be empty.")
    if "\x00" in segment:
        raise PathSecurityError("Path contains null byte.")
    if segment.startswith(("/", "\\")) or ":" in segment:
        raise PathSecurityError(f"Absolute or drive-prefixed path rejected: '{segment}'.")

    normalized = segment.replace("\\", "/")
    parts = [p for p in normalized.split("/") if p != ""]
    if not parts:
        raise PathSecurityError("Path segment resolves to empty path.")
    for part in parts:
        if part in (".", "..") or ".." in part:
            raise PathSecurityError(f"Path traversal segment rejected: '{segment}'.")
        if any(ord(ch) < 32 for ch in part):
            raise PathSecurityError("Path contains control characters.")
        stem = part.split(".")[0].upper()
        if stem in _WINDOWS_RESERVED_NAMES:
            raise PathSecurityError(f"Path segment uses a reserved OS device name: '{part}'.")
    return parts


class PathManager:
    """Centralized, boundary-enforcing filesystem path manager."""

    def __init__(
        self,
        *,
        data_root: Path,
        workspace_root: Path,
        artifact_storage_root: Path,
        temp_root: Path,
        repo_storage_root: Optional[Path] = None,
    ) -> None:
        self.data_root = self._canonical_root(data_root, "data_root")
        self.workspace_root = self._canonical_root(workspace_root, "workspace_root")
        self.artifact_storage_root = self._canonical_root(
            artifact_storage_root, "artifact_storage_root"
        )
        self.temp_root = self._canonical_root(temp_root, "temp_root")
        self.repo_storage_root = self._canonical_root(
            repo_storage_root or (self.data_root / "repos"),
            "repo_storage_root",
        )

    @classmethod
    def from_settings(cls, settings: Optional[Settings] = None) -> "PathManager":
        cfg = settings or get_settings()
        assert cfg.workspace_root is not None
        assert cfg.artifact_storage_root is not None
        assert cfg.temp_root is not None
        return cls(
            data_root=cfg.data_root,
            workspace_root=cfg.workspace_root,
            artifact_storage_root=cfg.artifact_storage_root,
            temp_root=cfg.temp_root,
            repo_storage_root=cfg.repo_storage_root,
        )

    @staticmethod
    def _canonical_root(path: Path, label: str) -> Path:
        resolved = Path(path).expanduser().resolve(strict=False)
        if resolved == Path(resolved.anchor):
            raise PathSecurityError(f"{label} cannot be filesystem root '{resolved}'.")
        return resolved

    def ensure_base_directories(self) -> None:
        """Create configured root directories safely if they do not exist."""
        for root in (
            self.data_root,
            self.workspace_root,
            self.artifact_storage_root,
            self.temp_root,
            self.repo_storage_root,
        ):
            root.mkdir(parents=True, exist_ok=True)

    def resolve_within(
        self,
        root: Path,
        *relative_parts: str,
        allow_symlinks: bool = False,
    ) -> Path:
        """
        Resolve `relative_parts` beneath `root`, verifying:
        1. No traversal (`..`), absolute paths, drive letters, or null bytes.
        2. No intermediate or final symlink escapes outside `root` (and rejects
           all symlinks by default unless `allow_symlinks=True`).
        3. Canonical resolved path is strictly inside `root`.
        """
        root_resolved = self._canonical_root(root, "root")
        if root_resolved.exists() and root_resolved.is_symlink():
            raise PathSecurityError(f"Root directory itself cannot be a symlink: '{root_resolved}'.")

        clean_parts: list[str] = []
        for raw_part in relative_parts:
            clean_parts.extend(_validate_relative_segment(raw_part))

        if not clean_parts:
            raise PathSecurityError("At least one relative path segment is required.")

        # Check every existing step from root downward for symlinks/junctions
        cursor = root_resolved
        for part in clean_parts:
            cursor = cursor / part
            is_junction = hasattr(cursor, "is_junction") and cursor.is_junction()
            if cursor.is_symlink() or is_junction:
                if not allow_symlinks:
                    raise PathSecurityError(
                        f"Symlink or junction rejected inside isolated root: '{cursor}'."
                    )
                symlink_target = cursor.resolve(strict=False)
                if not symlink_target.is_relative_to(root_resolved):
                    raise PathSecurityError(
                        f"Symlink escape detected: '{cursor}' resolves outside '{root_resolved}'."
                    )

        resolved_target = cursor.resolve(strict=False)
        if not resolved_target.is_relative_to(root_resolved) or resolved_target == root_resolved:
            raise PathSecurityError(
                f"Resolved path '{resolved_target}' escapes configured root '{root_resolved}'."
            )
        return resolved_target

    def mkdir_safe(
        self,
        root: Path,
        *relative_parts: str,
        allow_symlinks: bool = False,
    ) -> Path:
        """Resolve a contained path and create it as a directory."""
        root_resolved = self._canonical_root(root, "root")
        root_resolved.mkdir(parents=True, exist_ok=True)
        target = self.resolve_within(root_resolved, *relative_parts, allow_symlinks=allow_symlinks)
        target.mkdir(parents=True, exist_ok=True)
        return target

    def get_project_workspace(
        self, project_id: str, *, create: bool = False
    ) -> Path:
        """Return isolated working directory for a project."""
        safe_id = validate_identifier(project_id, "project_id")
        if create:
            return self.mkdir_safe(self.workspace_root, "projects", safe_id)
        return self.resolve_within(self.workspace_root, "projects", safe_id)

    def get_artifact_path(self, *relative_parts: str, create_parent: bool = False) -> Path:
        """Resolve a path strictly inside the artifact storage root."""
        target = self.resolve_within(self.artifact_storage_root, *relative_parts)
        if create_parent:
            self.artifact_storage_root.mkdir(parents=True, exist_ok=True)
            target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def get_temp_dir(self, scope: str, *, create: bool = True) -> Path:
        """Return an isolated temporary directory strictly inside `temp_root`."""
        safe_scope = validate_identifier(scope, "temp_scope")
        if create:
            return self.mkdir_safe(self.temp_root, safe_scope)
        return self.resolve_within(self.temp_root, safe_scope)

    def cleanup_temp_dir(self, target: Path) -> bool:
        """
        Safely remove a temporary directory ONLY if it is strictly contained
        inside `temp_root` (and is never `temp_root` itself).
        """
        resolved = Path(target).resolve(strict=False)
        if resolved == self.temp_root or not resolved.is_relative_to(self.temp_root):
            raise PathSecurityError(
                f"Refusing cleanup outside temp_root '{self.temp_root}': '{resolved}'."
            )
        if target.is_symlink():
            raise PathSecurityError(f"Refusing to follow symlink during cleanup: '{target}'.")
        if not resolved.exists():
            return False
        shutil.rmtree(resolved)
        return True

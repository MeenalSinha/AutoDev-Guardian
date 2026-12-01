"""
Repository Acquisition, Integrity, Identity & Stable Commit Selection (Phase 5).

Security & Determinism Guarantees:
- Only repositories validated against `config/repositories.yaml` and the official
  allowlist (`pallets/click`, `colinhacks/zod`, `open-source-parsers/jsoncpp`)
  are permitted.
- Git subprocess invocations strictly use argument lists (`shell=False`), an
  allowlisted set of git subcommands, minimal secret-free environment variables,
  explicit timeouts, and size quotas.
- Commit SHAs are always dynamically resolved via `git rev-parse` (`<tag>^{commit}`)
  and never copied from static constants.
- Untrusted repository tests are NEVER executed on the host.
"""
from __future__ import annotations

import ast
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import tomllib
from typing import Any, Optional
import uuid

from sqlalchemy.orm import Session

from core.artifacts import ArtifactSizeLimitError, ArtifactStore
from core.config import Settings, get_settings
from core.models import Artifact, RepositorySnapshot
from core.path_manager import PathManager, validate_identifier
from core.redaction import redact_string
from core.repo_allowlist import (
    AllowedRepositoryConfig,
    AllowlistError,
    RepositoryAllowlist,
    validate_repository_identity,
)
from core.repositories import SnapshotRepository

_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
_STABLE_SEMVER_TAG_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_PRERELEASE_MARKER_RE = re.compile(
    r"(?:a|b|rc|alpha|beta|dev|pre|post|nightly|snapshot|canary)",
    re.IGNORECASE,
)
_SAFE_GIT_REF_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._/@-]{0,127}$")


def validate_git_ref_input(ref: str) -> str:
    """Reject empty, whitespace, leading-dash flag injection, or traversal git refs."""
    cleaned = (ref or "").strip()
    if (
        not cleaned
        or cleaned.startswith("-")
        or ".." in cleaned
        or "@{" in cleaned
        or not _SAFE_GIT_REF_RE.match(cleaned)
    ):
        raise CommitSelectionError(f"Invalid or unsafe git ref '{ref}'.")
    return cleaned


class RepoServiceError(RuntimeError):
    """Base error for Phase 5 repository operations."""


class RepoAcquisitionError(RepoServiceError):
    """Raised when repository cloning, fetching, or size quota enforcement fails."""


class RepoIntegrityError(RepoServiceError):
    """Raised when repository cleanliness, origin remote, or fsck verification fails."""


class RepoIdentityError(RepoServiceError):
    """Raised when checked-out repository files fail package/license/framework identity checks."""


class CommitSelectionError(RepoServiceError):
    """Raised when requested or auto-selected commit cannot be verified as stable."""


@dataclass(frozen=True)
class AcquiredRepository:
    slug: str
    canonical_url: str
    origin_url: str
    local_path: Path
    repo_size_bytes: int
    used_local_fixture: bool


@dataclass(frozen=True)
class CleanVerificationResult:
    is_clean: bool
    origin_url: str
    remotes: list[str]
    fsck_ok: bool
    dirty_entries: list[str]
    submodules: list[str]
    symlink_escapes: list[str]
    repo_size_bytes: int
    head_commit_sha: str


@dataclass(frozen=True)
class IdentityVerificationResult:
    slug: str
    language: str
    package_identity: str
    package_version: Optional[str]
    test_framework: str
    license_spdx: str
    license_file: str
    metadata_source: str
    checks: dict[str, bool]


@dataclass(frozen=True)
class SelectedCommit:
    git_ref: str
    commit_sha: str
    tag_object_sha: Optional[str]
    commit_timestamp: datetime
    commit_subject: str
    is_prerelease: bool


def _safe_git_env() -> dict[str, str]:
    """Minimal environment stripped of secrets and host gitconfig/credential hooks."""
    env: dict[str, str] = {
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "LC_ALL": "C",
    }
    if "PATH" in os.environ:
        env["PATH"] = os.environ["PATH"]
    if "SYSTEMROOT" in os.environ:
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    if "HOME" in os.environ:
        env["HOME"] = os.environ["HOME"]
    if "TMPDIR" in os.environ:
        env["TMPDIR"] = os.environ["TMPDIR"]
    if "TEMP" in os.environ:
        env["TEMP"] = os.environ["TEMP"]
    return env


def run_git_command(
    subcommand: str,
    args: list[str],
    *,
    cwd: Optional[Path] = None,
    settings: Optional[Settings] = None,
    timeout_sec: Optional[int] = None,
) -> subprocess.CompletedProcess[str]:
    """Execute a strictly allowlisted git subcommand without shell invocation."""
    cfg = settings or get_settings()
    allowed = {op.strip().lower() for op in cfg.allowed_git_operations}
    normalized_sub = subcommand.strip().lower()
    if normalized_sub not in allowed:
        raise RepoAcquisitionError(
            f"Git subcommand '{subcommand}' is not permitted by ALLOWED_GIT_OPERATIONS."
        )

    cmd = [cfg.git_executable, normalized_sub, *args]
    effective_timeout = timeout_sec or cfg.git_command_timeout_sec
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd is not None else None,
            env=_safe_git_env(),
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=effective_timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RepoAcquisitionError(
            f"Git command '{normalized_sub}' timed out after {effective_timeout}s."
        ) from exc
    except OSError as exc:
        raise RepoAcquisitionError(
            f"Failed to execute git binary '{cfg.git_executable}': {redact_string(str(exc))}"
        ) from exc
    return proc


def _handle_remove_readonly(func: Any, path: str, _exc: Any) -> None:
    """Clear read-only attributes (e.g., Windows .git pack/object files) during rmtree."""
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def _safe_rmtree(path: Path) -> None:
    if not path.exists():
        return
    try:
        shutil.rmtree(path, onexc=_handle_remove_readonly)
    except TypeError:
        shutil.rmtree(path, onerror=_handle_remove_readonly)


def compute_directory_size_bytes(root: Path) -> int:
    """Compute total disk usage of regular files beneath `root` without following symlinks."""
    total = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dp = Path(dirpath)
        # Do not recurse through symlinked directories
        dirnames[:] = [d for d in dirnames if not (dp / d).is_symlink()]
        for fname in filenames:
            fpath = dp / fname
            if fpath.is_symlink():
                continue
            try:
                total += fpath.lstat().st_size
            except OSError:
                continue
    return total


class RepoAcquirer:
    """Acquires allowlisted GitHub repositories into PathManager-isolated storage."""

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        path_manager: Optional[PathManager] = None,
        allowlist: Optional[RepositoryAllowlist] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.path_manager = path_manager or PathManager.from_settings(self.settings)
        self.allowlist = allowlist

    def _validate_target(self, slug_or_url: str) -> AllowedRepositoryConfig:
        try:
            return validate_repository_identity(slug_or_url, allowlist=self.allowlist)
        except AllowlistError as exc:
            raise RepoAcquisitionError(str(exc)) from exc

    def _resolve_clone_url(
        self,
        allowed_cfg: AllowedRepositoryConfig,
        *,
        local_mirror_override: Optional[Path],
        allow_local_fixture: bool,
    ) -> tuple[str, bool]:
        if local_mirror_override is not None:
            if not allow_local_fixture:
                raise RepoAcquisitionError(
                    "Local repository mirrors require explicit allow_local_fixture=True."
                )
            if self.settings.app_env == "production":
                raise RepoAcquisitionError(
                    "Local mirror fixtures are prohibited when APP_ENV=production."
                )
            resolved = Path(local_mirror_override).expanduser().resolve(strict=False)
            if not resolved.exists():
                raise RepoAcquisitionError(
                    f"Local fixture repository path does not exist: '{resolved}'."
                )
            return str(resolved), True

        if not allowed_cfg.canonical_url.startswith("https://github.com/"):
            raise RepoAcquisitionError(
                f"Untrusted canonical repository URL '{allowed_cfg.canonical_url}'."
            )
        return allowed_cfg.canonical_url, False

    def acquire(
        self,
        slug_or_url: str,
        *,
        workspace_scope: str,
        ref: Optional[str] = None,
        local_mirror_override: Optional[Path] = None,
        allow_local_fixture: bool = False,
    ) -> AcquiredRepository:
        """Clone an allowlisted repository cleanly into `repo_storage_root`."""
        allowed_cfg = self._validate_target(slug_or_url)
        clone_url, used_fixture = self._resolve_clone_url(
            allowed_cfg,
            local_mirror_override=local_mirror_override,
            allow_local_fixture=allow_local_fixture,
        )

        self.path_manager.ensure_base_directories()
        safe_scope = validate_identifier(workspace_scope, "workspace_scope")
        repo_dir = self.path_manager.resolve_within(
            self.path_manager.repo_storage_root,
            allowed_cfg.owner,
            allowed_cfg.name,
            safe_scope,
        )
        if repo_dir.exists():
            _safe_rmtree(repo_dir)
        repo_dir.parent.mkdir(parents=True, exist_ok=True)

        max_bytes = int(self.settings.max_repo_size_mb) * 1024 * 1024
        attempts = self.settings.git_max_retries + 1
        last_error = ""

        for attempt in range(1, attempts + 1):
            try:
                proc = run_git_command(
                    "clone",
                    ["--tags", "--", clone_url, str(repo_dir)],
                    settings=self.settings,
                )
                if proc.returncode != 0:
                    last_error = redact_string(proc.stderr.strip() or proc.stdout.strip())
                    _safe_rmtree(repo_dir)
                    if attempt < attempts:
                        continue
                    raise RepoAcquisitionError(
                        f"git clone failed for '{allowed_cfg.slug}': {last_error}"
                    )

                # Explicit tag & head fetch to ensure tag objects are locally resolved
                fetch_proc = run_git_command(
                    "fetch",
                    ["--tags", "--prune", "origin"],
                    cwd=repo_dir,
                    settings=self.settings,
                )
                if fetch_proc.returncode != 0:
                    raise RepoAcquisitionError(
                        f"git fetch failed for '{allowed_cfg.slug}': "
                        f"{redact_string(fetch_proc.stderr.strip())}"
                    )

                if ref:
                    safe_ref = validate_git_ref_input(ref)
                    co_proc = run_git_command(
                        "checkout",
                        ["--detach", safe_ref],
                        cwd=repo_dir,
                        settings=self.settings,
                    )
                    if co_proc.returncode != 0:
                        raise RepoAcquisitionError(
                            f"git checkout '{safe_ref}' failed: {redact_string(co_proc.stderr.strip())}"
                        )

                size_bytes = compute_directory_size_bytes(repo_dir)
                if size_bytes > max_bytes:
                    raise RepoAcquisitionError(
                        f"Repository '{allowed_cfg.slug}' size {size_bytes} bytes exceeds "
                        f"MAX_REPO_SIZE_MB limit ({max_bytes} bytes)."
                    )

                return AcquiredRepository(
                    slug=allowed_cfg.slug,
                    canonical_url=allowed_cfg.canonical_url,
                    origin_url=clone_url,
                    local_path=repo_dir,
                    repo_size_bytes=size_bytes,
                    used_local_fixture=used_fixture,
                )
            except RepoAcquisitionError:
                _safe_rmtree(repo_dir)
                raise
            except Exception as exc:
                _safe_rmtree(repo_dir)
                raise RepoAcquisitionError(
                    f"Unexpected error acquiring '{allowed_cfg.slug}': {redact_string(str(exc))}"
                ) from exc

        raise RepoAcquisitionError(
            f"git clone failed for '{allowed_cfg.slug}': {last_error}"
        )


class CleanRepoVerifier:
    """Verifies git integrity, remotes, clean worktree, submodules, and symlinks."""

    def __init__(self, *, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()

    def verify(
        self,
        repo_path: Path,
        allowed_cfg: AllowedRepositoryConfig,
        *,
        expected_origin_url: Optional[str] = None,
    ) -> CleanVerificationResult:
        root = Path(repo_path).resolve(strict=False)
        if not root.is_dir() or not (root / ".git").exists():
            raise RepoIntegrityError(f"'{root}' is not a valid git repository checkout.")

        inside = run_git_command(
            "rev-parse", ["--is-inside-work-tree"], cwd=root, settings=self.settings
        )
        if inside.returncode != 0 or inside.stdout.strip().lower() != "true":
            raise RepoIntegrityError(f"git rev-parse failed in '{root}': {inside.stderr.strip()}")

        remotes_proc = run_git_command("remote", [], cwd=root, settings=self.settings)
        remotes = [line.strip() for line in remotes_proc.stdout.splitlines() if line.strip()]
        if remotes != ["origin"]:
            raise RepoIntegrityError(
                f"Unexpected git remotes {remotes}; expected only ['origin']."
            )

        origin_proc = run_git_command(
            "remote", ["get-url", "origin"], cwd=root, settings=self.settings
        )
        if origin_proc.returncode != 0:
            raise RepoIntegrityError(f"Failed to read origin remote URL: {origin_proc.stderr}")
        origin_url = origin_proc.stdout.strip()
        expected = expected_origin_url or allowed_cfg.canonical_url
        if origin_url != expected:
            raise RepoIntegrityError(
                f"Origin remote mismatch: expected '{expected}', got '{origin_url}'."
            )

        fsck_proc = run_git_command(
            "fsck", ["--no-dangling"], cwd=root, settings=self.settings
        )
        if fsck_proc.returncode != 0:
            raise RepoIntegrityError(
                f"git fsck failed for '{root}': {redact_string(fsck_proc.stderr.strip())}"
            )

        status_proc = run_git_command(
            "status", ["--porcelain=v1", "--untracked-files=all"], cwd=root, settings=self.settings
        )
        if status_proc.returncode != 0:
            raise RepoIntegrityError(f"git status failed: {status_proc.stderr}")
        dirty_entries = [
            line for line in status_proc.stdout.splitlines() if line.strip()
        ]
        if dirty_entries:
            raise RepoIntegrityError(
                f"Repository working tree is dirty ({len(dirty_entries)} entries): "
                f"{dirty_entries[:5]}"
            )

        sub_proc = run_git_command("submodule", ["status"], cwd=root, settings=self.settings)
        submodules = [
            line.strip() for line in sub_proc.stdout.splitlines() if line.strip()
        ]
        if submodules:
            raise RepoIntegrityError(
                f"Unexpected git submodules present in verified worktree: {submodules}"
            )

        escapes: list[str] = []
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dp = Path(dirpath)
            if ".git" in dirnames:
                dirnames.remove(".git")
            for entry in [*dirnames, *filenames]:
                candidate = dp / entry
                is_junc = hasattr(candidate, "is_junction") and candidate.is_junction()
                if candidate.is_symlink() or is_junc:
                    target = candidate.resolve(strict=False)
                    if not target.is_relative_to(root):
                        escapes.append(str(candidate.relative_to(root)))
        if escapes:
            raise RepoIntegrityError(
                f"Symlink/junction escape detected outside repo root: {escapes}"
            )

        head_proc = run_git_command(
            "rev-parse", ["--verify", "HEAD^{commit}"], cwd=root, settings=self.settings
        )
        head_sha = head_proc.stdout.strip()
        if head_proc.returncode != 0 or not _SHA40_RE.match(head_sha):
            raise RepoIntegrityError("Failed to resolve valid 40-char HEAD commit SHA.")

        size_bytes = compute_directory_size_bytes(root)
        max_bytes = int(self.settings.max_repo_size_mb) * 1024 * 1024
        if size_bytes > max_bytes:
            raise RepoIntegrityError(
                f"Repository size {size_bytes} bytes exceeds limit {max_bytes}."
            )

        return CleanVerificationResult(
            is_clean=True,
            origin_url=origin_url,
            remotes=remotes,
            fsck_ok=True,
            dirty_entries=[],
            submodules=[],
            symlink_escapes=[],
            repo_size_bytes=size_bytes,
            head_commit_sha=head_sha,
        )


def _extract_python_version_static(repo_path: Path, project_tbl: dict[str, Any]) -> Optional[str]:
    """Safely extract package version using AST/TOML inspection without executing repo code."""
    direct = project_tbl.get("version")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    for rel in ("src/click/__init__.py", "click/__init__.py"):
        candidate = repo_path / rel
        if candidate.is_file():
            try:
                tree = ast.parse(candidate.read_text(encoding="utf-8"))
                for node in tree.body:
                    if isinstance(node, ast.Assign):
                        for target in node.targets:
                            if isinstance(target, ast.Name) and target.id == "__version__":
                                if isinstance(node.value, ast.Constant) and isinstance(
                                    node.value.value, str
                                ):
                                    return node.value.value.strip()
            except Exception:
                continue
    return None


class RepositoryIdentityVerifier:
    """Verifies checked-out language, package identity, license, and test framework."""

    @staticmethod
    def _verify_license(repo_path: Path, allowed_cfg: AllowedRepositoryConfig) -> None:
        lic_path = repo_path / allowed_cfg.license_metadata_source
        if not lic_path.is_file():
            raise RepoIdentityError(
                f"Expected license file '{allowed_cfg.license_metadata_source}' missing."
            )
        text = lic_path.read_text(encoding="utf-8", errors="replace").lower()
        spdx = allowed_cfg.expected_license_spdx.upper()
        if spdx == "BSD-3-CLAUSE":
            required = ("redistribution and use in source and binary forms", "neither the name")
            if not all(phrase in text for phrase in required):
                raise RepoIdentityError(
                    f"License file '{allowed_cfg.license_metadata_source}' does not match BSD-3-Clause."
                )
        elif spdx == "MIT":
            if "permission is hereby granted, free of charge" not in text:
                raise RepoIdentityError(
                    f"License file '{allowed_cfg.license_metadata_source}' does not match MIT."
                )
        else:
            raise RepoIdentityError(f"Unsupported license verification SPDX '{spdx}'.")

    def verify(
        self, repo_path: Path, allowed_cfg: AllowedRepositoryConfig
    ) -> IdentityVerificationResult:
        root = Path(repo_path).resolve(strict=False)
        self._verify_license(root, allowed_cfg)
        checks: dict[str, bool] = {"license": True}

        if allowed_cfg.language == "python":
            pyproject_path = root / "pyproject.toml"
            if not pyproject_path.is_file():
                raise RepoIdentityError("Missing pyproject.toml for Python repository.")
            data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
            project_tbl = data.get("project")
            if not isinstance(project_tbl, dict):
                raise RepoIdentityError("pyproject.toml missing [project] table.")
            pkg_name = str(project_tbl.get("name", "")).strip().lower()
            if pkg_name != allowed_cfg.package_identity.lower():
                raise RepoIdentityError(
                    f"Package name mismatch: expected '{allowed_cfg.package_identity}', got '{pkg_name}'."
                )
            checks["package_metadata"] = True
            version = _extract_python_version_static(root, project_tbl)

            has_tests_dir = (root / "tests").is_dir()
            pytest_cfg = (
                "pytest" in pyproject_path.read_text(encoding="utf-8").lower()
                or (root / "pytest.ini").is_file()
                or (root / "tests" / "conftest.py").is_file()
            )
            if not (has_tests_dir and pytest_cfg):
                raise RepoIdentityError(
                    f"Expected test framework '{allowed_cfg.test_framework}' and tests/ layout missing."
                )
            checks["test_framework"] = True
            metadata_source = "pyproject.toml"

        elif allowed_cfg.language == "typescript":
            pkg_path = root / "package.json"
            if not pkg_path.is_file():
                raise RepoIdentityError("Missing package.json for TypeScript repository.")
            pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
            if str(pkg.get("name", "")).strip() != allowed_cfg.package_identity:
                raise RepoIdentityError(
                    f"Package name mismatch: expected '{allowed_cfg.package_identity}', got '{pkg.get('name')}'."
                )
            version = str(pkg.get("version")) if pkg.get("version") else None
            scripts_and_deps = json.dumps(pkg).lower()
            if allowed_cfg.test_framework.lower() not in scripts_and_deps:
                raise RepoIdentityError(
                    f"Expected test framework '{allowed_cfg.test_framework}' not found in package.json."
                )
            checks["package_metadata"] = True
            checks["test_framework"] = True
            metadata_source = "package.json"

        elif allowed_cfg.language == "cpp":
            cmake_path = root / "CMakeLists.txt"
            if not cmake_path.is_file():
                raise RepoIdentityError("Missing CMakeLists.txt for C++ repository.")
            cmake_text = cmake_path.read_text(encoding="utf-8", errors="replace").lower()
            if allowed_cfg.package_identity.lower() not in cmake_text:
                raise RepoIdentityError(
                    f"Package identity '{allowed_cfg.package_identity}' missing from CMakeLists.txt."
                )
            version = None
            checks["package_metadata"] = True
            checks["test_framework"] = (root / "test").is_dir() or (root / "tests").is_dir()
            if not checks["test_framework"]:
                raise RepoIdentityError("C++ repository test directory missing.")
            metadata_source = "CMakeLists.txt"
        else:
            raise RepoIdentityError(f"Unsupported repository language '{allowed_cfg.language}'.")

        return IdentityVerificationResult(
            slug=allowed_cfg.slug,
            language=allowed_cfg.language,
            package_identity=allowed_cfg.package_identity,
            package_version=version,
            test_framework=allowed_cfg.test_framework,
            license_spdx=allowed_cfg.expected_license_spdx,
            license_file=allowed_cfg.license_metadata_source,
            metadata_source=metadata_source,
            checks=checks,
        )


def is_stable_semver_tag(tag_name: str) -> tuple[bool, Optional[tuple[int, int, int]]]:
    """Return `(True, (major, minor, patch))` strictly for stable X.Y.Z / vX.Y.Z tags."""
    cleaned = tag_name.strip()
    if _PRERELEASE_MARKER_RE.search(cleaned):
        return False, None
    match = _STABLE_SEMVER_TAG_RE.match(cleaned)
    if not match:
        return False, None
    return True, (int(match.group(1)), int(match.group(2)), int(match.group(3)))


class CommitSelector:
    """Selects and verifies stable git commits without hardcoding target SHAs."""

    def __init__(self, *, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()

    def _list_tags(self, repo_path: Path) -> list[str]:
        proc = run_git_command("tag", ["--list"], cwd=repo_path, settings=self.settings)
        if proc.returncode != 0:
            raise CommitSelectionError(f"Failed to list git tags: {proc.stderr.strip()}")
        return [line.strip() for line in proc.stdout.splitlines() if line.strip()]

    def _resolve_ref_metadata(
        self, repo_path: Path, ref_expr: str
    ) -> tuple[str, Optional[str], datetime, str]:
        commit_proc = run_git_command(
            "rev-parse",
            ["--verify", f"{ref_expr}^{{commit}}"],
            cwd=repo_path,
            settings=self.settings,
        )
        if commit_proc.returncode != 0:
            raise CommitSelectionError(
                f"Failed to resolve git commit for '{ref_expr}': {commit_proc.stderr.strip()}"
            )
        commit_sha = commit_proc.stdout.strip()
        if not _SHA40_RE.match(commit_sha):
            raise CommitSelectionError(f"Resolved commit SHA is invalid: '{commit_sha}'.")

        raw_proc = run_git_command(
            "rev-parse", ["--verify", ref_expr], cwd=repo_path, settings=self.settings
        )
        raw_sha = raw_proc.stdout.strip() if raw_proc.returncode == 0 else None
        tag_object_sha = raw_sha if (raw_sha and raw_sha != commit_sha and _SHA40_RE.match(raw_sha)) else None

        show_proc = run_git_command(
            "show",
            ["-s", "--format=%cI%n%s", commit_sha],
            cwd=repo_path,
            settings=self.settings,
        )
        if show_proc.returncode != 0:
            raise CommitSelectionError(
                f"Failed to read commit metadata for '{commit_sha}': {show_proc.stderr.strip()}"
            )
        lines = show_proc.stdout.splitlines()
        ts_raw = lines[0].strip() if lines else ""
        subject = lines[1].strip() if len(lines) > 1 else ""
        try:
            commit_ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00")).astimezone(
                timezone.utc
            )
        except ValueError as exc:
            raise CommitSelectionError(
                f"Invalid ISO commit timestamp '{ts_raw}' for '{commit_sha}'."
            ) from exc
        return commit_sha, tag_object_sha, commit_ts, subject

    def select_and_checkout(
        self,
        repo_path: Path,
        *,
        requested_ref: Optional[str] = None,
        allow_prerelease: Optional[bool] = None,
    ) -> SelectedCommit:
        """
        Resolve `requested_ref` (or the latest stable semver tag when None), enforce
        stability rules, checkout the verified commit, and return full metadata.
        """
        root = Path(repo_path).resolve(strict=False)
        allow_pre = (
            self.settings.allow_prerelease_baseline
            if allow_prerelease is None
            else allow_prerelease
        )
        tags = set(self._list_tags(root))

        chosen_ref = validate_git_ref_input(requested_ref) if requested_ref and requested_ref.strip() else ""
        is_prerelease = False

        if not chosen_ref:
            stable_candidates: list[tuple[tuple[int, int, int], str]] = []
            for tag in tags:
                ok, ver = is_stable_semver_tag(tag)
                if ok and ver is not None:
                    stable_candidates.append((ver, tag))
            if stable_candidates:
                stable_candidates.sort(key=lambda item: item[0], reverse=True)
                chosen_ref = stable_candidates[0][1]
            elif allow_pre and tags:
                chosen_ref = sorted(tags)[-1]
                is_prerelease = True
            else:
                raise CommitSelectionError(
                    "No stable release tags found in repository and ALLOW_PRERELEASE_BASELINE is disabled."
                )
            ref_expr = f"refs/tags/{chosen_ref}"
        elif chosen_ref in tags or f"refs/tags/{chosen_ref}" in tags:
            tag_name = chosen_ref.removeprefix("refs/tags/")
            stable_ok, _ = is_stable_semver_tag(tag_name)
            if not stable_ok:
                is_prerelease = True
                if not allow_pre:
                    raise CommitSelectionError(
                        f"Tag '{tag_name}' is not a stable release tag and ALLOW_PRERELEASE_BASELINE=False."
                    )
            chosen_ref = tag_name
            ref_expr = f"refs/tags/{tag_name}"
        elif _SHA40_RE.match(chosen_ref):
            # Explicit 40-char commit SHA; verify whether any pointing tag is pre-release-only
            ref_expr = chosen_ref
        else:
            # Reject moving branches like main/master/HEAD unless allow_prerelease explicitly enabled
            if not allow_pre:
                raise CommitSelectionError(
                    f"Ref '{chosen_ref}' is neither a stable tag nor a full 40-char commit SHA."
                )
            is_prerelease = True
            ref_expr = chosen_ref

        commit_sha, tag_object_sha, commit_ts, subject = self._resolve_ref_metadata(
            root, ref_expr
        )
        co_proc = run_git_command(
            "checkout", ["--detach", commit_sha], cwd=root, settings=self.settings
        )
        if co_proc.returncode != 0:
            raise CommitSelectionError(
                f"Failed to check out resolved commit '{commit_sha}': {co_proc.stderr.strip()}"
            )

        return SelectedCommit(
            git_ref=chosen_ref,
            commit_sha=commit_sha,
            tag_object_sha=tag_object_sha,
            commit_timestamp=commit_ts,
            commit_subject=subject,
            is_prerelease=is_prerelease,
        )


def archive_commit_to_artifact(
    db: Session,
    *,
    store: ArtifactStore,
    repo_path: Path,
    commit_sha: str,
    owner_id: str,
    project_id: Optional[str],
    job_id: Optional[str],
    repo_slug: str,
    settings: Optional[Settings] = None,
) -> Artifact:
    """Export an immutable gzipped tar archive of `commit_sha` into ArtifactStore."""
    cfg = settings or get_settings()
    if not _SHA40_RE.match(commit_sha):
        raise CommitSelectionError(f"Invalid commit_sha '{commit_sha}'.")

    slug_safe = repo_slug.replace("/", "_")
    logical_name = f"{slug_safe}_{commit_sha[:12]}_snapshot.tar.gz"
    pm = PathManager.from_settings(cfg)
    pm.ensure_base_directories()
    arch_dir = pm.get_temp_dir(f"arch_{uuid.uuid4().hex[:12]}", create=True)
    tmp_path = arch_dir / logical_name

    try:
        proc = run_git_command(
            "archive",
            ["--format=tar.gz", f"--output={tmp_path}", commit_sha],
            cwd=repo_path,
            settings=cfg,
        )
        if proc.returncode != 0:
            raise RepoAcquisitionError(
                f"git archive failed for '{commit_sha}': {redact_string(proc.stderr.strip())}"
            )
        archive_size = tmp_path.stat().st_size
        if archive_size > store.max_artifact_size_bytes:
            raise ArtifactSizeLimitError(
                f"Snapshot archive size {archive_size} bytes exceeds limit "
                f"{store.max_artifact_size_bytes} bytes."
            )
        archive_bytes = tmp_path.read_bytes()
    finally:
        pm.cleanup_temp_dir(arch_dir)

    return store.store_bytes(
        db,
        data=archive_bytes,
        logical_name=logical_name,
        artifact_type="repo_snapshot",
        owner_id=owner_id,
        media_type="application/gzip",
        project_id=project_id,
        job_id=job_id,
    )


def persist_verified_snapshot(
    db: Session,
    *,
    repository_id: str,
    selected: SelectedCommit,
    clean_result: CleanVerificationResult,
    identity_result: IdentityVerificationResult,
    mirror_artifact_id: Optional[str] = None,
) -> RepositorySnapshot:
    """Persist or idempotently refresh a verified `RepositorySnapshot` record."""
    verification_payload = {
        "origin_url": clean_result.origin_url,
        "remotes": clean_result.remotes,
        "fsck_ok": clean_result.fsck_ok,
        "dirty_entries": clean_result.dirty_entries,
        "submodules": clean_result.submodules,
        "symlink_escapes": clean_result.symlink_escapes,
        "identity": asdict(identity_result),
        "commit_subject": selected.commit_subject,
        "is_prerelease": selected.is_prerelease,
    }
    existing = SnapshotRepository.get_by_repo_and_sha(
        db, repository_id, selected.commit_sha
    )
    if existing is not None:
        existing.git_ref = selected.git_ref
        existing.is_clean = clean_result.is_clean
        existing.repo_size_bytes = clean_result.repo_size_bytes
        if mirror_artifact_id is not None:
            existing.mirror_artifact_id = mirror_artifact_id
        existing.tag_object_sha = selected.tag_object_sha
        existing.commit_timestamp = selected.commit_timestamp
        existing.package_version = identity_result.package_version
        existing.license_spdx = identity_result.license_spdx
        existing.verification_json = verification_payload
        db.flush()
        return existing

    return SnapshotRepository.create(
        db,
        repository_id=repository_id,
        git_ref=selected.git_ref,
        commit_sha=selected.commit_sha,
        is_clean=clean_result.is_clean,
        repo_size_bytes=clean_result.repo_size_bytes,
        mirror_artifact_id=mirror_artifact_id,
        tag_object_sha=selected.tag_object_sha,
        commit_timestamp=selected.commit_timestamp,
        package_version=identity_result.package_version,
        license_spdx=identity_result.license_spdx,
        verification_json=verification_payload,
    )

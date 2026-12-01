"""
Typed repository allowlist loader and canonical identity validator.

Enforces the official competition repository allowlist (`pallets/click`,
`colinhacks/zod`, `open-source-parsers/jsoncpp`) without hardcoding
repository URLs or operational defaults inside application modules.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, Field, model_validator

from core.config import ConfigurationError, get_settings

OFFICIAL_ALLOWED_REPOS: dict[str, tuple[str, str]] = {
    "pallets/click": ("pallets", "click"),
    "colinhacks/zod": ("colinhacks", "zod"),
    "open-source-parsers/jsoncpp": ("open-source-parsers", "jsoncpp"),
}


class AllowlistError(ValueError):
    """Raised when repository allowlist configuration or lookup validation fails."""


class AllowedRepositoryConfig(BaseModel):
    """Schema-validated metadata for one allowlisted repository."""

    slug: str = Field(..., min_length=3, max_length=128)
    owner: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=64)
    canonical_url: str = Field(..., min_length=10, max_length=256)
    language: str = Field(..., min_length=1, max_length=32)
    package_identity: str = Field(..., min_length=1, max_length=64)
    test_framework: str = Field(..., min_length=1, max_length=32)
    install_command: str = Field(..., min_length=1, max_length=256)
    test_command: str = Field(..., min_length=1, max_length=256)
    development_commands: list[str] = Field(..., min_length=1)
    license_metadata_source: str = Field(..., min_length=1, max_length=128)
    expected_license_spdx: str = Field(..., min_length=1, max_length=64)

    @model_validator(mode="after")
    def _validate_canonical_identity(self) -> "AllowedRepositoryConfig":
        expected_slug = f"{self.owner}/{self.name}"
        if self.slug != expected_slug:
            raise ValueError(
                f"Repository slug '{self.slug}' must match '{expected_slug}'."
            )
        if self.slug not in OFFICIAL_ALLOWED_REPOS:
            raise ValueError(
                f"Repository '{self.slug}' is not in the official competition allowlist."
            )
        expected_url = f"https://github.com/{self.owner}/{self.name}.git"
        if self.canonical_url != expected_url:
            raise ValueError(
                f"canonical_url '{self.canonical_url}' must equal '{expected_url}'."
            )
        return self


class RepositoryAllowlist(BaseModel):
    """Validated collection of allowlisted repositories."""

    schema_version: str = Field(..., min_length=1)
    default_repository: str = Field(..., min_length=3)
    repositories: list[AllowedRepositoryConfig] = Field(..., min_length=1)

    @model_validator(mode="after")
    def _validate_collection(self) -> "RepositoryAllowlist":
        slugs = [repo.slug for repo in self.repositories]
        if len(slugs) != len(set(slugs)):
            raise ValueError("Duplicate repository entries in allowlist.")
        if self.default_repository not in slugs:
            raise ValueError(
                f"default_repository '{self.default_repository}' is not present in repositories."
            )
        return self

    def by_slug(self) -> dict[str, AllowedRepositoryConfig]:
        return {repo.slug: repo for repo in self.repositories}

    def get(self, slug_or_url: str) -> AllowedRepositoryConfig:
        return validate_repository_identity(slug_or_url, allowlist=self)


def _normalize_repo_identifier(slug_or_url: str) -> str:
    """
    Strictly extract `<owner>/<repo>` from either a slug (`pallets/click`)
    or canonical HTTPS GitHub URL (`https://github.com/pallets/click[.git]`).
    Rejects non-HTTPS schemes, userinfo spoofing, untrusted hosts, and extra segments.
    """
    raw = (slug_or_url or "").strip()
    if not raw:
        raise AllowlistError("Repository identifier cannot be empty.")

    if "://" in raw or raw.startswith(("git@", "http:", "https:", "ssh:", "file:")):
        parsed = urlsplit(raw)
        if parsed.scheme.lower() != "https":
            raise AllowlistError(
                f"Only HTTPS GitHub URLs are permitted, got scheme '{parsed.scheme}'."
            )
        if parsed.username or parsed.password:
            raise AllowlistError("Repository URL must not contain embedded userinfo.")
        if (parsed.hostname or "").lower() != "github.com" or parsed.port is not None:
            raise AllowlistError(
                f"Untrusted repository host '{parsed.netloc}'. Only github.com is permitted."
            )
        if parsed.query or parsed.fragment:
            raise AllowlistError("Repository URL must not contain query or fragment components.")
        path = parsed.path.strip("/")
        if path.endswith(".git"):
            path = path[:-4]
        parts = path.split("/")
        if len(parts) != 2 or not all(parts):
            raise AllowlistError(
                f"Repository URL path must be '/<owner>/<repo>', got '{parsed.path}'."
            )
        return f"{parts[0]}/{parts[1]}"

    # Slug form: must be exact <owner>/<repo> with no query/path tricks
    if any(ch in raw for ch in ("\\", "?", "#", "@", ":", " ")):
        raise AllowlistError(f"Invalid repository identifier '{raw}'.")
    cleaned = raw[:-4] if raw.endswith(".git") else raw
    parts = cleaned.strip("/").split("/")
    if len(parts) != 2 or not all(parts) or raw.startswith("/") or raw.endswith("/"):
        raise AllowlistError(
            f"Repository slug must be '<owner>/<repo>', got '{raw}'."
        )
    return f"{parts[0]}/{parts[1]}"


def load_repository_allowlist(path: Optional[Path | str] = None) -> RepositoryAllowlist:
    """Load and validate the repository allowlist YAML file."""
    target = Path(path) if path is not None else get_settings().repo_allowlist_path
    if not target.is_file():
        raise ConfigurationError(f"Repository allowlist file not found: {target}")
    try:
        raw_data = yaml.safe_load(target.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ConfigurationError(
            f"Failed to parse repository allowlist YAML '{target}': {exc}"
        ) from exc
    if not isinstance(raw_data, dict):
        raise ConfigurationError(f"Repository allowlist '{target}' must be a YAML mapping.")
    try:
        return RepositoryAllowlist.model_validate(raw_data)
    except Exception as exc:
        raise ConfigurationError(
            f"Invalid repository allowlist schema in '{target}': {exc}"
        ) from exc


@lru_cache(maxsize=4)
def _cached_allowlist(path_str: str) -> RepositoryAllowlist:
    return load_repository_allowlist(Path(path_str))


def get_repository_allowlist(path: Optional[Path | str] = None) -> RepositoryAllowlist:
    """Return cached validated repository allowlist for the configured path."""
    target = Path(path) if path is not None else get_settings().repo_allowlist_path
    return _cached_allowlist(str(target.resolve(strict=False)))


def reset_allowlist_cache() -> None:
    _cached_allowlist.cache_clear()


def validate_repository_identity(
    slug_or_url: str,
    allowlist: Optional[RepositoryAllowlist] = None,
) -> AllowedRepositoryConfig:
    """
    Validate that a user/config-supplied slug or GitHub URL resolves strictly to one
    of the officially permitted repositories in the loaded allowlist.
    """
    normalized_slug = _normalize_repo_identifier(slug_or_url)
    if normalized_slug not in OFFICIAL_ALLOWED_REPOS:
        raise AllowlistError(
            f"Repository '{normalized_slug}' is not permitted by the official allowlist."
        )
    active_allowlist = allowlist or get_repository_allowlist()
    mapping = active_allowlist.by_slug()
    if normalized_slug not in mapping:
        raise AllowlistError(
            f"Repository '{normalized_slug}' is missing from {get_settings().repo_allowlist_path}."
        )
    return mapping[normalized_slug]

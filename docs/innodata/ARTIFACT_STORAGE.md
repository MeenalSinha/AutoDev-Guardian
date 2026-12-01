# Artifact Storage Architecture — RepoTask Forge

Implemented in [artifacts.py](file:///c:/Users/Meenal%20Sinha/Downloads/AutoDev-Guardian/backend/core/artifacts.py).

---

## 1. Content-Addressed Layout

All artifacts are stored under the configured `ARTIFACT_STORAGE_ROOT` using SHA-256 content addressing:

```text
<ARTIFACT_STORAGE_ROOT>/
    sha256/
        <digest[0:2]>/
            <digest[2:4]>/
                <digest>
```

- Portable logical `storage_key` (`sha256/<prefix2>/<next2>/<digest>`) is persisted in the `artifacts` table alongside `sha256`, `size_bytes`, `media_type`, `artifact_type`, `logical_name`, `owner_id`, `project_id`, `job_id`, `parent_artifact_id`, `retention_policy`, and `expires_at`.
- Absolute machine paths are never stored as portable identifiers.
- User-supplied filenames are never used directly as filesystem paths (`validate_filename()` checks `logical_name` for metadata only).

---

## 2. Reliability & Integrity Guarantees

1. **Atomic Writes:** New content is written to a staging file (`.tmp_<prefix>_*`) inside the target shard directory, flushed with `os.fsync()`, and promoted via atomic `os.replace()`. Interrupted writes clean up staging files in `except` blocks without leaving partial blobs or orphaned DB rows.
2. **Deduplication & Concurrency:** If a content-addressed blob already exists, its SHA-256 digest is verified on disk before deduplication; deletion only unlinks the underlying blob when zero `Artifact` metadata rows still reference that `sha256`.
3. **Integrity Verification on Read:** `retrieve_bytes()` and `verify_artifact()` recompute SHA-256 and compare byte length against the persisted `Artifact` record, raising `ArtifactIntegrityError` if modified or corrupted.
4. **No Silent Path Fallback:** If `ARTIFACT_STORAGE_ROOT` is unavailable, `ArtifactStore` fails explicitly rather than writing elsewhere.

---

## 3. Security Controls

- **Path Containment & Symlink Protection:** All `storage_key` resolutions pass through `PathManager.resolve_within(artifact_storage_root, storage_key)`, rejecting `..`, drive prefixes, null bytes, and symlinks/junctions.
- **Size Limits:** Enforces `MAX_ARTIFACT_SIZE_BYTES` via `ArtifactSizeLimitError`.
- **Ownership Boundary:** `retrieve_bytes()`, `verify_artifact()`, and `delete_artifact()` accept `actor_user_id` and `is_admin`, raising `ArtifactAccessDeniedError` on cross-user access (wired into API RBAC/ownership guards in Phase 3).

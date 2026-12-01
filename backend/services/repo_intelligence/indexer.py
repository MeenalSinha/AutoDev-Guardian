"""Snapshot-pinned Repository Intelligence indexing & persistence service (Phase 7)."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path, PurePosixPath
from typing import Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.artifacts import ArtifactStore
from core.config import Settings, get_settings
from core.repositories import ArtifactRepository, RepositoryIndexRepository
from services.repo_intelligence.adapters import (
    LanguageAdapterRegistry,
    RawReference,
)
from services.repo_intelligence.doc_indexer import index_documentation_files
from services.repo_intelligence.models import (
    ParseDiagnostic,
    RepositoryIntelligenceSnapshot,
    UnsupportedFileRecord,
)
from services.repo_intelligence.retrieval import (
    EmbeddingClient,
    build_deterministic_chunks,
)
from services.repo_intelligence.symbol_graph import SymbolGraph
from services.repo_intelligence.test_mapper import build_test_source_map

_DOC_FILENAMES = frozenset(
    {
        "readme",
        "readme.md",
        "readme.rst",
        "readme.txt",
        "changes",
        "changes.md",
        "changes.rst",
        "changelog",
        "changelog.md",
        "changelog.rst",
        "history.md",
        "history.rst",
        "release.md",
        "pyproject.toml",
        "setup.cfg",
        "package.json",
        "cmakelists.txt",
    }
)
_DOC_EXTENSIONS = frozenset({".md", ".rst"})


class RepoIntelligenceError(RuntimeError):
    """Base error for repository intelligence analysis."""


class RepositoryIntelligenceService:
    """
    Analyzes a checked-out repository snapshot purely via static AST and text parsing.

    Guarantees:
    - Never imports, executes, or adds target repository code to `sys.path`.
    - Reuses cached index by `(snapshot_id, parser_version, chunking_version)` and invalidates
      automatically when the commit/snapshot or parser/chunking versions change.
    """

    def __init__(
        self,
        settings: Optional[Settings] = None,
        *,
        registry: Optional[LanguageAdapterRegistry] = None,
        embedding_client: Optional[EmbeddingClient] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.registry = registry or LanguageAdapterRegistry()
        self.embedding_client = embedding_client or EmbeddingClient(
            provider=self.settings.repo_intel_embedding_provider,
            model=self.settings.repo_intel_embedding_model,
            batch_size=self.settings.repo_intel_embedding_batch_size,
        )

    def build_snapshot_index(
        self,
        *,
        repo_path: Path,
        repo_slug: str,
        commit_sha: str,
        db: Optional[Session] = None,
        snapshot_id: Optional[str] = None,
        project_id: Optional[str] = None,
        job_id: Optional[str] = None,
        owner_id: Optional[str] = None,
        force_rebuild: bool = False,
    ) -> RepositoryIntelligenceSnapshot:
        """Analyze `repo_path` statically and persist/reuse snapshot-tied index."""
        parser_ver = self.settings.repo_intel_parser_version
        chunk_ver = self.settings.repo_intel_chunking_version

        if (
            db is not None
            and snapshot_id is not None
            and not force_rebuild
        ):
            existing = self.load_cached_index(
                db=db,
                snapshot_id=snapshot_id,
                owner_id=owner_id,
                parser_version=parser_ver,
                chunking_version=chunk_ver,
            )
            if existing is not None and existing.commit_sha == commit_sha:
                return existing

        root = repo_path.resolve()
        if not root.is_dir():
            raise RepoIntelligenceError(f"Repository path does not exist: {root}")

        ignored_dirs = set(self.settings.repo_intel_ignored_dirs)
        max_file_bytes = int(self.settings.repo_intel_max_file_bytes)
        max_repo_files = int(self.settings.repo_intel_max_repo_files)

        file_contents: dict[str, str] = {}
        doc_files: dict[str, str] = {}
        indexed_files: list[str] = []
        unsupported_files: list[UnsupportedFileRecord] = []
        symbols = []
        raw_references: list[RawReference] = []
        diagnostics = []
        exports_by_module: dict[str, list[str]] = {}
        seen_languages: set[str] = set()

        scanned = 0
        truncated_at_limit = False
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            if truncated_at_limit:
                break
            dirnames[:] = sorted(
                d
                for d in dirnames
                if d not in ignored_dirs and not (Path(dirpath) / d).is_symlink()
            )
            for fname in sorted(filenames):
                if scanned >= max_repo_files:
                    truncated_at_limit = True
                    unsupported_files.append(
                        UnsupportedFileRecord(
                            file_path="<repository>",
                            extension="",
                            reason=f"Repository scan truncated at configured max_repo_files={max_repo_files}.",
                        )
                    )
                    break
                full_path = Path(dirpath) / fname
                if full_path.is_symlink():
                    rel_sym = full_path.relative_to(root).as_posix()
                    unsupported_files.append(
                        UnsupportedFileRecord(
                            file_path=rel_sym,
                            extension=full_path.suffix.lower(),
                            reason="Skipped symlink inside repository for path-traversal safety.",
                        )
                    )
                    continue
                scanned += 1
                rel_posix = full_path.relative_to(root).as_posix()
                ext = full_path.suffix.lower()
                low_name = fname.lower()

                adapter = self.registry.get_for_extension(ext)
                is_doc = (
                    low_name in _DOC_FILENAMES
                    or low_name.startswith("readme")
                    or low_name.startswith("changes")
                    or low_name.startswith("changelog")
                    or ext in _DOC_EXTENSIONS
                )

                if adapter is None and not is_doc:
                    continue

                try:
                    size = full_path.stat().st_size
                except OSError:
                    continue
                if size > max_file_bytes:
                    unsupported_files.append(
                        UnsupportedFileRecord(
                            file_path=rel_posix,
                            extension=ext,
                            reason=f"Skipped oversized file ({size} bytes > limit {max_file_bytes}).",
                        )
                    )
                    continue

                try:
                    raw_bytes = full_path.read_bytes()
                    if b"\x00" in raw_bytes:
                        unsupported_files.append(
                            UnsupportedFileRecord(
                                file_path=rel_posix,
                                extension=ext,
                                reason="Skipped binary file containing NUL bytes.",
                            )
                        )
                        continue
                    try:
                        text = raw_bytes.decode("utf-8", errors="strict")
                    except UnicodeDecodeError as ude:
                        diagnostics.append(
                            ParseDiagnostic(
                                file_path=rel_posix,
                                language=adapter.language if adapter else "text",
                                line_number=1,
                                error=f"Invalid UTF-8 byte sequence at offset {ude.start}; decoded with replacement characters.",
                            )
                        )
                        text = raw_bytes.decode("utf-8", errors="replace")
                except OSError as exc:
                    unsupported_files.append(
                        UnsupportedFileRecord(
                            file_path=rel_posix,
                            extension=ext,
                            reason=f"Read error: {exc}",
                        )
                    )
                    continue

                if is_doc:
                    doc_files[rel_posix] = text
                    indexed_files.append(rel_posix)
                    continue

                if adapter is not None:
                    if not adapter.is_implemented:
                        unsupported_files.append(
                            UnsupportedFileRecord(
                                file_path=rel_posix,
                                extension=ext,
                                reason=f"{adapter.language} static adapter is not yet implemented.",
                            )
                        )
                        continue
                    parsed = adapter.parse_file(rel_posix, text)
                    seen_languages.add(adapter.language)
                    file_contents[rel_posix] = text
                    indexed_files.append(rel_posix)
                    symbols.extend(parsed.symbols)
                    raw_references.extend(parsed.raw_references)
                    diagnostics.extend(parsed.diagnostics)
                    if parsed.exports:
                        exports_by_module[parsed.module_name] = parsed.exports

        graph = SymbolGraph.build(symbols, raw_references)
        docs = index_documentation_files(doc_files, graph.symbols)
        test_links = build_test_source_map(graph)
        subsystems = graph.build_subsystem_profiles(test_links=test_links, docs=docs)
        chunks = build_deterministic_chunks(
            file_contents=file_contents,
            symbols=graph.symbols,
            docs=docs,
            settings=self.settings,
        )

        # Genuine embeddings only (never fabricated)
        embedding_vectors: dict[str, list[float]] = {}
        embedding_complete = False
        embedding_dims: Optional[int] = (
            int(self.settings.repo_intel_embedding_dimensions)
            if self.settings.repo_intel_embedding_dimensions > 0
            else None
        )
        if chunks and self.embedding_client.is_available():
            vecs, ok = self.embedding_client.embed_texts([c.content for c in chunks])
            if ok and len(vecs) == len(chunks):
                for ch, vec in zip(chunks, vecs):
                    embedding_vectors[ch.chunk_id] = vec
                embedding_complete = True
                if vecs and vecs[0]:
                    embedding_dims = len(vecs[0])

        status = "ready" if embedding_complete else "incomplete"
        snapshot = RepositoryIntelligenceSnapshot(
            snapshot_id=snapshot_id,
            repo_slug=repo_slug,
            commit_sha=commit_sha,
            parser_version=parser_ver,
            chunking_version=chunk_ver,
            embedding_provider=self.embedding_client.provider,
            embedding_model=self.embedding_client.model,
            embedding_dimensions=embedding_dims,
            embedding_complete=embedding_complete,
            status=status,
            file_count=len(indexed_files),
            indexed_files=sorted(indexed_files),
            supported_languages=sorted(seen_languages),
            unsupported_files=unsupported_files,
            diagnostics=diagnostics,
            subsystems=subsystems,
            symbols=graph.symbols,
            edges=graph.edges,
            docs=docs,
            test_mappings=test_links,
            chunks=chunks,
            exports_by_module=exports_by_module,
            embedding_vectors=embedding_vectors,
        )
        serialized = snapshot.model_dump_json(indent=2).encode("utf-8")
        snapshot.checksum_sha256 = hashlib.sha256(serialized).hexdigest()

        if db is not None and snapshot_id is not None and owner_id is not None:
            store = ArtifactStore.from_settings(self.settings)
            stored = store.store_bytes(
                db,
                owner_id=owner_id,
                artifact_type="repo_index",
                logical_name=f"repo_index_{commit_sha[:12]}.json",
                data=snapshot.model_dump_json().encode("utf-8"),
                media_type="application/json",
                project_id=project_id,
                job_id=job_id,
            )
            try:
                with db.begin_nested():
                    row = RepositoryIndexRepository.upsert(
                        db,
                        snapshot_id=snapshot_id,
                        parser_version=parser_ver,
                        chunking_version=chunk_ver,
                        status=snapshot.status,
                        embedding_provider=snapshot.embedding_provider,
                        embedding_model=snapshot.embedding_model or None,
                        embedding_dimensions=snapshot.embedding_dimensions,
                        embedding_complete=snapshot.embedding_complete,
                        file_count=snapshot.file_count,
                        symbol_count=len(snapshot.symbols),
                        doc_count=len(snapshot.docs),
                        chunk_count=len(snapshot.chunks),
                        test_mapping_count=len(snapshot.test_mappings),
                        supported_languages_json=snapshot.supported_languages,
                        unsupported_files_json=[u.model_dump() for u in snapshot.unsupported_files],
                        subsystems_json=[s.model_dump() for s in snapshot.subsystems],
                        index_artifact_id=str(stored.id),
                        checksum_sha256=snapshot.checksum_sha256,
                    )
                    snapshot.index_id = str(row.id)
                    db.flush()
            except IntegrityError:
                existing_snap = self.load_cached_index(
                    db=db,
                    snapshot_id=snapshot_id,
                    owner_id=owner_id,
                    parser_version=parser_ver,
                    chunking_version=chunk_ver,
                )
                if existing_snap is not None:
                    return existing_snap
                raise

        return snapshot

    def load_cached_index(
        self,
        *,
        db: Session,
        snapshot_id: str,
        owner_id: Optional[str] = None,
        parser_version: Optional[str] = None,
        chunking_version: Optional[str] = None,
    ) -> Optional[RepositoryIntelligenceSnapshot]:
        pv = parser_version or self.settings.repo_intel_parser_version
        cv = chunking_version or self.settings.repo_intel_chunking_version
        row = RepositoryIndexRepository.get_by_snapshot_and_versions(
            db, snapshot_id, parser_version=pv, chunking_version=cv
        )
        if row is None or not row.index_artifact_id:
            return None
        art = ArtifactRepository.get(db, str(row.index_artifact_id))
        if art is None:
            return None
        store = ArtifactStore.from_settings(self.settings)
        try:
            _rec, raw = store.retrieve_bytes(
                db,
                str(art.id),
                actor_user_id=owner_id or str(art.owner_id),
                allow_system_access=(owner_id is None),
            )
            snap = RepositoryIntelligenceSnapshot.model_validate_json(raw.decode("utf-8"))
            snap.index_id = str(row.id)
            return snap
        except Exception:
            return None

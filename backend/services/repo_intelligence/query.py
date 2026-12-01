"""High-level read/query interface over a RepositoryIntelligenceSnapshot."""
from __future__ import annotations

from typing import Any, Optional

from core.config import Settings, get_settings
from services.repo_intelligence.models import (
    DocEntry,
    RepositoryIntelligenceSnapshot,
    RetrievalResult,
    SubsystemProfile,
    SymbolNode,
    TestSourceLink,
)
from services.repo_intelligence.retrieval import EmbeddingClient, HybridRetriever
from services.repo_intelligence.symbol_graph import SymbolGraph


class RepoIntelligenceQuery:
    """Query helper consumed by Stages 6-7, Stage 8 specs, and API inspection routes."""

    def __init__(
        self,
        snapshot: RepositoryIntelligenceSnapshot,
        *,
        settings: Optional[Settings] = None,
        embedding_client: Optional[EmbeddingClient] = None,
    ) -> None:
        self.snapshot = snapshot
        self.settings = settings or get_settings()
        self.graph = SymbolGraph(snapshot.symbols, snapshot.edges)
        self.retriever = HybridRetriever(
            snapshot.chunks,
            settings=self.settings,
            embedding_vectors=snapshot.embedding_vectors,
            embedding_client=embedding_client,
        )

    def overview(self) -> dict[str, Any]:
        pub_symbols = self.graph.public_api_symbols(exclude_tests=True)
        return {
            "index_id": self.snapshot.index_id,
            "snapshot_id": self.snapshot.snapshot_id,
            "repo_slug": self.snapshot.repo_slug,
            "commit_sha": self.snapshot.commit_sha,
            "parser_version": self.snapshot.parser_version,
            "chunking_version": self.snapshot.chunking_version,
            "status": self.snapshot.status,
            "embedding_provider": self.snapshot.embedding_provider,
            "embedding_model": self.snapshot.embedding_model,
            "embedding_complete": self.snapshot.embedding_complete,
            "file_count": self.snapshot.file_count,
            "symbol_count": len(self.snapshot.symbols),
            "public_symbol_count": len(pub_symbols),
            "edge_count": len(self.snapshot.edges),
            "doc_count": len(self.snapshot.docs),
            "test_mapping_count": len(self.snapshot.test_mappings),
            "chunk_count": len(self.snapshot.chunks),
            "supported_languages": list(self.snapshot.supported_languages),
            "unsupported_file_count": len(self.snapshot.unsupported_files),
            "diagnostic_count": len(self.snapshot.diagnostics),
            "subsystems": [s.model_dump() for s in self.snapshot.subsystems],
        }

    def list_subsystems(self, *, exclude_tests: bool = True) -> list[SubsystemProfile]:
        if exclude_tests:
            return [s for s in self.snapshot.subsystems if s.name != "tests"]
        return list(self.snapshot.subsystems)

    def find_symbol(self, name_or_qualname: str) -> list[SymbolNode]:
        return self.graph.find_symbol(name_or_qualname)

    def public_symbols(self, subsystem: Optional[str] = None) -> list[SymbolNode]:
        syms = self.graph.public_api_symbols(exclude_tests=True)
        if subsystem:
            return [s for s in syms if s.subsystem == subsystem]
        return syms

    def impact_radius(self, target: str) -> dict[str, Any]:
        return self.graph.impact_radius(target)

    def search(
        self,
        query: str,
        *,
        top_k: int = 10,
        subsystem: Optional[str] = None,
    ) -> list[RetrievalResult]:
        return self.retriever.search(query, top_k=top_k, subsystem=subsystem)

    def get_tests_for_file(self, source_file: str) -> list[TestSourceLink]:
        norm = source_file.replace("\\", "/").lstrip("/")
        return [
            lnk
            for lnk in self.snapshot.test_mappings
            if lnk.source_file == norm or lnk.source_file.endswith(f"/{norm}")
        ]

    def get_tests_for_symbol(self, symbol_name: str) -> list[TestSourceLink]:
        needle = symbol_name.lower()
        return [
            lnk
            for lnk in self.snapshot.test_mappings
            if lnk.target_symbol
            and (lnk.target_symbol.lower() == needle or lnk.target_symbol.lower().endswith(f".{needle}"))
        ]

    def get_sources_for_test(self, test_file: str) -> list[TestSourceLink]:
        norm = test_file.replace("\\", "/").lstrip("/")
        return [
            lnk
            for lnk in self.snapshot.test_mappings
            if lnk.test_file == norm or lnk.test_file.endswith(f"/{norm}")
        ]

    def search_docs(self, query: str, *, limit: int = 10) -> list[DocEntry]:
        terms = [t for t in query.lower().split() if len(t) >= 2]
        if not terms:
            return self.snapshot.docs[:limit]
        scored: list[tuple[int, DocEntry]] = []
        for doc in self.snapshot.docs:
            hay = f"{doc.title} {doc.section_heading} {doc.content}".lower()
            hits = sum(hay.count(t) for t in terms)
            if hits > 0:
                scored.append((hits, doc))
        scored.sort(key=lambda item: item[0], reverse=True)
        return [doc for _, doc in scored[:limit]]

    def resolve_public_identifier(self, name: str) -> list[SymbolNode]:
        """Case-sensitive and dotted suffix lookup for API/novelty verification."""
        out: list[SymbolNode] = []
        for sym in self.graph.symbols:
            if sym.is_test:
                continue
            if sym.qualname == name or sym.name == name or sym.qualname.endswith(f".{name}"):
                out.append(sym)
        return out

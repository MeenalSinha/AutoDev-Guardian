"""Directed symbol graph, dependency confidence resolution, and subsystem discovery."""
from __future__ import annotations

from collections import defaultdict
from typing import Optional

from services.repo_intelligence.adapters import RawReference
from services.repo_intelligence.models import (
    DependencyEdge,
    EdgeConfidence,
    SubsystemProfile,
    SymbolNode,
)


class SymbolGraph:
    """Static symbol table and dependency graph for a repository snapshot."""

    def __init__(
        self,
        symbols: list[SymbolNode],
        edges: list[DependencyEdge],
    ) -> None:
        self.symbols = symbols
        self.edges = edges

        self._by_id: dict[str, SymbolNode] = {s.symbol_id: s for s in symbols}
        self._by_qualname: dict[str, list[SymbolNode]] = defaultdict(list)
        self._by_name: dict[str, list[SymbolNode]] = defaultdict(list)
        self._by_file: dict[str, list[SymbolNode]] = defaultdict(list)
        self._by_subsystem: dict[str, list[SymbolNode]] = defaultdict(list)
        self._outgoing: dict[str, list[DependencyEdge]] = defaultdict(list)
        self._incoming: dict[str, list[DependencyEdge]] = defaultdict(list)

        for sym in symbols:
            self._by_qualname[sym.qualname].append(sym)
            self._by_name[sym.name].append(sym)
            self._by_file[sym.file_path].append(sym)
            self._by_subsystem[sym.subsystem].append(sym)

        for edge in edges:
            self._outgoing[edge.source_symbol_id].append(edge)
            if edge.target_symbol_id:
                self._incoming[edge.target_symbol_id].append(edge)

    @classmethod
    def build(
        cls,
        symbols: list[SymbolNode],
        raw_references: list[RawReference],
    ) -> "SymbolGraph":
        qualname_map: dict[str, list[SymbolNode]] = defaultdict(list)
        name_map: dict[str, list[SymbolNode]] = defaultdict(list)
        by_id: dict[str, SymbolNode] = {s.symbol_id: s for s in symbols}

        for sym in symbols:
            qualname_map[sym.qualname].append(sym)
            name_map[sym.name].append(sym)

        resolved_edges: list[DependencyEdge] = []
        for ref in raw_references:
            target_id, confidence = cls._resolve_reference(
                ref=ref,
                by_id=by_id,
                qualname_map=qualname_map,
                name_map=name_map,
            )
            resolved_edges.append(
                DependencyEdge(
                    source_symbol_id=ref.source_symbol_id,
                    target_name=ref.target_name,
                    target_symbol_id=target_id,
                    edge_type=ref.edge_type,
                    confidence=confidence,
                    file_path=ref.file_path,
                    line_number=ref.line_number,
                )
            )
        return cls(symbols=symbols, edges=resolved_edges)

    @staticmethod
    def _resolve_reference(
        *,
        ref: RawReference,
        by_id: dict[str, SymbolNode],
        qualname_map: dict[str, list[SymbolNode]],
        name_map: dict[str, list[SymbolNode]],
    ) -> tuple[Optional[str], EdgeConfidence]:
        target = ref.target_name.strip()
        if target in qualname_map:
            matches = qualname_map[target]
            if len(matches) == 1:
                return matches[0].symbol_id, "CONFIRMED_STATIC_REFERENCE"
            return matches[0].symbol_id, "POSSIBLE_REFERENCE"

        # If target matches a unique symbol inside the same file/module (e.g. local call/inheritance)
        src = by_id.get(ref.source_symbol_id)
        if src is not None:
            same_mod_qual = f"{src.module_name}.{target}"
            if same_mod_qual in qualname_map:
                return qualname_map[same_mod_qual][0].symbol_id, "CONFIRMED_STATIC_REFERENCE"

        tail = target.split(".")[-1]
        if tail in name_map:
            candidates = [s for s in name_map[tail] if s.kind != "module"]
            if len(candidates) == 1:
                return candidates[0].symbol_id, "CONFIRMED_STATIC_REFERENCE"
            if candidates:
                # Prefer non-test match if unambiguous among production symbols
                prod = [s for s in candidates if not s.is_test]
                if len(prod) == 1:
                    return prod[0].symbol_id, "POSSIBLE_REFERENCE"
                return prod[0].symbol_id if prod else candidates[0].symbol_id, "POSSIBLE_REFERENCE"

        if ref.module_hint and ref.module_hint in qualname_map:
            return qualname_map[ref.module_hint][0].symbol_id, "CONFIRMED_STATIC_REFERENCE"

        return None, "UNRESOLVED_REFERENCE"

    def get(self, symbol_id: str) -> Optional[SymbolNode]:
        return self._by_id.get(symbol_id)

    def find_symbol(self, name_or_qualname: str) -> list[SymbolNode]:
        if name_or_qualname in self._by_qualname:
            return list(self._by_qualname[name_or_qualname])
        if name_or_qualname in self._by_name:
            return list(self._by_name[name_or_qualname])
        needle = name_or_qualname.lower()
        return [
            s
            for s in self.symbols
            if needle in s.qualname.lower() or needle in s.name.lower()
        ]

    def public_api_symbols(self, *, exclude_tests: bool = True) -> list[SymbolNode]:
        return [
            s
            for s in self.symbols
            if s.is_public and (not exclude_tests or not s.is_test) and s.kind != "module"
        ]

    def symbols_in_file(self, file_path: str) -> list[SymbolNode]:
        return list(self._by_file.get(file_path, []))

    def get_dependencies(self, symbol_id: str) -> list[DependencyEdge]:
        return list(self._outgoing.get(symbol_id, []))

    def get_dependents(self, symbol_id: str) -> list[DependencyEdge]:
        return list(self._incoming.get(symbol_id, []))

    def impact_radius(self, target: str) -> dict[str, object]:
        """Compute impacted files and symbols referencing a symbol or file."""
        matched_symbols = self.find_symbol(target)
        if not matched_symbols and target in self._by_file:
            matched_symbols = self._by_file[target]

        target_ids = {s.symbol_id for s in matched_symbols}
        direct_dependents: list[DependencyEdge] = []
        for sid in target_ids:
            direct_dependents.extend(self._incoming.get(sid, []))

        impacted_files = sorted({edge.file_path for edge in direct_dependents})
        impacted_symbols = sorted(
            {
                self._by_id[edge.source_symbol_id].qualname
                for edge in direct_dependents
                if edge.source_symbol_id in self._by_id
            }
        )
        return {
            "query": target,
            "matched_symbols": [s.qualname for s in matched_symbols],
            "dependent_edge_count": len(direct_dependents),
            "impacted_files": impacted_files,
            "impacted_symbols": impacted_symbols,
        }

    def build_subsystem_profiles(
        self,
        *,
        test_links: Optional[list[object]] = None,
        docs: Optional[list[object]] = None,
    ) -> list[SubsystemProfile]:
        tests_by_source_file: dict[str, set[str]] = defaultdict(set)
        mapping_count_by_file: dict[str, int] = defaultdict(int)
        for link in test_links or []:
            sf = getattr(link, "source_file", None)
            tf = getattr(link, "test_file", None)
            if sf and tf:
                tests_by_source_file[sf].add(tf)
                mapping_count_by_file[sf] += 1

        docs_by_file: dict[str, int] = defaultdict(int)
        for d in docs or []:
            fp = getattr(d, "file_path", None)
            if fp:
                docs_by_file[fp] += 1

        profiles: list[SubsystemProfile] = []
        for subsystem in sorted(self._by_subsystem.keys()):
            syms = self._by_subsystem[subsystem]
            files = sorted({s.file_path for s in syms})
            non_mod = [s for s in syms if s.kind != "module"]
            pub = [s for s in non_mod if s.is_public]
            ext_points = [
                s.qualname
                for s in pub
                if s.kind == "class" or any("decorator" in s.docstring.lower() or s.decorators for _ in [0])
            ][:10]
            linked_test_files: set[str] = set()
            mapping_total = 0
            doc_total = 0
            for fp in files:
                linked_test_files.update(tests_by_source_file.get(fp, set()))
                mapping_total += mapping_count_by_file.get(fp, 0)
                doc_total += docs_by_file.get(fp, 0)

            profiles.append(
                SubsystemProfile(
                    name=subsystem,
                    module_paths=files,
                    file_count=len(files),
                    symbol_count=len(non_mod),
                    public_api_count=len(pub),
                    test_file_count=len(linked_test_files),
                    test_mapping_count=mapping_total,
                    doc_count=doc_total,
                    extension_points=ext_points,
                    summary=(
                        f"{subsystem}: {len(files)} files, {len(non_mod)} symbols "
                        f"({len(pub)} public), {len(linked_test_files)} mapped test files"
                    ),
                )
            )
        return profiles

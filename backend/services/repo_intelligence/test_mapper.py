"""Static test-to-source mapping with explicit confidence tiers (Phase 7)."""
from __future__ import annotations

import re
from collections import defaultdict
from pathlib import PurePosixPath

from services.repo_intelligence.models import (
    DependencyEdge,
    SymbolNode,
    TestConfidenceTier,
    TestSourceLink,
)
from services.repo_intelligence.symbol_graph import SymbolGraph

_TIER_ORDER: dict[TestConfidenceTier, int] = {
    "DIRECT_IMPORT": 1,
    "EXPLICIT_SYMBOL_REFERENCE": 2,
    "CALL_RELATIONSHIP": 3,
    "MODULE_CONVENTION": 4,
    "HEURISTIC_MATCH": 5,
}


def build_test_source_map(graph: SymbolGraph) -> list[TestSourceLink]:
    """
    Build static bidirectional test-to-source links from SymbolGraph without executing tests.
    """
    prod_symbols = [s for s in graph.symbols if not s.is_test]
    test_symbols = [s for s in graph.symbols if s.is_test]
    if not prod_symbols or not test_symbols:
        return []

    prod_files = sorted({s.file_path for s in prod_symbols})
    prod_by_file: dict[str, list[SymbolNode]] = defaultdict(list)
    prod_by_stem: dict[str, list[str]] = defaultdict(list)
    for s in prod_symbols:
        prod_by_file[s.file_path].append(s)
    for fp in prod_files:
        stem = PurePosixPath(fp).stem.lower()
        if stem != "__init__":
            prod_by_stem[stem].append(fp)

    test_files = sorted({s.file_path for s in test_symbols})
    links: list[TestSourceLink] = []
    seen_keys: set[tuple[str, str, str, str]] = set()

    def _add_link(
        *,
        test_file: str,
        test_symbol: str | None,
        test_line: int,
        source_file: str,
        target_symbol: str | None,
        tier: TestConfidenceTier,
        evidence: str,
    ) -> None:
        key = (test_file, source_file, target_symbol or "", tier)
        if key in seen_keys:
            return
        seen_keys.add(key)
        links.append(
            TestSourceLink(
                test_file=test_file,
                test_symbol=test_symbol,
                test_line=test_line,
                source_file=source_file,
                target_symbol=target_symbol,
                confidence_tier=tier,
                evidence=evidence,
            )
        )

    # 1-3: Traverse AST dependency edges starting from test symbols
    for edge in graph.edges:
        src = graph.get(edge.source_symbol_id)
        if src is None or not src.is_test:
            continue
        target = graph.get(edge.target_symbol_id) if edge.target_symbol_id else None
        if target is None or target.is_test:
            continue

        if edge.edge_type == "imports":
            tier: TestConfidenceTier = "DIRECT_IMPORT"
            ev = f"imports '{edge.target_name}'"
        elif edge.edge_type in ("inherits", "decorates", "uses"):
            tier = "EXPLICIT_SYMBOL_REFERENCE"
            ev = f"{edge.edge_type} '{edge.target_name}'"
        else:
            tier = (
                "EXPLICIT_SYMBOL_REFERENCE"
                if edge.confidence == "CONFIRMED_STATIC_REFERENCE"
                else "CALL_RELATIONSHIP"
            )
            ev = f"calls '{edge.target_name}'"

        _add_link(
            test_file=src.file_path,
            test_symbol=src.qualname if src.kind != "module" else None,
            test_line=edge.line_number,
            source_file=target.file_path,
            target_symbol=target.qualname if target.kind != "module" else None,
            tier=tier,
            evidence=ev,
        )

    # 4: Module naming conventions (e.g. tests/test_formatting.py -> src/click/formatting.py)
    for tf in test_files:
        stem = PurePosixPath(tf).stem.lower()
        stripped = re.sub(r"^test_", "", stem)
        stripped = re.sub(r"_test$", "", stripped)
        for cand_fp in prod_by_stem.get(stripped, []):
            _add_link(
                test_file=tf,
                test_symbol=None,
                test_line=1,
                source_file=cand_fp,
                target_symbol=None,
                tier="MODULE_CONVENTION",
                evidence=f"filename convention '{PurePosixPath(tf).name}' -> '{PurePosixPath(cand_fp).name}'",
            )

        # 5: Heuristic token overlap fallback only if test file has zero direct links yet
        if not any(lnk.test_file == tf for lnk in links):
            tokens = {t for t in stripped.split("_") if len(t) >= 3}
            for fp in prod_files:
                fp_tokens = set(re.split(r"[^a-z0-9]+", PurePosixPath(fp).stem.lower()))
                overlap = tokens & fp_tokens
                if overlap:
                    _add_link(
                        test_file=tf,
                        test_symbol=None,
                        test_line=1,
                        source_file=fp,
                        target_symbol=None,
                        tier="HEURISTIC_MATCH",
                        evidence=f"token overlap {sorted(overlap)}",
                    )

    links.sort(key=lambda x: (_TIER_ORDER[x.confidence_tier], x.source_file, x.test_file, x.test_line))
    return links

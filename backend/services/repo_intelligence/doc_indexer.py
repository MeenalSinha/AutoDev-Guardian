"""Documentation, changelog, package-metadata, and docstring indexer (Phase 7)."""
from __future__ import annotations

import hashlib
import re
from pathlib import PurePosixPath
from typing import Iterable

from services.repo_intelligence.models import DocEntry, SymbolNode

_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_RST_UNDERLINE_CHARS = set("=-~^*+#`_")
_BACKTICK_IDENT_RE = re.compile(r"`([A-Za-z_][A-Za-z0-9_.]*)`")


def _doc_id(file_path: str, heading: str, start_line: int) -> str:
    digest = hashlib.sha256(f"{file_path}:{heading}:{start_line}".encode("utf-8")).hexdigest()[:12]
    return f"doc_{digest}"


def _classify_doc_source_type(rel_path: str) -> str:
    name = PurePosixPath(rel_path.replace("\\", "/")).name.lower()
    if name.startswith("readme"):
        return "readme"
    if any(k in name for k in ("change", "changelog", "history", "release", "news")):
        return "changelog"
    if name in ("pyproject.toml", "setup.cfg", "package.json", "cmakelists.txt"):
        return "package_metadata"
    if name.endswith(".rst"):
        return "rst"
    return "markdown"


def _find_related_symbols(text: str, known_symbol_names: set[str]) -> list[str]:
    if not known_symbol_names or not text:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for match in _BACKTICK_IDENT_RE.finditer(text):
        ident = match.group(1)
        tail = ident.split(".")[-1]
        if ident in known_symbol_names or tail in known_symbol_names:
            val = ident if ident in known_symbol_names else tail
            if val not in seen:
                seen.add(val)
                found.append(val)
    return found[:30]


def _split_markdown_sections(lines: list[str], default_title: str) -> list[tuple[str, int, int, str]]:
    sections: list[tuple[str, int, int, str]] = []
    cur_heading = default_title
    cur_start = 1
    buf: list[str] = []

    for idx, line in enumerate(lines, start=1):
        m = _MD_HEADING_RE.match(line)
        if m:
            if buf and "\n".join(buf).strip():
                sections.append((cur_heading, cur_start, idx - 1, "\n".join(buf).strip()))
            cur_heading = m.group(2).strip()
            cur_start = idx
            buf = [line]
        else:
            buf.append(line)

    if buf and "\n".join(buf).strip():
        sections.append((cur_heading, cur_start, len(lines), "\n".join(buf).strip()))
    return sections


def _split_rst_sections(lines: list[str], default_title: str) -> list[tuple[str, int, int, str]]:
    sections: list[tuple[str, int, int, str]] = []
    cur_heading = default_title
    cur_start = 1
    buf: list[str] = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        next_line = lines[i + 1] if i + 1 < n else ""
        stripped = line.strip()
        next_stripped = next_line.strip()
        is_rst_heading = (
            bool(stripped)
            and len(next_stripped) >= len(stripped)
            and len(next_stripped) >= 3
            and set(next_stripped).issubset(_RST_UNDERLINE_CHARS)
            and len(set(next_stripped)) == 1
        )
        if is_rst_heading:
            if buf and "\n".join(buf).strip():
                sections.append((cur_heading, cur_start, i, "\n".join(buf).strip()))
            cur_heading = stripped
            cur_start = i + 1
            buf = [line, next_line]
            i += 2
            continue
        buf.append(line)
        i += 1

    if buf and "\n".join(buf).strip():
        sections.append((cur_heading, cur_start, n, "\n".join(buf).strip()))
    return sections


def index_documentation_files(
    doc_files: dict[str, str],
    symbols: Iterable[SymbolNode],
) -> list[DocEntry]:
    """Index README, changelog, Markdown/RST docs, metadata files, and Python docstrings."""
    sym_list = list(symbols)
    known_names = {s.name for s in sym_list if s.kind != "module"} | {s.qualname for s in sym_list}
    entries: list[DocEntry] = []

    for rel_path in sorted(doc_files.keys()):
        raw = doc_files[rel_path]
        if not raw.strip():
            continue
        posix = rel_path.replace("\\", "/")
        source_type = _classify_doc_source_type(posix)
        lines = raw.splitlines()
        default_title = PurePosixPath(posix).name

        if posix.lower().endswith(".rst"):
            sections = _split_rst_sections(lines, default_title)
        elif posix.lower().endswith(".md"):
            sections = _split_markdown_sections(lines, default_title)
        else:
            sections = [(default_title, 1, len(lines), raw.strip())]

        for heading, start_line, end_line, content in sections:
            entries.append(
                DocEntry(
                    doc_id=_doc_id(posix, heading, start_line),
                    source_type=source_type,  # type: ignore[arg-type]
                    file_path=posix,
                    title=default_title,
                    section_heading=heading,
                    start_line=start_line,
                    end_line=max(start_line, end_line),
                    content=content,
                    related_symbols=_find_related_symbols(content, known_names),
                )
            )

    # Index module and public symbol docstrings for API documentation coverage
    for sym in sym_list:
        if sym.is_test or not sym.docstring.strip():
            continue
        source_type = "module_docstring" if sym.kind == "module" else "symbol_docstring"
        entries.append(
            DocEntry(
                doc_id=_doc_id(sym.file_path, sym.qualname, sym.start_line),
                source_type=source_type,  # type: ignore[arg-type]
                file_path=sym.file_path,
                title=sym.qualname,
                section_heading=sym.qualname,
                start_line=sym.start_line,
                end_line=sym.end_line,
                content=f"{sym.signature or sym.qualname}\n{sym.docstring.strip()}",
                related_symbols=[sym.qualname, sym.name],
            )
        )

    return entries

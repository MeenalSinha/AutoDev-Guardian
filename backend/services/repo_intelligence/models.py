"""Typed Pydantic schemas for static Repository Intelligence (Phase 7)."""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

SymbolKind = Literal[
    "module",
    "class",
    "function",
    "method",
    "async_function",
    "async_method",
    "property",
    "constant",
]

EdgeType = Literal[
    "imports",
    "calls",
    "inherits",
    "decorates",
    "exports",
    "modifies",
    "uses",
]

EdgeConfidence = Literal[
    "CONFIRMED_STATIC_REFERENCE",
    "POSSIBLE_REFERENCE",
    "UNRESOLVED_REFERENCE",
]

TestConfidenceTier = Literal[
    "DIRECT_IMPORT",
    "EXPLICIT_SYMBOL_REFERENCE",
    "CALL_RELATIONSHIP",
    "MODULE_CONVENTION",
    "HEURISTIC_MATCH",
]


class ParameterInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    kind: Literal["positional_only", "positional_or_keyword", "var_positional", "keyword_only", "var_keyword"] = "positional_or_keyword"
    annotation: Optional[str] = None
    default_repr: Optional[str] = None
    has_default: bool = False


class SymbolNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol_id: str
    name: str
    qualname: str
    kind: SymbolKind
    language: str = "python"
    file_path: str
    module_name: str
    subsystem: str
    start_line: int
    end_line: int
    signature: str = ""
    parameters: list[ParameterInfo] = Field(default_factory=list)
    return_annotation: Optional[str] = None
    decorators: list[str] = Field(default_factory=list)
    bases: list[str] = Field(default_factory=list)
    docstring: str = ""
    is_public: bool = True
    is_exported: bool = False
    is_test: bool = False
    parent_symbol_id: Optional[str] = None
    parse_status: Literal["ok", "partial", "error"] = "ok"
    parse_error: Optional[str] = None


class DependencyEdge(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_symbol_id: str
    target_name: str
    target_symbol_id: Optional[str] = None
    edge_type: EdgeType
    confidence: EdgeConfidence
    file_path: str
    line_number: int


class DocEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    doc_id: str
    source_type: Literal[
        "readme",
        "changelog",
        "markdown",
        "rst",
        "module_docstring",
        "symbol_docstring",
        "package_metadata",
    ]
    file_path: str
    title: str
    section_heading: str = ""
    start_line: int = 1
    end_line: int = 1
    content: str
    related_symbols: list[str] = Field(default_factory=list)


class TestSourceLink(BaseModel):
    model_config = ConfigDict(extra="forbid")

    test_file: str
    test_symbol: Optional[str] = None
    test_line: int = 1
    source_file: str
    target_symbol: Optional[str] = None
    confidence_tier: TestConfidenceTier
    evidence: str


class RepoChunk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_id: str
    chunk_type: Literal["symbol", "doc_section", "module_header", "config", "test"]
    file_path: str
    module_name: str = ""
    subsystem: str = "root"
    symbol_name: Optional[str] = None
    symbol_id: Optional[str] = None
    start_line: int = 1
    end_line: int = 1
    language: str = "text"
    content: str
    checksum_sha256: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class RetrievalResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_id: str
    score: float
    lexical_score: float = 0.0
    semantic_score: Optional[float] = None
    rrf_score: float = 0.0
    file_path: str
    start_line: int
    end_line: int
    symbol_name: Optional[str] = None
    subsystem: str
    chunk_type: str
    content: str
    mode: Literal["hybrid", "bm25_lexical", "semantic"]


class SubsystemProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    module_paths: list[str] = Field(default_factory=list)
    file_count: int = 0
    symbol_count: int = 0
    public_api_count: int = 0
    test_file_count: int = 0
    test_mapping_count: int = 0
    doc_count: int = 0
    extension_points: list[str] = Field(default_factory=list)
    summary: str = ""


class UnsupportedFileRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_path: str
    extension: str
    reason: str


class ParseDiagnostic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_path: str
    language: str
    line_number: int = 1
    error: str


class RepositoryIntelligenceSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    index_id: Optional[str] = None
    snapshot_id: Optional[str] = None
    repo_slug: str
    commit_sha: str
    parser_version: str
    chunking_version: str
    embedding_provider: str = "none"
    embedding_model: str = ""
    embedding_dimensions: Optional[int] = None
    embedding_complete: bool = False
    status: Literal["ready", "incomplete", "failed"] = "incomplete"
    file_count: int = 0
    indexed_files: list[str] = Field(default_factory=list)
    supported_languages: list[str] = Field(default_factory=list)
    unsupported_files: list[UnsupportedFileRecord] = Field(default_factory=list)
    diagnostics: list[ParseDiagnostic] = Field(default_factory=list)
    subsystems: list[SubsystemProfile] = Field(default_factory=list)
    symbols: list[SymbolNode] = Field(default_factory=list)
    edges: list[DependencyEdge] = Field(default_factory=list)
    docs: list[DocEntry] = Field(default_factory=list)
    test_mappings: list[TestSourceLink] = Field(default_factory=list)
    chunks: list[RepoChunk] = Field(default_factory=list)
    exports_by_module: dict[str, list[str]] = Field(default_factory=dict)
    embedding_vectors: dict[str, list[float]] = Field(default_factory=dict)
    checksum_sha256: Optional[str] = None

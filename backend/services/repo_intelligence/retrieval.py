"""Deterministic chunking, BM25 lexical search, embedding interface, and hybrid RRF retrieval."""
from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Callable, Optional, Sequence

from core.config import Settings
from services.repo_intelligence.models import DocEntry, RepoChunk, RetrievalResult, SymbolNode

_IDENT_SPLIT_RE = re.compile(r"[A-Za-z][a-z]+|[A-Z]+(?=[A-Z][a-z]|\b)|[A-Za-z0-9]+")


def tokenize_code_and_text(text: str) -> list[str]:
    """Code-aware identifier tokenizer preserving full identifiers and camelCase/snake_case parts."""
    tokens: list[str] = []
    for raw in re.findall(r"[A-Za-z_][A-Za-z0-9_]*|[0-9]+", text):
        low = raw.lower()
        tokens.append(low)
        for seg in raw.split("_"):
            if not seg:
                continue
            seg_low = seg.lower()
            if seg_low != low:
                tokens.append(seg_low)
            for camel in _IDENT_SPLIT_RE.findall(seg):
                c_low = camel.lower()
                if c_low not in (low, seg_low):
                    tokens.append(c_low)
    return tokens


def _chunk_id(file_path: str, kind: str, start_line: int, idx: int) -> str:
    digest = hashlib.sha256(f"{file_path}:{kind}:{start_line}:{idx}".encode("utf-8")).hexdigest()[:12]
    return f"chk_{digest}"


def _checksum(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _split_text_bounded(
    text: str,
    *,
    start_line: int,
    max_chars: int,
    overlap_chars: int,
) -> list[tuple[int, int, str]]:
    lines = text.splitlines()
    if len(text) <= max_chars or len(lines) <= 1:
        return [(start_line, start_line + max(0, len(lines) - 1), text)]

    spans: list[tuple[int, int, str]] = []
    i = 0
    n = len(lines)
    while i < n:
        cur_chars = 0
        j = i
        while j < n:
            add = len(lines[j]) + 1
            if j > i and cur_chars + add > max_chars:
                break
            cur_chars += add
            j += 1
        chunk_text = "\n".join(lines[i:j])
        spans.append((start_line + i, start_line + j - 1, chunk_text))
        if j >= n:
            break
        # Step backward for bounded overlap while ensuring forward progress
        back_chars = 0
        next_i = j
        while next_i > i + 1 and back_chars < overlap_chars:
            next_i -= 1
            back_chars += len(lines[next_i]) + 1
        i = next_i if next_i > i else j
    return spans


def build_deterministic_chunks(
    *,
    file_contents: dict[str, str],
    symbols: Sequence[SymbolNode],
    docs: Sequence[DocEntry],
    settings: Settings,
) -> list[RepoChunk]:
    """Create symbol-aware and section-aware chunks bounded by centralized Settings."""
    max_chars = int(settings.repo_intel_chunk_max_chars)
    overlap_chars = int(settings.repo_intel_chunk_overlap_chars)
    max_chunks = int(settings.repo_intel_max_chunks)

    chunks: list[RepoChunk] = []
    symbols_by_file: dict[str, list[SymbolNode]] = {}
    for sym in symbols:
        if sym.kind in ("module", "method", "async_method", "property"):
            continue
        symbols_by_file.setdefault(sym.file_path, []).append(sym)

    for file_path in sorted(symbols_by_file.keys()):
        raw = file_contents.get(file_path, "")
        if not raw:
            continue
        lines = raw.splitlines()
        for sym in sorted(symbols_by_file[file_path], key=lambda s: (s.start_line, s.qualname)):
            if len(chunks) >= max_chunks:
                break
            snippet = "\n".join(lines[sym.start_line - 1 : sym.end_line])
            header = f"# {sym.file_path}:{sym.start_line}-{sym.end_line} | {sym.qualname}\n"
            if sym.docstring:
                body = f"{header}{snippet}"
            else:
                body = f"{header}{snippet}"
            for idx, (sl, el, part) in enumerate(
                _split_text_bounded(body, start_line=sym.start_line, max_chars=max_chars, overlap_chars=overlap_chars)
            ):
                if len(chunks) >= max_chunks:
                    break
                ctype = "test" if sym.is_test else "symbol"
                chunks.append(
                    RepoChunk(
                        chunk_id=_chunk_id(file_path, ctype, sl, idx),
                        chunk_type=ctype,  # type: ignore[arg-type]
                        file_path=file_path,
                        module_name=sym.module_name,
                        subsystem=sym.subsystem,
                        symbol_name=sym.qualname,
                        symbol_id=sym.symbol_id,
                        start_line=sl,
                        end_line=el,
                        language=sym.language,
                        content=part,
                        checksum_sha256=_checksum(part),
                        metadata={"kind": sym.kind, "is_public": sym.is_public},
                    )
                )

    for doc in docs:
        if doc.source_type in ("symbol_docstring",):
            continue
        if len(chunks) >= max_chunks:
            break
        ctype = "config" if doc.source_type == "package_metadata" else "doc_section"
        for idx, (sl, el, part) in enumerate(
            _split_text_bounded(doc.content, start_line=doc.start_line, max_chars=max_chars, overlap_chars=overlap_chars)
        ):
            if len(chunks) >= max_chunks:
                break
            chunks.append(
                RepoChunk(
                    chunk_id=_chunk_id(doc.file_path, ctype, sl, idx),
                    chunk_type=ctype,  # type: ignore[arg-type]
                    file_path=doc.file_path,
                    module_name="",
                    subsystem="docs",
                    symbol_name=doc.section_heading or doc.title,
                    start_line=sl,
                    end_line=el,
                    language="markdown" if doc.source_type in ("readme", "markdown", "changelog") else "text",
                    content=part,
                    checksum_sha256=_checksum(part),
                    metadata={"source_type": doc.source_type, "related_symbols": doc.related_symbols},
                )
            )

    return chunks[:max_chunks]


class BM25Index:
    """Genuine Okapi BM25 lexical retriever with configurable k1 and b."""

    def __init__(self, chunks: Sequence[RepoChunk], *, k1: float = 1.5, b: float = 0.75) -> None:
        self.chunks = list(chunks)
        self.k1 = float(k1)
        self.b = float(b)
        self.doc_freqs: Counter[str] = Counter()
        self.term_freqs: list[Counter[str]] = []
        self.doc_lens: list[int] = []

        for ch in self.chunks:
            toks = tokenize_code_and_text(
                f"{ch.file_path} {ch.symbol_name or ''} {ch.subsystem} {ch.content}"
            )
            tf = Counter(toks)
            self.term_freqs.append(tf)
            self.doc_lens.append(len(toks))
            for term in tf.keys():
                self.doc_freqs[term] += 1

        self.num_docs = len(self.chunks)
        self.avg_dl = (sum(self.doc_lens) / self.num_docs) if self.num_docs > 0 else 1.0

    def search(self, query: str, *, top_k: int = 10, subsystem: Optional[str] = None) -> list[tuple[int, float]]:
        q_tokens = tokenize_code_and_text(query)
        if not q_tokens or self.num_docs == 0:
            return []

        scores: list[tuple[int, float]] = []
        for idx, ch in enumerate(self.chunks):
            if subsystem and ch.subsystem != subsystem:
                continue
            tf_map = self.term_freqs[idx]
            dl = self.doc_lens[idx] or 1
            norm = 1.0 - self.b + self.b * (dl / self.avg_dl)
            score = 0.0
            for term in q_tokens:
                df = self.doc_freqs.get(term, 0)
                if df == 0:
                    continue
                tf = tf_map.get(term, 0)
                if tf == 0:
                    continue
                idf = math.log(1.0 + (self.num_docs - df + 0.5) / (df + 0.5))
                denom = tf + self.k1 * norm
                score += idf * ((tf * (self.k1 + 1.0)) / denom)
            if score > 0.0:
                scores.append((idx, score))

        scores.sort(key=lambda item: item[1], reverse=True)
        return scores[:top_k]


@dataclass
class EmbeddingBatchResponse:
    provider: str
    model: str
    vectors: list[list[float]]
    dimensions: int


class EmbeddingClient:
    """
    Interface for genuine semantic embeddings.

    Strictly forbids hash-based or random pseudo-vectors: if no embedding backend
    is configured or available, returns `(vectors={}, complete=False)` cleanly.
    """

    def __init__(
        self,
        *,
        provider: str,
        model: str,
        batch_size: int = 32,
        embed_fn: Optional[Callable[[list[str]], list[list[float]]]] = None,
    ) -> None:
        self.provider = provider
        self.model = model
        self.batch_size = max(1, int(batch_size))
        self._embed_fn = embed_fn

    def is_available(self) -> bool:
        return self.provider != "none" and self._embed_fn is not None

    def embed_texts(self, texts: list[str]) -> tuple[list[list[float]], bool]:
        if not texts:
            return [], self.is_available()
        if not self.is_available() or self._embed_fn is None:
            return [], False
        all_vecs: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = texts[start : start + self.batch_size]
            vecs = self._embed_fn(batch)
            if len(vecs) != len(batch):
                return [], False
            all_vecs.extend(vecs)
        return all_vecs, True


def _cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


class HybridRetriever:
    """Combines BM25 lexical ranking with genuine dense semantic similarity via RRF."""

    def __init__(
        self,
        chunks: Sequence[RepoChunk],
        *,
        settings: Settings,
        embedding_vectors: Optional[dict[str, list[float]]] = None,
        embedding_client: Optional[EmbeddingClient] = None,
    ) -> None:
        self.chunks = list(chunks)
        self.settings = settings
        self.bm25 = BM25Index(
            self.chunks,
            k1=settings.repo_intel_bm25_k1,
            b=settings.repo_intel_bm25_b,
        )
        self.embedding_vectors = embedding_vectors or {}
        self.embedding_client = embedding_client

    def search(
        self,
        query: str,
        *,
        top_k: int = 10,
        subsystem: Optional[str] = None,
    ) -> list[RetrievalResult]:
        lex_hits = self.bm25.search(query, top_k=max(top_k * 3, 20), subsystem=subsystem)
        lex_rank: dict[int, int] = {idx: rank for rank, (idx, _) in enumerate(lex_hits, start=1)}
        lex_score: dict[int, float] = {idx: sc for idx, sc in lex_hits}
        max_lex = max(lex_score.values(), default=1.0) or 1.0

        sem_score: dict[int, float] = {}
        sem_rank: dict[int, int] = {}
        used_semantic = False

        if (
            self.embedding_vectors
            and self.embedding_client is not None
            and self.embedding_client.is_available()
        ):
            q_vecs, ok = self.embedding_client.embed_texts([query])
            if ok and q_vecs:
                q_vec = q_vecs[0]
                scored_sem: list[tuple[int, float]] = []
                for idx, ch in enumerate(self.chunks):
                    if subsystem and ch.subsystem != subsystem:
                        continue
                    vec = self.embedding_vectors.get(ch.chunk_id)
                    if vec:
                        scored_sem.append((idx, _cosine_similarity(q_vec, vec)))
                if scored_sem:
                    used_semantic = True
                    scored_sem.sort(key=lambda item: item[1], reverse=True)
                    for rank, (idx, sc) in enumerate(scored_sem[: max(top_k * 3, 20)], start=1):
                        sem_rank[idx] = rank
                        sem_score[idx] = max(0.0, sc)

        candidate_indices = set(lex_rank.keys()) | set(sem_rank.keys())
        rrf_k = int(self.settings.repo_intel_rrf_k)
        w_lex = float(self.settings.repo_intel_hybrid_lexical_weight)
        w_sem = float(self.settings.repo_intel_hybrid_semantic_weight)

        results: list[RetrievalResult] = []
        mode = "hybrid" if used_semantic else "bm25_lexical"
        for idx in candidate_indices:
            ch = self.chunks[idx]
            rrf = 0.0
            if idx in lex_rank:
                rrf += w_lex / (rrf_k + lex_rank[idx])
            if idx in sem_rank:
                rrf += w_sem / (rrf_k + sem_rank[idx])

            norm_lex = (lex_score.get(idx, 0.0) / max_lex) if idx in lex_score else 0.0
            s_val = sem_score.get(idx)
            weighted = (w_lex * norm_lex) + (w_sem * (s_val or 0.0) if used_semantic else 0.0)
            combined = round((rrf * 10.0) + weighted, 6)

            results.append(
                RetrievalResult(
                    chunk_id=ch.chunk_id,
                    score=combined,
                    lexical_score=round(lex_score.get(idx, 0.0), 4),
                    semantic_score=round(s_val, 4) if s_val is not None else None,
                    rrf_score=round(rrf, 6),
                    file_path=ch.file_path,
                    start_line=ch.start_line,
                    end_line=ch.end_line,
                    symbol_name=ch.symbol_name,
                    subsystem=ch.subsystem,
                    chunk_type=ch.chunk_type,
                    content=ch.content,
                    mode=mode,  # type: ignore[arg-type]
                )
            )

        results.sort(key=lambda r: r.score, reverse=True)
        return results[:top_k]

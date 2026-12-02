"""Multi-modal feature extraction & pairwise similarity for Phase 15 Diversity Verification."""
from __future__ import annotations

import ast
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Optional

from services.llm import LLMGateway

_IDENT_SPLIT_RE = re.compile(r"[a-zA-Z0-9]+")


def _extract_added_code(diff_text: str) -> str:
    added: list[str] = []
    for line in (diff_text or "").splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            added.append(line[1:])
    return "\n".join(added)


def _ast_profile_from_code(code: str) -> tuple[set[str], Counter[str]]:
    symbols: set[str] = set()
    hist: Counter[str] = Counter()
    cleaned = code.strip()
    if not cleaned:
        return symbols, hist
    # Try parsing as complete module or indented function body
    tree: Optional[ast.AST] = None
    for candidate in (cleaned, "def _wrap():\n" + "\n".join("    " + l for l in cleaned.splitlines())):
        try:
            tree = ast.parse(candidate)
            break
        except SyntaxError:
            continue
    if tree is None:
        return symbols, hist

    for node in ast.walk(tree):
        tname = type(node).__name__
        if tname not in ("Module", "Load", "Store", "Del"):
            hist[tname] += 1
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name != "_wrap":
                symbols.add(node.name)
    return symbols, hist


def _extract_test_intent_tokens(test_files: dict[str, str]) -> set[str]:
    tokens: set[str] = set()
    for _fname, code in test_files.items():
        try:
            tree = ast.parse(code)
        except SyntaxError:
            tokens.update(t.lower() for t in _IDENT_SPLIT_RE.findall(code))
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                parts = [p for p in node.name.lower().split("_") if p not in ("test", "")]
                tokens.update(parts)
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Attribute):
                    tokens.add(f"call:{node.func.attr.lower()}")
                elif isinstance(node.func, ast.Name):
                    tokens.add(f"call:{node.func.id.lower()}")
            elif isinstance(node, ast.Assert):
                tokens.add("op:assert")
            elif isinstance(node, ast.With):
                tokens.add("op:with")
    return tokens


def _tokenize_semantic(text: str) -> Counter[str]:
    words = [w.lower() for w in _IDENT_SPLIT_RE.findall(text or "") if len(w) > 1]
    counts: Counter[str] = Counter(words)
    for a, b in zip(words, words[1:]):
        counts[f"{a}_{b}"] += 1
    return counts


def _cosine_counter(a: Counter[str] | Counter[str], b: Counter[str]) -> float:
    if not a or not b:
        return 0.0
    common = set(a) & set(b)
    if not common:
        return 0.0
    dot = sum(a[k] * b[k] for k in common)
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (na * nb)))


def _cosine_vectors(va: list[float], vb: list[float]) -> float:
    if not va or not vb or len(va) != len(vb):
        return 0.0
    dot = sum(x * y for x, y in zip(va, vb))
    na = math.sqrt(sum(x * x for x in va))
    nb = math.sqrt(sum(y * y for y in vb))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return max(0.0, min(1.0, (dot / (na * nb) + 1.0) / 2.0 if dot < 0 else dot / (na * nb)))


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 0.0
    union = a | b
    if not union:
        return 0.0
    return len(a & b) / len(union)


@dataclass
class TaskDiversityProfile:
    harbor_task_id: str
    task_slug: str
    candidate_id: str
    subsystem: str
    quality_score: float
    mutation_kill_rate: float
    changed_files: set[str]
    symbols: set[str]
    ast_histogram: Counter[str]
    test_intent_tokens: set[str]
    semantic_tokens: Counter[str]
    semantic_text: str
    embedding_vector: Optional[list[float]] = None


def build_task_diversity_profile(
    *,
    harbor_task_id: str,
    task_slug: str,
    candidate_id: str,
    title: str,
    proposal_summary: str,
    subsystem: str,
    spec_markdown: str,
    diff_text: str,
    files_changed: list[str],
    test_files: dict[str, str],
    quality_score: float,
    mutation_kill_rate: float,
    graph_symbols: Optional[set[str]] = None,
) -> TaskDiversityProfile:
    added_code = _extract_added_code(diff_text)
    ast_syms, ast_hist = _ast_profile_from_code(added_code)
    combined_syms = ast_syms | set(graph_symbols or set())
    norm_files = {f.replace("\\", "/").lstrip("/") for f in files_changed if f}
    test_tokens = _extract_test_intent_tokens(test_files)
    sem_text = f"{title}\n{proposal_summary}\n{spec_markdown[:2500]}"
    return TaskDiversityProfile(
        harbor_task_id=harbor_task_id,
        task_slug=task_slug,
        candidate_id=candidate_id,
        subsystem=(subsystem or "core").strip().lower(),
        quality_score=float(quality_score),
        mutation_kill_rate=float(mutation_kill_rate),
        changed_files=norm_files,
        symbols=combined_syms,
        ast_histogram=ast_hist,
        test_intent_tokens=test_tokens,
        semantic_tokens=_tokenize_semantic(sem_text),
        semantic_text=sem_text,
    )


def attach_optional_embeddings(
    profiles: list[TaskDiversityProfile],
    *,
    gateway: Optional[LLMGateway] = None,
) -> str:
    """Populate real provider embeddings if configured; otherwise return deterministic lexical mode."""
    if gateway is None or not getattr(gateway.settings, "ai_embedding_model", None):
        return "deterministic_lexical_cosine"
    try:
        resp = gateway.embed(texts=[p.semantic_text for p in profiles], stage_name="diversity_verification")
        if resp and getattr(resp, "embeddings", None) and len(resp.embeddings) == len(profiles):
            for prof, vec in zip(profiles, resp.embeddings):
                prof.embedding_vector = list(vec)
            return "provider_embedding"
    except Exception:
        pass
    return "deterministic_lexical_cosine"


def compute_pair_metrics(
    a: TaskDiversityProfile,
    b: TaskDiversityProfile,
    *,
    behavioral_overlap_max: float,
    semantic_method: str,
) -> dict[str, Any]:
    shared_files = sorted(a.changed_files & b.changed_files)
    shared_symbols = sorted(a.symbols & b.symbols)
    file_overlap = _jaccard(a.changed_files, b.changed_files)
    symbol_overlap = _jaccard(a.symbols, b.symbols)
    structural_sim = _cosine_counter(a.ast_histogram, b.ast_histogram)
    if a.embedding_vector is not None and b.embedding_vector is not None:
        semantic_sim = _cosine_vectors(a.embedding_vector, b.embedding_vector)
        used_sem_method = semantic_method
    else:
        semantic_sim = _cosine_counter(a.semantic_tokens, b.semantic_tokens)
        used_sem_method = "deterministic_lexical_cosine"
    test_intent_sim = _jaccard(a.test_intent_tokens, b.test_intent_tokens)
    subsystem_overlap = 1.0 if a.subsystem == b.subsystem else 0.0

    # Behavioral overlap detects same visible behavior across renamed APIs / wordings
    behavioral_overlap = round(
        0.45 * semantic_sim + 0.35 * test_intent_sim + 0.20 * structural_sim,
        4,
    )
    combined_similarity = round(
        0.20 * file_overlap
        + 0.15 * symbol_overlap
        + 0.20 * structural_sim
        + 0.25 * semantic_sim
        + 0.10 * test_intent_sim
        + 0.10 * subsystem_overlap,
        4,
    )
    is_dup = behavioral_overlap >= behavioral_overlap_max or (
        file_overlap >= 0.8 and semantic_sim >= 0.6
    )
    return {
        "shared_files": shared_files,
        "shared_symbols": shared_symbols,
        "file_overlap": file_overlap,
        "symbol_overlap": symbol_overlap,
        "structural_similarity": structural_sim,
        "semantic_similarity": semantic_sim,
        "semantic_method": used_sem_method,
        "test_intent_similarity": test_intent_sim,
        "subsystem_overlap": subsystem_overlap,
        "behavioral_overlap": behavioral_overlap,
        "combined_similarity": combined_similarity,
        "diversity_score": round(max(0.0, 1.0 - combined_similarity), 4),
        "is_behavioral_duplicate": is_dup,
    }

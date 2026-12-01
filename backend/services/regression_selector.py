"""Baseline Regression Test Selector (Phase 12 / DAG Stage 11)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Optional

from sqlalchemy.orm import Session

from core.artifacts import ArtifactStore
from core.config import Settings, get_settings
from core.models import FeatureCandidate, ReferencePatch, TestSuite
from core.repositories import BaselineRepository
from services.repo_intelligence import RepoIntelligenceQuery


_CONFIDENCE_WEIGHTS: dict[str, float] = {
    "DIRECT_IMPORT": 1.0,
    "EXPLICIT_SYMBOL_REFERENCE": 0.9,
    "CALL_RELATIONSHIP": 0.8,
    "MODULE_CONVENTION": 0.6,
    "HEURISTIC_MATCH": 0.4,
}


class RegressionSelectionError(RuntimeError):
    """Raised when regression selection cannot select verified baseline nodeids."""


@dataclass
class RegressionSelectionResult:
    selected_nodeids: list[str]
    matched_files: list[str]
    impacted_symbols: list[str]
    total_baseline_nodeids: int
    rationale: dict[str, Any]


class RegressionSelector:
    """Selects real, impact-relevant existing baseline pytest nodeids from verified BaselineVerification."""

    def __init__(self, *, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()

    def load_verified_baseline_nodeids(
        self,
        *,
        db: Session,
        snapshot_id: str,
        owner_id: str,
    ) -> list[str]:
        verifications = BaselineRepository.list_for_snapshot(db, snapshot_id)
        passed = next((v for v in verifications if v.status == "passed"), None)
        if passed is None:
            raise RegressionSelectionError(
                f"No passed BaselineVerification found for snapshot '{snapshot_id}'."
            )
        if not passed.nodeids_artifact_id:
            raise RegressionSelectionError(
                f"BaselineVerification '{passed.id}' has no collected nodeids artifact."
            )
        store = ArtifactStore.from_settings(self.settings)
        _, raw = store.retrieve_bytes(
            db,
            str(passed.nodeids_artifact_id),
            actor_user_id=owner_id,
            is_admin=True,
        )
        text = raw.decode("utf-8", errors="replace").strip()
        if not text:
            return []
        if text.startswith(("[", "{")):
            try:
                data = json.loads(text)
                if isinstance(data, list):
                    nodeids = [str(x).strip() for x in data if str(x).strip()]
                elif isinstance(data, dict):
                    nodeids = [str(x).strip() for x in (data.get("nodeids") or []) if str(x).strip()]
                else:
                    nodeids = []
                return list(dict.fromkeys(nodeids))
            except ValueError:
                pass
        nodeids = [line.strip() for line in text.splitlines() if "::" in line and line.strip()]
        return list(dict.fromkeys(nodeids))

    def select_for_patch(
        self,
        *,
        db: Session,
        patch: ReferencePatch,
        candidate: FeatureCandidate,
        repo_query: RepoIntelligenceQuery,
        snapshot_id: str,
        owner_id: str,
    ) -> RegressionSelectionResult:
        all_nodeids = self.load_verified_baseline_nodeids(
            db=db,
            snapshot_id=snapshot_id,
            owner_id=owner_id,
        )
        if not all_nodeids:
            raise RegressionSelectionError(
                f"Baseline nodeids inventory is empty for snapshot '{snapshot_id}'."
            )

        changed_files = [
            f.replace("\\", "/").lstrip("/")
            for f in (patch.files_changed_json or candidate.target_files_json or [])
        ]
        prioritized_test_files: list[tuple[float, str, str]] = []
        impacted_symbols: set[str] = set()

        for rel_src in changed_files:
            for lnk in repo_query.get_tests_for_file(rel_src):
                weight = _CONFIDENCE_WEIGHTS.get(str(lnk.confidence_tier), 0.5)
                prioritized_test_files.append(
                    (weight, lnk.test_file.replace("\\", "/").lstrip("/"), "direct_file_map")
                )
            for sym in repo_query.public_symbols(candidate.target_subsystem):
                if sym.file_path.replace("\\", "/").lstrip("/") == rel_src:
                    impact = repo_query.impact_radius(sym.qualname)
                    for nb in list(impact.get("impacted_symbols") or []):
                        impacted_symbols.add(str(nb))
                        for lnk in repo_query.get_tests_for_symbol(str(nb)):
                            weight = _CONFIDENCE_WEIGHTS.get(str(lnk.confidence_tier), 0.5) * 0.9
                            prioritized_test_files.append(
                                (
                                    weight,
                                    lnk.test_file.replace("\\", "/").lstrip("/"),
                                    f"impact_radius:{nb}",
                                )
                            )
                    for imp_file in list(impact.get("impacted_files") or []):
                        for lnk in repo_query.get_tests_for_file(str(imp_file)):
                            weight = _CONFIDENCE_WEIGHTS.get(str(lnk.confidence_tier), 0.5) * 0.85
                            prioritized_test_files.append(
                                (
                                    weight,
                                    lnk.test_file.replace("\\", "/").lstrip("/"),
                                    f"impact_file:{imp_file}",
                                )
                            )

        # Rank unique test files by highest score
        best_file_scores: dict[str, tuple[float, str]] = {}
        for score, tf, reason in prioritized_test_files:
            prev = best_file_scores.get(tf)
            if prev is None or score > prev[0]:
                best_file_scores[tf] = (score, reason)
        ranked_test_files = [
            tf
            for tf, _ in sorted(best_file_scores.items(), key=lambda kv: (-kv[1][0], kv[0]))
        ]

        max_tests = max(1, int(self.settings.regression_max_tests))
        min_tests = min(len(all_nodeids), max(1, int(self.settings.regression_min_tests)))

        selected: list[str] = []
        selected_set: set[str] = set()
        reason_map: dict[str, str] = {}

        # Priority 1: Pick balanced representative tests across highest-scoring mapped test files
        for tf in ranked_test_files:
            matching_nodes = [
                n for n in all_nodeids if n.split("::", 1)[0].replace("\\", "/") == tf
            ]
            for node in matching_nodes[:5]:
                if node not in selected_set:
                    selected.append(node)
                    selected_set.add(node)
                    reason_map[node] = best_file_scores[tf][1]
                if len(selected) >= max_tests:
                    break
            if len(selected) >= max_tests:
                break

        # Priority 2: Fill from remaining mapped files before general deterministic stride
        for tf in ranked_test_files:
            if len(selected) >= max_tests:
                break
            matching_nodes = [
                n for n in all_nodeids if n.split("::", 1)[0].replace("\\", "/") == tf
            ]
            for node in matching_nodes[5:]:
                if node not in selected_set:
                    selected.append(node)
                    selected_set.add(node)
                    reason_map[node] = best_file_scores[tf][1]
                if len(selected) >= max_tests:
                    break

        # Priority 3: Deterministic coverage stride across baseline nodeids until min_tests satisfied
        if len(selected) < min_tests:
            step = max(1, len(all_nodeids) // max(min_tests, 1))
            for idx in range(0, len(all_nodeids), step):
                node = all_nodeids[idx]
                if node not in selected_set:
                    selected.append(node)
                    selected_set.add(node)
                    reason_map[node] = "baseline_deterministic_coverage"
                if len(selected) >= min_tests:
                    break
        if len(selected) < min_tests:
            for node in all_nodeids:
                if node not in selected_set:
                    selected.append(node)
                    selected_set.add(node)
                    reason_map[node] = "baseline_fallback_coverage"
                if len(selected) >= min_tests:
                    break

        return RegressionSelectionResult(
            selected_nodeids=selected,
            matched_files=ranked_test_files,
            impacted_symbols=sorted(impacted_symbols),
            total_baseline_nodeids=len(all_nodeids),
            rationale={
                "changed_files": changed_files,
                "matched_test_files": {k: {"score": v[0], "reason": v[1]} for k, v in best_file_scores.items()},
                "selected_reasons": reason_map,
                "total_baseline_nodeids": len(all_nodeids),
                "selected_count": len(selected),
            },
        )

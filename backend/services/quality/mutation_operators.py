"""Deterministic Python AST mutation operators scoped strictly to reference patch changes."""
from __future__ import annotations

import ast
import copy
import hashlib
import random
import re
from pathlib import Path
from typing import Optional

from services.quality.schemas import MutantSpec

_HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")

_CMP_INVERSIONS: dict[type[ast.cmpop], type[ast.cmpop]] = {
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.Lt: ast.GtE,
    ast.GtE: ast.Lt,
    ast.Gt: ast.LtE,
    ast.LtE: ast.Gt,
    ast.Is: ast.IsNot,
    ast.IsNot: ast.Is,
    ast.In: ast.NotIn,
    ast.NotIn: ast.In,
}


def parse_diff_added_lines(diff_text: str) -> dict[str, set[int]]:
    """Extract post-patch added/modified line numbers per normalized repository-relative file path."""
    changed: dict[str, set[int]] = {}
    current_file: Optional[str] = None
    cur_new_line = 0

    for line in (diff_text or "").splitlines():
        if line.startswith("+++ b/"):
            current_file = line[6:].strip().replace("\\", "/")
            if current_file.endswith(".py"):
                changed.setdefault(current_file, set())
            else:
                current_file = None
            continue
        if line.startswith("+++ /dev/null"):
            current_file = None
            continue
        if current_file is None:
            continue
        hm = _HUNK_HEADER_RE.match(line)
        if hm:
            cur_new_line = int(hm.group(1))
            continue
        if line.startswith("+") and not line.startswith("+++"):
            changed[current_file].add(cur_new_line)
            cur_new_line += 1
        elif line.startswith("-") and not line.startswith("---"):
            continue
        else:
            if cur_new_line > 0:
                cur_new_line += 1
    return {k: v for k, v in changed.items() if v}


def _node_overlaps_lines(node: ast.AST, target_lines: set[int]) -> bool:
    lineno = getattr(node, "lineno", None)
    end_lineno = getattr(node, "end_lineno", lineno)
    if lineno is None or end_lineno is None:
        return False
    return any(lineno <= ln <= end_lineno for ln in target_lines)


def _enclosing_symbol(tree: ast.AST, lineno: int) -> str:
    best = "<module>"
    best_span = 10**9
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            start = getattr(node, "lineno", 0)
            end = getattr(node, "end_lineno", start)
            if start <= lineno <= end and (end - start) < best_span:
                best = node.name
                best_span = end - start
    return best


class _TargetedMutator:
    """Applies a single AST transform cleanly at a deterministic node index."""

    @staticmethod
    def _clone_and_apply(
        orig_tree: ast.Module,
        matcher,
        mutator,
    ) -> list[tuple[int, str, str, ast.Module]]:
        results: list[tuple[int, str, str, ast.Module]] = []
        # Enumerate target paths dynamically by deterministic DFS index
        candidates: list[int] = []
        for idx, node in enumerate(ast.walk(orig_tree)):
            if matcher(node):
                candidates.append(idx)

        for target_idx in candidates:
            cloned = copy.deepcopy(orig_tree)
            for idx, node in enumerate(ast.walk(cloned)):
                if idx == target_idx:
                    orig_src = ast.unparse(node)
                    lineno = int(getattr(node, "lineno", 1) or 1)
                    if mutator(node):
                        ast.fix_missing_locations(cloned)
                        mut_src = ast.unparse(node)
                        results.append((lineno, orig_src, mut_src, cloned))
                    break
        return results

    @classmethod
    def generate_candidates(
        cls,
        *,
        tree: ast.Module,
        operator_id: str,
        target_lines: set[int],
    ) -> list[tuple[int, str, str, ast.Module]]:
        def _in_scope(node: ast.AST) -> bool:
            return _node_overlaps_lines(node, target_lines)

        if operator_id == "bool_invert":
            def _match_bool(n: ast.AST) -> bool:
                return _in_scope(n) and (
                    isinstance(n, ast.If)
                    or (isinstance(n, ast.Constant) and isinstance(n.value, bool))
                )

            def _mut_bool(n: ast.AST) -> bool:
                if isinstance(n, ast.If):
                    n.test = ast.UnaryOp(op=ast.Not(), operand=copy.deepcopy(n.test))
                    return True
                if isinstance(n, ast.Constant) and isinstance(n.value, bool):
                    n.value = not n.value
                    return True
                return False

            return cls._clone_and_apply(tree, _match_bool, _mut_bool)

        if operator_id == "cmp_reverse":
            def _match_cmp(n: ast.AST) -> bool:
                return (
                    isinstance(n, ast.Compare)
                    and _in_scope(n)
                    and bool(n.ops)
                    and type(n.ops[0]) in _CMP_INVERSIONS
                )

            def _mut_cmp(n: ast.AST) -> bool:
                assert isinstance(n, ast.Compare)
                inv_cls = _CMP_INVERSIONS.get(type(n.ops[0]))
                if inv_cls is None:
                    return False
                n.ops[0] = inv_cls()
                return True

            return cls._clone_and_apply(tree, _match_cmp, _mut_cmp)

        if operator_id == "branch_swap":
            def _match_swap(n: ast.AST) -> bool:
                return isinstance(n, ast.If) and _in_scope(n) and bool(n.body) and bool(n.orelse)

            def _mut_swap(n: ast.AST) -> bool:
                assert isinstance(n, ast.If)
                n.body, n.orelse = list(n.orelse), list(n.body)
                return True

            return cls._clone_and_apply(tree, _match_swap, _mut_swap)

        if operator_id == "return_none":
            def _match_ret(n: ast.AST) -> bool:
                return (
                    isinstance(n, ast.Return)
                    and _in_scope(n)
                    and n.value is not None
                    and not (isinstance(n.value, ast.Constant) and n.value.value is None)
                )

            def _mut_ret(n: ast.AST) -> bool:
                assert isinstance(n, ast.Return)
                n.value = ast.Constant(value=None)
                return True

            return cls._clone_and_apply(tree, _match_ret, _mut_ret)

        if operator_id == "return_default":
            def _match_retd(n: ast.AST) -> bool:
                return (
                    isinstance(n, ast.Return)
                    and _in_scope(n)
                    and n.value is not None
                    and not isinstance(n.value, ast.Constant)
                )

            def _mut_retd(n: ast.AST) -> bool:
                assert isinstance(n, ast.Return)
                n.value = ast.Constant(value="")
                return True

            return cls._clone_and_apply(tree, _match_retd, _mut_retd)

        if operator_id == "const_tweak":
            def _match_const(n: ast.AST) -> bool:
                return (
                    isinstance(n, ast.Constant)
                    and _in_scope(n)
                    and not isinstance(n.value, bool)
                    and isinstance(n.value, (int, float, str))
                )

            def _mut_const(n: ast.AST) -> bool:
                assert isinstance(n, ast.Constant)
                if isinstance(n.value, int):
                    n.value = n.value + 1 if n.value != 0 else 1
                    return True
                if isinstance(n.value, float):
                    n.value = round(n.value + 1.0, 4)
                    return True
                if isinstance(n.value, str):
                    if n.value == "":
                        n.value = "__mut__"
                    elif not n.value.startswith("__rtf_mut"):
                        n.value = f"{n.value}_mut"
                    return True
                return False

            return cls._clone_and_apply(tree, _match_const, _mut_const)

        if operator_id == "guard_remove":
            def _match_guard(n: ast.AST) -> bool:
                if not (isinstance(n, ast.If) and _in_scope(n)):
                    return False
                return any(isinstance(stmt, ast.Raise) for stmt in n.body)

            def _mut_guard(n: ast.AST) -> bool:
                assert isinstance(n, ast.If)
                n.test = ast.Constant(value=False)
                return True

            return cls._clone_and_apply(tree, _match_guard, _mut_guard)

        return []


def generate_mutants_for_patched_workspace(
    *,
    patched_repo_dir: Path,
    diff_text: str,
    operators: list[str],
    max_attempts: int,
    seed: int,
) -> list[MutantSpec]:
    """Generate bounded, deterministic, unique AST mutants scoped to the reference patch."""
    changed_map = parse_diff_added_lines(diff_text)
    if not changed_map:
        return []

    raw_specs: list[MutantSpec] = []
    seen_hashes: set[str] = set()

    for rel_path in sorted(changed_map):
        abs_path = (patched_repo_dir / rel_path).resolve(strict=False)
        if not abs_path.is_file():
            continue
        source = abs_path.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        orig_dump = ast.dump(tree)
        target_lines = changed_map[rel_path]

        for op in operators:
            for lineno, orig_snip, mut_snip, mut_tree in _TargetedMutator.generate_candidates(
                tree=tree,
                operator_id=op,
                target_lines=target_lines,
            ):
                mut_source = ast.unparse(mut_tree)
                if not mut_source.endswith("\n"):
                    mut_source += "\n"
                mut_sha = hashlib.sha256(mut_source.encode("utf-8")).hexdigest()
                if mut_sha in seen_hashes:
                    continue
                seen_hashes.add(mut_sha)

                syntax_ok = True
                equiv_note: Optional[str] = None
                try:
                    parsed_mut = ast.parse(mut_source)
                    compile(parsed_mut, rel_path, "exec")
                    if ast.dump(parsed_mut) == orig_dump:
                        equiv_note = "Normalized AST identical to reference implementation."
                except SyntaxError as exc:
                    syntax_ok = False
                    equiv_note = f"SyntaxError: {exc}"

                mutant_id = f"mut_{op}_{hashlib.sha256(f'{rel_path}:{lineno}:{op}:{mut_sha}'.encode('utf-8')).hexdigest()[:12]}"
                raw_specs.append(
                    MutantSpec(
                        mutant_id=mutant_id,
                        operator_id=op,
                        file_path=rel_path,
                        symbol_name=_enclosing_symbol(tree, lineno),
                        line_number=lineno,
                        original_snippet=orig_snip[:240],
                        mutated_snippet=mut_snip[:240],
                        mutated_source=mut_source,
                        mutated_source_sha256=mut_sha,
                        syntax_valid=syntax_ok,
                        equivalent_evidence=equiv_note,
                    )
                )

    # Deterministic selection balancing operators first, then seeded tie-break
    if len(raw_specs) <= max_attempts:
        return raw_specs

    rng = random.Random(int(seed))
    by_op: dict[str, list[MutantSpec]] = {}
    for sp in raw_specs:
        by_op.setdefault(sp.operator_id, []).append(sp)
    for lst in by_op.values():
        rng.shuffle(lst)

    selected: list[MutantSpec] = []
    op_keys = [op for op in operators if op in by_op]
    while len(selected) < max_attempts and any(by_op.values()):
        for op in op_keys:
            if len(selected) >= max_attempts:
                break
            bucket = by_op.get(op)
            if bucket:
                selected.append(bucket.pop(0))
    return selected

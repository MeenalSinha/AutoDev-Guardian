"""Pluggable static language adapters for Repository Intelligence.

IMPORTANT SECURITY GUARANTEE:
All analysis is strictly static (Python stdlib `ast.parse`).
Target repository files are NEVER imported, executed, `eval()`ed, or added to `sys.path`.
"""
from __future__ import annotations

import ast
import hashlib
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Iterable, Optional

from services.repo_intelligence.models import (
    DependencyEdge,
    EdgeType,
    ParameterInfo,
    ParseDiagnostic,
    SymbolKind,
    SymbolNode,
)


@dataclass
class RawReference:
    source_symbol_id: str
    target_name: str
    edge_type: EdgeType
    file_path: str
    line_number: int
    module_hint: Optional[str] = None
    is_relative_import: bool = False
    relative_level: int = 0


@dataclass
class AdapterParseResult:
    language: str
    file_path: str
    module_name: str
    subsystem: str
    symbols: list[SymbolNode] = field(default_factory=list)
    raw_references: list[RawReference] = field(default_factory=list)
    exports: list[str] = field(default_factory=list)
    diagnostics: list[ParseDiagnostic] = field(default_factory=list)


class LanguageAdapter(ABC):
    """Abstract base class for pluggable static language adapters."""

    language: str = "unknown"
    extensions: tuple[str, ...] = ()
    is_implemented: bool = False

    @abstractmethod
    def parse_file(self, rel_path: str, content: str) -> AdapterParseResult:
        raise NotImplementedError


def _safe_unparse(node: Optional[ast.AST]) -> Optional[str]:
    if node is None:
        return None
    try:
        return ast.unparse(node)
    except Exception:
        return None


def _derive_module_and_subsystem(rel_path: str) -> tuple[str, str, bool]:
    """Derive Python dotted module path and logical subsystem purely from path structure."""
    posix = rel_path.replace("\\", "/").lstrip("/")
    p = PurePosixPath(posix)
    parts = list(p.parts)
    is_test = bool(parts and (parts[0] in ("tests", "test") or p.name.startswith("test_") or p.name.endswith("_test.py")))

    mod_parts = list(parts)
    if mod_parts and mod_parts[0] == "src":
        mod_parts = mod_parts[1:]
    if mod_parts and mod_parts[-1].endswith(".py"):
        mod_parts[-1] = mod_parts[-1][:-3]
    if mod_parts and mod_parts[-1] == "__init__":
        mod_parts = mod_parts[:-1]
    module_name = ".".join(part for part in mod_parts if part) or p.stem

    if is_test:
        subsystem = "tests"
    elif len(mod_parts) >= 2:
        subsystem = f"{mod_parts[0]}.{mod_parts[1]}"
    elif mod_parts:
        subsystem = mod_parts[0]
    else:
        subsystem = "root"
    return module_name, subsystem, is_test


def _make_symbol_id(file_path: str, qualname: str, kind: str) -> str:
    digest = hashlib.sha256(f"{file_path}:{qualname}:{kind}".encode("utf-8")).hexdigest()[:12]
    return f"{qualname}@{digest}"


def _extract_parameters(args_node: ast.arguments) -> list[ParameterInfo]:
    params: list[ParameterInfo] = []

    pos_total = list(args_node.posonlyargs) + list(args_node.args)
    defaults = [None] * (len(pos_total) - len(args_node.defaults)) + list(args_node.defaults)
    posonly_count = len(args_node.posonlyargs)

    for idx, arg in enumerate(pos_total):
        kind = "positional_only" if idx < posonly_count else "positional_or_keyword"
        default_node = defaults[idx]
        params.append(
            ParameterInfo(
                name=arg.arg,
                kind=kind,
                annotation=_safe_unparse(arg.annotation),
                default_repr=_safe_unparse(default_node),
                has_default=default_node is not None,
            )
        )

    if args_node.vararg is not None:
        params.append(
            ParameterInfo(
                name=args_node.vararg.arg,
                kind="var_positional",
                annotation=_safe_unparse(args_node.vararg.annotation),
            )
        )

    for kw_arg, kw_default in zip(args_node.kwonlyargs, args_node.kw_defaults):
        params.append(
            ParameterInfo(
                name=kw_arg.arg,
                kind="keyword_only",
                annotation=_safe_unparse(kw_arg.annotation),
                default_repr=_safe_unparse(kw_default),
                has_default=kw_default is not None,
            )
        )

    if args_node.kwarg is not None:
        params.append(
            ParameterInfo(
                name=args_node.kwarg.arg,
                kind="var_keyword",
                annotation=_safe_unparse(args_node.kwarg.annotation),
            )
        )

    return params


def _format_signature(name: str, params: list[ParameterInfo], return_ann: Optional[str]) -> str:
    rendered: list[str] = []
    seen_posonly = False
    added_slash = False
    for p in params:
        if p.kind == "positional_only":
            seen_posonly = True
        elif seen_posonly and not added_slash:
            rendered.append("/")
            added_slash = True
        prefix = "*" if p.kind == "var_positional" else "**" if p.kind == "var_keyword" else ""
        if p.kind == "keyword_only" and "*" not in rendered and not any(x.startswith("*") for x in rendered):
            rendered.append("*")
        part = f"{prefix}{p.name}"
        if p.annotation:
            part += f": {p.annotation}"
        if p.has_default and p.default_repr is not None:
            part += f" = {p.default_repr}"
        rendered.append(part)
    if seen_posonly and not added_slash:
        rendered.append("/")
    sig = f"{name}({', '.join(rendered)})"
    if return_ann:
        sig += f" -> {return_ann}"
    return sig


def _extract_dunder_all(tree: ast.Module) -> list[str]:
    exports: list[str] = []
    for node in tree.body:
        target_name: Optional[str] = None
        value: Optional[ast.AST] = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            target_name = node.targets[0].id
            value = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            target_name = node.target.id
            value = node.value
        if target_name == "__all__" and isinstance(value, (ast.List, ast.Tuple, ast.Set)):
            for elt in value.elts:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                    exports.append(elt.value)
    return exports


def _resolve_relative_module(current_module: str, rel_level: int, module_part: Optional[str], is_pkg_init: bool) -> str:
    parts = current_module.split(".") if current_module else []
    if not is_pkg_init and parts:
        parts = parts[:-1]
    if rel_level > 1:
        trim = min(rel_level - 1, len(parts))
        parts = parts[: len(parts) - trim]
    if module_part:
        parts.extend(module_part.split("."))
    return ".".join(p for p in parts if p)


class PythonASTAdapter(LanguageAdapter):
    """Pure static Python AST parser (ast.parse only, never imports target code)."""

    language = "python"
    extensions = (".py", ".pyi")
    is_implemented = True

    def parse_file(self, rel_path: str, content: str) -> AdapterParseResult:
        posix = rel_path.replace("\\", "/")
        module_name, subsystem, is_test = _derive_module_and_subsystem(posix)
        is_pkg_init = posix.endswith("/__init__.py") or posix == "__init__.py"
        result = AdapterParseResult(
            language=self.language,
            file_path=posix,
            module_name=module_name,
            subsystem=subsystem,
        )
        mod_symbol_id = _make_symbol_id(posix, module_name, "module")

        try:
            tree = ast.parse(content, filename=posix)
        except SyntaxError as exc:
            line_no = int(exc.lineno or 1)
            result.diagnostics.append(
                ParseDiagnostic(
                    file_path=posix,
                    language=self.language,
                    line_number=line_no,
                    error=f"SyntaxError: {exc.msg}",
                )
            )
            result.symbols.append(
                SymbolNode(
                    symbol_id=mod_symbol_id,
                    name=module_name.split(".")[-1],
                    qualname=module_name,
                    kind="module",
                    language=self.language,
                    file_path=posix,
                    module_name=module_name,
                    subsystem=subsystem,
                    start_line=1,
                    end_line=max(1, len(content.splitlines())),
                    is_public=not module_name.split(".")[-1].startswith("_"),
                    is_test=is_test,
                    parse_status="error",
                    parse_error=f"SyntaxError line {line_no}: {exc.msg}",
                )
            )
            return result

        exports = _extract_dunder_all(tree)
        export_set = set(exports)
        result.exports = exports

        mod_doc = ast.get_docstring(tree) or ""
        total_lines = max(1, len(content.splitlines()))
        result.symbols.append(
            SymbolNode(
                symbol_id=mod_symbol_id,
                name=module_name.split(".")[-1],
                qualname=module_name,
                kind="module",
                language=self.language,
                file_path=posix,
                module_name=module_name,
                subsystem=subsystem,
                start_line=1,
                end_line=total_lines,
                docstring=mod_doc,
                is_public=not module_name.split(".")[-1].startswith("_"),
                is_exported=bool(exports),
                is_test=is_test,
            )
        )

        # Record module exports as references
        for exp_name in exports:
            result.raw_references.append(
                RawReference(
                    source_symbol_id=mod_symbol_id,
                    target_name=f"{module_name}.{exp_name}",
                    edge_type="exports",
                    file_path=posix,
                    line_number=1,
                )
            )

        self._walk_body(
            nodes=tree.body,
            parent_qualname=module_name,
            parent_symbol_id=mod_symbol_id,
            in_class=False,
            module_name=module_name,
            subsystem=subsystem,
            file_path=posix,
            is_test=is_test,
            is_pkg_init=is_pkg_init,
            export_set=export_set,
            result=result,
        )
        return result

    def _walk_body(
        self,
        *,
        nodes: Iterable[ast.stmt],
        parent_qualname: str,
        parent_symbol_id: str,
        in_class: bool,
        module_name: str,
        subsystem: str,
        file_path: str,
        is_test: bool,
        is_pkg_init: bool,
        export_set: set[str],
        result: AdapterParseResult,
    ) -> None:
        for node in nodes:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    result.raw_references.append(
                        RawReference(
                            source_symbol_id=parent_symbol_id,
                            target_name=alias.name,
                            edge_type="imports",
                            file_path=file_path,
                            line_number=int(node.lineno),
                            module_hint=alias.name,
                        )
                    )
            elif isinstance(node, ast.ImportFrom):
                resolved_mod = _resolve_relative_module(
                    module_name,
                    int(node.level or 0),
                    node.module,
                    is_pkg_init,
                )
                for alias in node.names:
                    target = f"{resolved_mod}.{alias.name}" if resolved_mod else alias.name
                    result.raw_references.append(
                        RawReference(
                            source_symbol_id=parent_symbol_id,
                            target_name=target,
                            edge_type="imports",
                            file_path=file_path,
                            line_number=int(node.lineno),
                            module_hint=resolved_mod,
                            is_relative_import=bool(node.level),
                            relative_level=int(node.level or 0),
                        )
                    )
            elif isinstance(node, ast.ClassDef):
                qual = f"{parent_qualname}.{node.name}"
                sym_id = _make_symbol_id(file_path, qual, "class")
                decorators = [d for d in (_safe_unparse(dec) for dec in node.decorator_list) if d]
                bases = [b for b in (_safe_unparse(base) for base in node.bases) if b]
                is_pub = not node.name.startswith("_")
                is_exp = node.name in export_set if export_set else is_pub
                result.symbols.append(
                    SymbolNode(
                        symbol_id=sym_id,
                        name=node.name,
                        qualname=qual,
                        kind="class",
                        language=self.language,
                        file_path=file_path,
                        module_name=module_name,
                        subsystem=subsystem,
                        start_line=int(node.lineno),
                        end_line=int(node.end_lineno or node.lineno),
                        signature=f"class {node.name}({', '.join(bases)})" if bases else f"class {node.name}",
                        decorators=decorators,
                        bases=bases,
                        docstring=ast.get_docstring(node) or "",
                        is_public=is_pub,
                        is_exported=is_exp,
                        is_test=is_test,
                        parent_symbol_id=parent_symbol_id,
                    )
                )
                for base in bases:
                    result.raw_references.append(
                        RawReference(
                            source_symbol_id=sym_id,
                            target_name=base.split("[")[0].strip(),
                            edge_type="inherits",
                            file_path=file_path,
                            line_number=int(node.lineno),
                        )
                    )
                for dec in decorators:
                    result.raw_references.append(
                        RawReference(
                            source_symbol_id=sym_id,
                            target_name=dec.split("(")[0].strip(),
                            edge_type="decorates",
                            file_path=file_path,
                            line_number=int(node.lineno),
                        )
                    )
                self._walk_body(
                    nodes=node.body,
                    parent_qualname=qual,
                    parent_symbol_id=sym_id,
                    in_class=True,
                    module_name=module_name,
                    subsystem=subsystem,
                    file_path=file_path,
                    is_test=is_test,
                    is_pkg_init=is_pkg_init,
                    export_set=export_set,
                    result=result,
                )
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                is_async = isinstance(node, ast.AsyncFunctionDef)
                decorators = [d for d in (_safe_unparse(dec) for dec in node.decorator_list) if d]
                if in_class and any(d == "property" or d.endswith(".getter") for d in decorators):
                    kind: SymbolKind = "property"
                elif in_class:
                    kind = "async_method" if is_async else "method"
                else:
                    kind = "async_function" if is_async else "function"

                qual = f"{parent_qualname}.{node.name}"
                sym_id = _make_symbol_id(file_path, qual, kind)
                params = _extract_parameters(node.args)
                ret_ann = _safe_unparse(node.returns)
                is_pub = not node.name.startswith("_")
                if not in_class and export_set:
                    is_exp = node.name in export_set
                else:
                    is_exp = is_pub and not in_class

                result.symbols.append(
                    SymbolNode(
                        symbol_id=sym_id,
                        name=node.name,
                        qualname=qual,
                        kind=kind,
                        language=self.language,
                        file_path=file_path,
                        module_name=module_name,
                        subsystem=subsystem,
                        start_line=int(node.lineno),
                        end_line=int(node.end_lineno or node.lineno),
                        signature=_format_signature(node.name, params, ret_ann),
                        parameters=params,
                        return_annotation=ret_ann,
                        decorators=decorators,
                        docstring=ast.get_docstring(node) or "",
                        is_public=is_pub,
                        is_exported=is_exp,
                        is_test=is_test,
                        parent_symbol_id=parent_symbol_id,
                    )
                )
                for dec in decorators:
                    result.raw_references.append(
                        RawReference(
                            source_symbol_id=sym_id,
                            target_name=dec.split("(")[0].strip(),
                            edge_type="decorates",
                            file_path=file_path,
                            line_number=int(node.lineno),
                        )
                    )
                self._collect_calls(node, sym_id, file_path, result)
            elif not in_class and isinstance(node, (ast.Assign, ast.AnnAssign)):
                names: list[str] = []
                if isinstance(node, ast.Assign):
                    for t in node.targets:
                        if isinstance(t, ast.Name):
                            names.append(t.id)
                elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                    names.append(node.target.id)
                for cname in names:
                    if cname == "__all__":
                        continue
                    if cname.isupper() or cname in export_set:
                        qual = f"{parent_qualname}.{cname}"
                        sym_id = _make_symbol_id(file_path, qual, "constant")
                        result.symbols.append(
                            SymbolNode(
                                symbol_id=sym_id,
                                name=cname,
                                qualname=qual,
                                kind="constant",
                                language=self.language,
                                file_path=file_path,
                                module_name=module_name,
                                subsystem=subsystem,
                                start_line=int(node.lineno),
                                end_line=int(node.end_lineno or node.lineno),
                                signature=_safe_unparse(node) or cname,
                                is_public=not cname.startswith("_"),
                                is_exported=cname in export_set or (cname.isupper() and not cname.startswith("_")),
                                is_test=is_test,
                                parent_symbol_id=parent_symbol_id,
                            )
                        )
            elif isinstance(node, ast.If):
                for sub_nodes in (node.body, node.orelse):
                    if sub_nodes:
                        self._walk_body(
                            nodes=sub_nodes,
                            parent_qualname=parent_qualname,
                            parent_symbol_id=parent_symbol_id,
                            in_class=in_class,
                            module_name=module_name,
                            subsystem=subsystem,
                            file_path=file_path,
                            is_test=is_test,
                            is_pkg_init=is_pkg_init,
                            export_set=export_set,
                            result=result,
                        )
            elif isinstance(node, ast.Try):
                sub_groups = [node.body, node.orelse, node.finalbody] + [h.body for h in node.handlers]
                for sub_nodes in sub_groups:
                    if sub_nodes:
                        self._walk_body(
                            nodes=sub_nodes,
                            parent_qualname=parent_qualname,
                            parent_symbol_id=parent_symbol_id,
                            in_class=in_class,
                            module_name=module_name,
                            subsystem=subsystem,
                            file_path=file_path,
                            is_test=is_test,
                            is_pkg_init=is_pkg_init,
                            export_set=export_set,
                            result=result,
                        )
            elif isinstance(node, (ast.With, ast.AsyncWith)) and node.body:
                self._walk_body(
                    nodes=node.body,
                    parent_qualname=parent_qualname,
                    parent_symbol_id=parent_symbol_id,
                    in_class=in_class,
                    module_name=module_name,
                    subsystem=subsystem,
                    file_path=file_path,
                    is_test=is_test,
                    is_pkg_init=is_pkg_init,
                    export_set=export_set,
                    result=result,
                )

    def _collect_calls(
        self,
        func_node: ast.AST,
        source_symbol_id: str,
        file_path: str,
        result: AdapterParseResult,
    ) -> None:
        for child in ast.walk(func_node):
            if child is func_node:
                continue
            if isinstance(child, ast.Call):
                call_name = _safe_unparse(child.func)
                if call_name:
                    result.raw_references.append(
                        RawReference(
                            source_symbol_id=source_symbol_id,
                            target_name=call_name,
                            edge_type="calls",
                            file_path=file_path,
                            line_number=int(getattr(child, "lineno", getattr(func_node, "lineno", 1))),
                        )
                    )


class TypeScriptStubAdapter(LanguageAdapter):
    """Registered future adapter slot for TypeScript repositories (not yet implemented)."""

    language = "typescript"
    extensions = (".ts", ".tsx", ".mts", ".cts")
    is_implemented = False

    def parse_file(self, rel_path: str, content: str) -> AdapterParseResult:
        raise NotImplementedError(
            f"TypeScript AST adapter is not yet implemented for '{rel_path}'."
        )


class CppStubAdapter(LanguageAdapter):
    """Registered future adapter slot for C++ repositories (not yet implemented)."""

    language = "cpp"
    extensions = (".cpp", ".cc", ".cxx", ".hpp", ".hxx", ".hh", ".h", ".c")
    is_implemented = False

    def parse_file(self, rel_path: str, content: str) -> AdapterParseResult:
        raise NotImplementedError(
            f"C++ AST adapter is not yet implemented for '{rel_path}'."
        )


class LanguageAdapterRegistry:
    """Registry mapping file extensions to pluggable static language adapters."""

    def __init__(self, adapters: Optional[list[LanguageAdapter]] = None) -> None:
        self._adapters: dict[str, LanguageAdapter] = {}
        self._ext_map: dict[str, LanguageAdapter] = {}
        for adapter in adapters or [
            PythonASTAdapter(),
            TypeScriptStubAdapter(),
            CppStubAdapter(),
        ]:
            self.register(adapter)

    def register(self, adapter: LanguageAdapter) -> None:
        self._adapters[adapter.language] = adapter
        for ext in adapter.extensions:
            self._ext_map[ext.lower()] = adapter

    def get_for_extension(self, ext: str) -> Optional[LanguageAdapter]:
        return self._ext_map.get(ext.lower())

    def get_for_language(self, language: str) -> Optional[LanguageAdapter]:
        return self._adapters.get(language.lower())

    def implemented_languages(self) -> list[str]:
        return sorted(a.language for a in self._adapters.values() if a.is_implemented)

    def registered_languages(self) -> list[dict[str, object]]:
        return [
            {
                "language": a.language,
                "extensions": list(a.extensions),
                "implemented": a.is_implemented,
            }
            for a in sorted(self._adapters.values(), key=lambda x: x.language)
        ]

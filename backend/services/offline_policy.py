"""AST-based offline, determinism, and security policy checker for generated code & tests."""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from typing import Iterable, Optional

_EXTERNAL_URL_RE = re.compile(r"https?://(?!(?:localhost|127\.0\.0\.1|example\.com|example\.org)\b)[^\s'\"]+", re.IGNORECASE)


@dataclass
class ASTPolicyViolation:
    code: str
    message: str
    line: Optional[int] = None


@dataclass
class ASTPolicyResult:
    passed: bool
    violations: list[ASTPolicyViolation] = field(default_factory=list)
    function_names: list[str] = field(default_factory=list)
    test_functions: list[str] = field(default_factory=list)
    non_tautological_tests: int = 0

    def to_dict(self) -> dict:
        return {
            "passed": self.passed,
            "violations": [
                {"code": v.code, "message": v.message, "line": v.line}
                for v in self.violations
            ],
            "function_names": list(self.function_names),
            "test_functions": list(self.test_functions),
            "non_tautological_tests": self.non_tautological_tests,
        }


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _call_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    return ""


def _is_tautological_test_body(body: list[ast.stmt]) -> bool:
    """Detect trivial placeholder tests such as `pass`, `assert True`, `assert 1 == 1`."""
    stmts = [
        s
        for s in body
        if not (
            isinstance(s, ast.Expr)
            and isinstance(s.value, ast.Constant)
            and isinstance(s.value.value, str)
        )
    ]
    if not stmts:
        return True
    if all(isinstance(s, ast.Pass) for s in stmts):
        return True
    if len(stmts) == 1 and isinstance(stmts[0], ast.Assert):
        test_expr = stmts[0].test
        if isinstance(test_expr, ast.Constant) and bool(test_expr.value):
            return True
        if (
            isinstance(test_expr, ast.UnaryOp)
            and isinstance(test_expr.op, ast.Not)
            and isinstance(test_expr.operand, ast.Constant)
            and not bool(test_expr.operand.value)
        ):
            return True
        if (
            isinstance(test_expr, ast.Compare)
            and len(test_expr.ops) == 1
            and isinstance(test_expr.left, ast.Constant)
            and len(test_expr.comparators) == 1
            and isinstance(test_expr.comparators[0], ast.Constant)
        ):
            op = test_expr.ops[0]
            left_v = test_expr.left.value
            right_v = test_expr.comparators[0].value
            if isinstance(op, (ast.Eq, ast.Is)) and left_v == right_v:
                return True
            if isinstance(op, (ast.NotEq, ast.IsNot)) and left_v != right_v:
                return True
    return False


class ASTPolicyChecker:
    """Validates Python source or generated test files against offline and security policies."""

    def __init__(
        self,
        *,
        forbidden_imports: Iterable[str] = (),
        forbidden_calls: Iterable[str] = (),
        require_test_functions: bool = False,
        min_test_functions: int = 0,
        reject_external_urls: bool = True,
    ) -> None:
        self.forbidden_imports = {str(x).strip().split(".")[0] for x in forbidden_imports if str(x).strip()}
        self.forbidden_calls = {str(x).strip() for x in forbidden_calls if str(x).strip()}
        self.require_test_functions = require_test_functions
        self.min_test_functions = min_test_functions
        self.reject_external_urls = reject_external_urls

    def check_source(self, source: str, *, filename: str = "<generated>") -> ASTPolicyResult:
        violations: list[ASTPolicyViolation] = []
        if "\x00" in source:
            violations.append(
                ASTPolicyViolation(code="null_byte", message=f"Null byte detected in {filename}.")
            )
            return ASTPolicyResult(passed=False, violations=violations)

        try:
            tree = ast.parse(source, filename=filename)
        except SyntaxError as exc:
            violations.append(
                ASTPolicyViolation(
                    code="syntax_error",
                    message=f"Syntax error in {filename}: {exc.msg}",
                    line=exc.lineno,
                )
            )
            return ASTPolicyResult(passed=False, violations=violations)

        function_names: list[str] = []
        test_functions: list[str] = []
        non_tautological_tests = 0

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_mod = alias.name.split(".")[0]
                    if root_mod in self.forbidden_imports:
                        violations.append(
                            ASTPolicyViolation(
                                code="forbidden_import",
                                message=f"Forbidden offline/security import '{alias.name}' in {filename}.",
                                line=node.lineno,
                            )
                        )
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    root_mod = node.module.split(".")[0]
                    if root_mod in self.forbidden_imports:
                        violations.append(
                            ASTPolicyViolation(
                                code="forbidden_import",
                                message=f"Forbidden offline/security import from '{node.module}' in {filename}.",
                                line=node.lineno,
                            )
                        )
            elif isinstance(node, ast.Call):
                cname = _call_name(node.func)
                if cname in self.forbidden_calls or (
                    "." in cname and cname.split(".")[-1] in {"eval", "exec"} and cname in self.forbidden_calls
                ):
                    violations.append(
                        ASTPolicyViolation(
                            code="forbidden_call",
                            message=f"Forbidden call '{cname}' in {filename}.",
                            line=node.lineno,
                        )
                    )
                elif (
                    cname == "getattr"
                    and len(node.args) >= 2
                    and isinstance(node.args[1], ast.Constant)
                    and str(node.args[1].value) in {"eval", "exec", "__import__", "system", "popen", "Popen"}
                ):
                    violations.append(
                        ASTPolicyViolation(
                            code="forbidden_call",
                            message=f"Forbidden dynamic attribute lookup '{node.args[1].value}' in {filename}.",
                            line=node.lineno,
                        )
                    )
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                function_names.append(node.name)
                if node.name.startswith("test_"):
                    test_functions.append(node.name)
                    if _is_tautological_test_body(node.body):
                        violations.append(
                            ASTPolicyViolation(
                                code="tautological_test",
                                message=f"Test '{node.name}' has a trivial/tautological body.",
                                line=node.lineno,
                            )
                        )
                    else:
                        non_tautological_tests += 1

        if self.reject_external_urls:
            for lineno, line in enumerate(source.splitlines(), start=1):
                match = _EXTERNAL_URL_RE.search(line)
                if match:
                    violations.append(
                        ASTPolicyViolation(
                            code="external_url",
                            message=f"External URL '{match.group(0)}' violates offline policy in {filename}.",
                            line=lineno,
                        )
                    )

        if self.require_test_functions and non_tautological_tests < self.min_test_functions:
            violations.append(
                ASTPolicyViolation(
                    code="insufficient_tests",
                    message=(
                        f"Expected at least {self.min_test_functions} substantive test_* "
                        f"functions in {filename}, found {non_tautological_tests}."
                    ),
                )
            )

        return ASTPolicyResult(
            passed=len(violations) == 0,
            violations=violations,
            function_names=function_names,
            test_functions=test_functions,
            non_tautological_tests=non_tautological_tests,
        )

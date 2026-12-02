"""Tests for Phase 11 PatchVerifier, ASTPolicyChecker, and `solve.sh` integrity."""
from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.config import load_settings, reset_settings_cache
from services.execution_runner import ContainerExecutionResult
from services.patch_verifier import (
    PatchVerifier,
    parse_and_check_unified_diff,
    render_solve_sh,
    validate_solve_sh,
)


def _git(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _make_sample_git_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "sample_repo"
    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "src" / "pkg" / "__init__.py").write_text(
        'def greet(name: str) -> str:\n    return f"hello {name}"\n',
        encoding="utf-8",
        newline="\n",
    )
    (repo / "tests").mkdir()
    (repo / "tests" / "test_greet.py").write_text(
        "from pkg import greet\n\ndef test_greet():\n    assert greet('world') == 'hello world'\n",
        encoding="utf-8",
        newline="\n",
    )
    _git(["init"], repo)
    _git(["config", "user.email", "test@example.com"], repo)
    _git(["config", "user.name", "Test User"], repo)
    _git(["add", "."], repo)
    _git(["commit", "-m", "initial baseline"], repo)
    sha = _git(["rev-parse", "HEAD"], repo)
    return repo, sha


@pytest.fixture
def settings(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'p11v.db'}")
    reset_settings_cache()
    cfg = load_settings()
    yield cfg
    reset_settings_cache()


def test_static_diff_rejects_security_and_path_violations(settings):
    _, _, _, errs_empty = parse_and_check_unified_diff("", settings=settings)
    assert errs_empty

    traversal_diff = (
        "diff --git a/../escape.py b/../escape.py\n"
        "--- a/../escape.py\n"
        "+++ b/../escape.py\n"
        "@@ -1 +1 @@\n-a\n+b\n"
    )
    _, _, _, errs_trav = parse_and_check_unified_diff(traversal_diff, settings=settings)
    assert any("traversal" in e.lower() for e in errs_trav)

    forbidden_test_diff = (
        "diff --git a/tests/test_a.py b/tests/test_a.py\n"
        "--- a/tests/test_a.py\n"
        "+++ b/tests/test_a.py\n"
        "@@ -1 +1 @@\n-x\n+y\n"
    )
    _, _, _, errs_forb = parse_and_check_unified_diff(forbidden_test_diff, settings=settings)
    assert any("forbidden" in e.lower() for e in errs_forb)

    binary_diff = (
        "diff --git a/src/bin.dat b/src/bin.dat\n"
        "GIT binary patch\n"
        "literal 4\n"
        "LcmZQzU|<5P00031\n"
    )
    _, _, _, errs_bin = parse_and_check_unified_diff(binary_diff, settings=settings)
    assert any("binary" in e.lower() for e in errs_bin)

    symlink_diff = (
        "diff --git a/src/link.py b/src/link.py\n"
        "new file mode 120000\n"
        "--- /dev/null\n"
        "+++ b/src/link.py\n"
        "@@ -0,0 +1 @@\n+/etc/passwd\n"
    )
    _, _, _, errs_sym = parse_and_check_unified_diff(symlink_diff, settings=settings)
    assert any("symlink" in e.lower() for e in errs_sym)

    delete_diff = (
        "diff --git a/src/old.py b/src/old.py\n"
        "deleted file mode 100644\n"
        "--- a/src/old.py\n"
        "+++ /dev/null\n"
        "@@ -1 +0,0 @@\n-pass\n"
    )
    _, _, _, errs_del = parse_and_check_unified_diff(delete_diff, settings=settings)
    assert any("deletion" in e.lower() for e in errs_del)


def test_solve_sh_generation_and_validation_lf():
    diff = (
        "diff --git a/src/pkg/__init__.py b/src/pkg/__init__.py\r\n"
        "--- a/src/pkg/__init__.py\r\n"
        "+++ b/src/pkg/__init__.py\r\n"
        "@@ -1,2 +1,3 @@\r\n"
        " def greet(name: str) -> str:\r\n"
        "     return f\"hello {name}\"\r\n"
        "+    \r\n"
    )
    solve = render_solve_sh(diff)
    assert "\r" not in solve
    norm_sha = hashlib.sha256(diff.replace("\r\n", "\n").encode("utf-8")).hexdigest()
    assert validate_solve_sh(solve, norm_sha) == []
    assert validate_solve_sh(solve.replace("\n", "\r\n"), norm_sha)
    assert validate_solve_sh(solve, "0" * 64)


def test_patch_verifier_disposable_worktree_and_ast_policy(tmp_path: Path, settings):
    repo, sha = _make_sample_git_repo(tmp_path)
    verifier = PatchVerifier(settings=settings)

    valid_diff = (
        "diff --git a/src/pkg/__init__.py b/src/pkg/__init__.py\n"
        "--- a/src/pkg/__init__.py\n"
        "+++ b/src/pkg/__init__.py\n"
        "@@ -1,2 +1,5 @@\n"
        " def greet(name: str) -> str:\n"
        "     return f\"hello {name}\"\n"
        "+\n"
        "+def greet_json(name: str) -> dict:\n"
        "+    return {\"greeting\": greet(name)}\n"
    )
    res_ok = verifier.verify_patch(
        diff_text=valid_diff,
        repo_path=repo,
        base_commit=sha,
        verify_in_docker=False,
    )
    assert res_ok.passed is True
    assert res_ok.git_apply_clean is True
    assert res_ok.sast_passed is True
    assert res_ok.files_changed == ["src/pkg/__init__.py"]
    assert res_ok.lines_added == 3
    # Ensure baseline repo was NOT mutated!
    assert _git(["status", "--porcelain"], repo) == ""

    # Unsafe AST import must be rejected
    bad_ast_diff = (
        "diff --git a/src/pkg/__init__.py b/src/pkg/__init__.py\n"
        "--- a/src/pkg/__init__.py\n"
        "+++ b/src/pkg/__init__.py\n"
        "@@ -1,2 +1,5 @@\n"
        "+import socket\n"
        " def greet(name: str) -> str:\n"
        "     return f\"hello {name}\"\n"
        "+def exfil():\n"
        "+    return eval('1+1')\n"
    )
    res_ast = verifier.verify_patch(
        diff_text=bad_ast_diff,
        repo_path=repo,
        base_commit=sha,
        verify_in_docker=False,
    )
    assert res_ast.passed is False
    assert res_ast.git_apply_clean is True
    assert res_ast.sast_passed is False
    assert any("AST policy" in e for e in res_ast.errors)

    # Conflicting patch fails git apply --check cleanly
    conflict_diff = (
        "diff --git a/src/pkg/__init__.py b/src/pkg/__init__.py\n"
        "--- a/src/pkg/__init__.py\n"
        "+++ b/src/pkg/__init__.py\n"
        "@@ -1,2 +1,2 @@\n"
        "-def nonexistent():\n"
        "+def mutated():\n"
        "     pass\n"
    )
    res_conf = verifier.verify_patch(
        diff_text=conflict_diff,
        repo_path=repo,
        base_commit=sha,
        verify_in_docker=False,
    )
    assert res_conf.passed is False
    assert res_conf.git_apply_clean is False


def test_patch_verifier_propagates_docker_syntax_and_infra_errors(tmp_path: Path, settings):
    repo, sha = _make_sample_git_repo(tmp_path)

    class _FakeRunner:
        def __init__(self, classification: str, exit_code: int):
            self.classification = classification
            self.exit_code = exit_code
            self.commands = []

        def run_command(self, **kwargs):
            self.commands.append(kwargs["command"])
            return (
                ContainerExecutionResult(
                    classification=self.classification,
                    exit_code=self.exit_code,
                    stdout="",
                    stderr="docker unavailable" if self.classification == "INFRASTRUCTURE_ERROR" else "",
                    duration_sec=0.1,
                    execution_run_id="exec-123",
                ),
                {},
            )

    valid_diff = (
        "diff --git a/src/pkg/__init__.py b/src/pkg/__init__.py\n"
        "--- a/src/pkg/__init__.py\n"
        "+++ b/src/pkg/__init__.py\n"
        "@@ -1,2 +1,4 @@\n"
        " def greet(name: str) -> str:\n"
        "     return f\"hello {name}\"\n"
        "+def shout(name: str) -> str:\n"
        "+    return greet(name).upper()\n"
    )

    ok_runner = _FakeRunner("SUCCESS", 0)
    res_ok = PatchVerifier(settings=settings, execution_runner=ok_runner).verify_patch(
        diff_text=valid_diff,
        repo_path=repo,
        base_commit=sha,
        verify_in_docker=True,
    )
    assert res_ok.passed is True
    assert res_ok.docker_syntax_passed is True
    assert ok_runner.commands == [["python", "-m", "py_compile", "src/pkg/__init__.py"]]

    infra_runner = _FakeRunner("INFRASTRUCTURE_ERROR", -1)
    res_infra = PatchVerifier(settings=settings, execution_runner=infra_runner).verify_patch(
        diff_text=valid_diff,
        repo_path=repo,
        base_commit=sha,
        verify_in_docker=True,
    )
    assert res_infra.passed is False
    assert res_infra.infrastructure_error is True


def test_patch_verifier_audit_hardening_modes_renames_duplicates_and_sha(tmp_path: Path, settings):
    from services.offline_policy import ASTPolicyChecker

    # Case-insensitive forbidden prefix & UNC path
    for bad_path in ("TESTS/test_sneak.py", ".GIT/config", "//server/share/x.py", "C:/abs/x.py"):
        diff = f"diff --git a/{bad_path} b/{bad_path}\n--- a/{bad_path}\n+++ b/{bad_path}\n@@ -1 +1 @@\n-a\n+b\n"
        _, _, _, errs = parse_and_check_unified_diff(diff, settings=settings)
        assert errs, f"Expected rejection for {bad_path}"

    # Executable mode 100755 & rename/copy & duplicate file section
    exec_diff = (
        "diff --git a/src/pkg/run.py b/src/pkg/run.py\n"
        "new file mode 100755\n"
        "--- /dev/null\n"
        "+++ b/src/pkg/run.py\n"
        "@@ -0,0 +1 @@\n+x = 1\n"
    )
    _, _, _, errs_exec = parse_and_check_unified_diff(exec_diff, settings=settings)
    assert any("mode" in e.lower() for e in errs_exec)

    rename_diff = (
        "diff --git a/src/pkg/a.py b/src/pkg/b.py\n"
        "rename from src/pkg/a.py\n"
        "rename to src/pkg/b.py\n"
        "--- a/src/pkg/a.py\n"
        "+++ b/src/pkg/b.py\n"
        "@@ -1 +1 @@\n-x = 1\n+x = 2\n"
    )
    _, _, _, errs_ren = parse_and_check_unified_diff(rename_diff, settings=settings)
    assert any("rename" in e.lower() for e in errs_ren)

    dup_diff = (
        "diff --git a/src/pkg/__init__.py b/src/pkg/__init__.py\n"
        "--- a/src/pkg/__init__.py\n"
        "+++ b/src/pkg/__init__.py\n"
        "@@ -1 +1 @@\n-a\n+b\n"
        "diff --git a/src/pkg/__init__.py b/src/pkg/__init__.py\n"
        "--- a/src/pkg/__init__.py\n"
        "+++ b/src/pkg/__init__.py\n"
        "@@ -1 +1 @@\n-b\n+c\n"
    )
    _, _, _, errs_dup = parse_and_check_unified_diff(dup_diff, settings=settings)
    assert any("duplicate" in e.lower() for e in errs_dup)

    # Reject short/invalid base_commit SHA without mutating repo
    repo, sha = _make_sample_git_repo(tmp_path)
    verifier = PatchVerifier(settings=settings)
    bad_sha_res = verifier.verify_patch(
        diff_text="diff --git a/src/pkg/__init__.py b/src/pkg/__init__.py\n--- a/src/pkg/__init__.py\n+++ b/src/pkg/__init__.py\n@@ -1 +1 @@\n-a\n+b\n",
        repo_path=repo,
        base_commit="HEAD",
        verify_in_docker=False,
    )
    assert bad_sha_res.passed is False
    assert any("base_commit" in e for e in bad_sha_res.errors)
    assert _git(["status", "--porcelain"], repo) == ""

    # ASTPolicyChecker catches async tautologies & getattr obfuscation
    checker = ASTPolicyChecker(require_test_functions=True, min_test_functions=1)
    ast_res = checker.check_source(
        "async def test_bad():\n    assert not False\n\ndef sneaky():\n    return getattr(__builtins__, 'eval')('1+1')\n"
    )
    codes = {v.code for v in ast_res.violations}
    assert "tautological_test" in codes
    assert "forbidden_call" in codes


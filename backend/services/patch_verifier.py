"""Reference Patch & `solve.sh` Verifier (Phase 11)."""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import uuid
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Optional

from sqlalchemy.orm import Session

from core.config import Settings, get_settings
from core.path_manager import PathManager
from services.execution_runner import ExecutionRunner
from services.offline_policy import ASTPolicyChecker

_DIFF_HEADER_RE = re.compile(r"^diff --git a/(.+?) b/(.+?)$")
_MODE_LINE_RE = re.compile(r"^(?:new file mode|old mode|new mode|deleted file mode)\s+(\d+)")
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@")


@dataclass
class PatchVerificationResult:
    passed: bool
    patch_sha256: str
    files_changed: list[str] = field(default_factory=list)
    lines_added: int = 0
    lines_removed: int = 0
    git_apply_clean: bool = False
    sast_passed: bool = False
    docker_syntax_passed: bool = False
    infrastructure_error: bool = False
    execution_run_id: Optional[str] = None
    errors: list[str] = field(default_factory=list)
    ast_findings: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "patch_sha256": self.patch_sha256,
            "files_changed": list(self.files_changed),
            "lines_added": self.lines_added,
            "lines_removed": self.lines_removed,
            "git_apply_clean": self.git_apply_clean,
            "sast_passed": self.sast_passed,
            "docker_syntax_passed": self.docker_syntax_passed,
            "infrastructure_error": self.infrastructure_error,
            "execution_run_id": self.execution_run_id,
            "errors": list(self.errors),
            "ast_findings": list(self.ast_findings),
        }


def render_solve_sh(diff_text: str) -> str:
    """Render deterministic LF-only Harbor `solution/solve.sh` applying `reference.patch`."""
    normalized = diff_text.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.endswith("\n"):
        normalized += "\n"
    marker = "__RTF_PATCH_EOF__"
    while marker in normalized:
        marker += "_END"
    script = (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n\n"
        f"git apply --whitespace=nowarn - <<'{marker}'\n"
        f"{normalized}"
        f"{marker}\n"
    )
    return script


def validate_solve_sh(solve_sh_text: str, expected_patch_sha256: str) -> list[str]:
    """Verify LF-only line endings, shebang, strict flags, and exact patch payload digest."""
    errors: list[str] = []
    if "\r" in solve_sh_text:
        errors.append("solve.sh contains CR/CRLF characters; LF-only is required.")
    if not solve_sh_text.startswith("#!/usr/bin/env bash\n"):
        errors.append("solve.sh must start with '#!/usr/bin/env bash'.")
    if "set -euo pipefail" not in solve_sh_text:
        errors.append("solve.sh must enable 'set -euo pipefail'.")
    match = re.search(
        r"git apply[^\n]*<<'([^']+)'\n(.*?)\n\1\n?$",
        solve_sh_text,
        flags=re.DOTALL,
    )
    if not match:
        errors.append("solve.sh missing clean single-quoted git apply heredoc.")
        return errors
    embedded = match.group(2) + "\n"
    actual_sha = hashlib.sha256(embedded.encode("utf-8")).hexdigest()
    if actual_sha != expected_patch_sha256:
        errors.append(
            f"solve.sh embedded diff SHA-256 ({actual_sha}) != expected patch SHA-256 ({expected_patch_sha256})."
        )
    return errors


def _validate_relpath(raw_path: str, *, forbidden_prefixes: list[str]) -> Optional[str]:
    if not raw_path or "\x00" in raw_path:
        return f"Empty or null-byte path rejected: {raw_path!r}"
    if "\\" in raw_path or raw_path.startswith("/") or "//" in raw_path or ":" in raw_path:
        return f"Unsafe non-POSIX or absolute diff path rejected: {raw_path!r}"
    pure = PurePosixPath(raw_path)
    if any(part in ("..", ".", "") for part in pure.parts):
        return f"Path traversal or malformed path rejected: {raw_path!r}"
    norm = pure.as_posix()
    norm_low = norm.lower()
    for prefix in forbidden_prefixes:
        clean_prefix = prefix.replace("\\", "/").lstrip("/").lower()
        if clean_prefix.endswith("/"):
            if norm_low.startswith(clean_prefix) or norm_low == clean_prefix.rstrip("/"):
                return f"Patch modifies forbidden path '{norm}' (matches prefix '{clean_prefix}')."
        else:
            if norm_low == clean_prefix or norm_low.startswith(f"{clean_prefix}/"):
                return f"Patch modifies forbidden path '{norm}' (matches '{clean_prefix}')."
    return None


def parse_and_check_unified_diff(
    diff_text: str,
    *,
    settings: Settings,
) -> tuple[list[str], int, int, list[str]]:
    """Inspect diff headers, modes, binary/symlink markers, paths, and line counts."""
    errors: list[str] = []
    if not diff_text or not diff_text.strip():
        return [], 0, 0, ["Generated patch is empty."]
    if "\x00" in diff_text:
        return [], 0, 0, ["Generated patch contains NUL byte."]

    raw_bytes = diff_text.encode("utf-8")
    if len(raw_bytes) > settings.patch_max_bytes:
        errors.append(
            f"Patch size {len(raw_bytes)} bytes exceeds patch_max_bytes ({settings.patch_max_bytes})."
        )

    lines = diff_text.splitlines()
    if len(lines) > settings.patch_max_diff_lines:
        errors.append(
            f"Patch has {len(lines)} lines exceeding patch_max_diff_lines ({settings.patch_max_diff_lines})."
        )

    files_changed: list[str] = []
    seen_files: set[str] = set()
    lines_added = 0
    lines_removed = 0
    has_hunk = False
    in_hunk = False

    forbidden = list(settings.patch_forbidden_path_prefixes)

    for lineno, line in enumerate(lines, start=1):
        if line.startswith("GIT binary patch") or (
            line.startswith("Binary files ") and line.endswith(" differ")
        ):
            errors.append(f"Binary patch rejected at line {lineno}.")
            continue

        if line.startswith(("rename from ", "rename to ", "copy from ", "copy to ")):
            errors.append(f"Rename/copy operation rejected at line {lineno}: {line}")
            continue

        if line.startswith("deleted file mode "):
            errors.append(f"File deletion mode rejected at line {lineno}: {line}")
            continue

        mode_match = _MODE_LINE_RE.match(line)
        if mode_match:
            mode_val = mode_match.group(1)
            if mode_val.startswith("120") or mode_val.startswith("160"):
                errors.append(f"Symlink or gitlink mode '{mode_val}' rejected at line {lineno}.")
            elif mode_val != "100644":
                errors.append(f"Unexpected file mode '{mode_val}' (executable/special bit) rejected at line {lineno}.")

        header_match = _DIFF_HEADER_RE.match(line)
        if header_match:
            in_hunk = False
            left, right = header_match.group(1), header_match.group(2)
            for candidate_path in (left, right):
                err = _validate_relpath(candidate_path, forbidden_prefixes=forbidden)
                if err:
                    errors.append(err)
            if right in seen_files:
                errors.append(f"Duplicate diff entry for '{right}' rejected at line {lineno}.")
            else:
                seen_files.add(right)
                files_changed.append(right)
            continue

        if line.startswith("--- "):
            in_hunk = False
            path_part = line[4:].split("\t", 1)[0].strip()
            if path_part != "/dev/null":
                if not path_part.startswith("a/"):
                    errors.append(f"Expected '--- a/...' or '--- /dev/null' at line {lineno}, got {path_part!r}.")
                else:
                    err = _validate_relpath(path_part[2:], forbidden_prefixes=forbidden)
                    if err:
                        errors.append(err)
            continue

        if line.startswith("+++ "):
            in_hunk = False
            path_part = line[4:].split("\t", 1)[0].strip()
            if path_part == "/dev/null":
                errors.append(f"File deletion via '+++ /dev/null' is rejected at line {lineno}.")
            elif not path_part.startswith("b/"):
                errors.append(f"Expected '+++ b/...' at line {lineno}, got {path_part!r}.")
            else:
                rel = path_part[2:]
                err = _validate_relpath(rel, forbidden_prefixes=forbidden)
                if err:
                    errors.append(err)
                if rel not in seen_files:
                    seen_files.add(rel)
                    files_changed.append(rel)
            continue

        if _HUNK_RE.match(line):
            has_hunk = True
            in_hunk = True
            continue

        if in_hunk:
            if line.startswith("+"):
                lines_added += 1
            elif line.startswith("-"):
                lines_removed += 1

    if not files_changed or not has_hunk:
        errors.append("Unified diff must contain at least one file header and @@ hunk.")
    if len(files_changed) > settings.patch_max_files:
        errors.append(
            f"Patch modifies {len(files_changed)} files exceeding patch_max_files ({settings.patch_max_files})."
        )
    if lines_added == 0 and lines_removed == 0:
        errors.append("Patch makes zero added or removed lines.")

    return files_changed, lines_added, lines_removed, errors


class PatchVerifier:
    """Multi-layer verifier for generated reference patches and `solve.sh` scripts."""

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        execution_runner: Optional[ExecutionRunner] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.execution_runner = execution_runner or ExecutionRunner(settings=self.settings)
        self.path_manager = PathManager.from_settings(self.settings)
        self.ast_checker = ASTPolicyChecker(
            forbidden_imports=self.settings.patch_forbidden_imports,
            forbidden_calls=self.settings.patch_forbidden_calls,
            require_test_functions=False,
            reject_external_urls=True,
        )

    @staticmethod
    def _git(args: list[str], *, cwd: Path, timeout_sec: int = 60) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        return subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            shell=False,
            check=False,
        )

    def verify_patch(
        self,
        *,
        diff_text: str,
        repo_path: Path,
        base_commit: str,
        db: Optional[Session] = None,
        job_id: Optional[str] = None,
        snapshot_id: Optional[str] = None,
        owner_id: Optional[str] = None,
        verify_in_docker: bool = True,
        cancel_check: Optional[Callable[[], bool]] = None,
        heartbeat_callback: Optional[Callable[[], None]] = None,
    ) -> PatchVerificationResult:
        normalized_diff = diff_text.replace("\r\n", "\n").replace("\r", "\n")
        if normalized_diff and not normalized_diff.endswith("\n"):
            normalized_diff += "\n"
        patch_sha256 = hashlib.sha256(normalized_diff.encode("utf-8")).hexdigest()

        if not re.fullmatch(r"[0-9a-f]{40}", str(base_commit or "").strip()):
            return PatchVerificationResult(
                passed=False,
                patch_sha256=patch_sha256,
                errors=[f"Invalid 40-character base_commit SHA: {base_commit!r}"],
            )

        files_changed, lines_added, lines_removed, static_errors = parse_and_check_unified_diff(
            normalized_diff,
            settings=self.settings,
        )
        if static_errors:
            return PatchVerificationResult(
                passed=False,
                patch_sha256=patch_sha256,
                files_changed=files_changed,
                lines_added=lines_added,
                lines_removed=lines_removed,
                errors=static_errors,
            )

        scope_dir = self.path_manager.get_temp_dir(
            f"patch_verify_{uuid.uuid4().hex}", create=True
        )
        wt_dir = scope_dir / "repo"
        patch_file = scope_dir / "candidate.patch"
        patch_file.write_bytes(normalized_diff.encode("utf-8"))

        errors: list[str] = []
        ast_findings: list[dict[str, Any]] = []
        git_apply_clean = False
        sast_passed = False
        docker_syntax_passed = False
        infrastructure_error = False
        execution_run_id: Optional[str] = None

        try:
            # Create a strictly isolated clone inside TEMP_ROOT without mutating repo_path
            clone_proc = self._git(
                ["clone", "--quiet", "--local", "--no-hardlinks", str(repo_path), str(wt_dir)],
                cwd=scope_dir,
                timeout_sec=120,
            )
            if clone_proc.returncode != 0:
                errors.append(f"Disposable git clone failed: {clone_proc.stderr.strip() or clone_proc.stdout.strip()}")
                return PatchVerificationResult(
                    passed=False,
                    patch_sha256=patch_sha256,
                    files_changed=files_changed,
                    lines_added=lines_added,
                    lines_removed=lines_removed,
                    errors=errors,
                )

            co_proc = self._git(["checkout", "--quiet", "--detach", base_commit], cwd=wt_dir)
            if co_proc.returncode != 0:
                errors.append(
                    f"Failed to detach HEAD at base commit {base_commit}: {co_proc.stderr.strip()}"
                )
                return PatchVerificationResult(
                    passed=False,
                    patch_sha256=patch_sha256,
                    files_changed=files_changed,
                    lines_added=lines_added,
                    lines_removed=lines_removed,
                    errors=errors,
                )

            check_proc = self._git(["apply", "--check", "--verbose", str(patch_file)], cwd=wt_dir)
            if check_proc.returncode != 0:
                errors.append(
                    f"git apply --check failed: {check_proc.stderr.strip() or check_proc.stdout.strip()}"
                )
                return PatchVerificationResult(
                    passed=False,
                    patch_sha256=patch_sha256,
                    files_changed=files_changed,
                    lines_added=lines_added,
                    lines_removed=lines_removed,
                    errors=errors,
                )

            apply_proc = self._git(["apply", "--whitespace=nowarn", str(patch_file)], cwd=wt_dir)
            if apply_proc.returncode != 0:
                errors.append(
                    f"git apply failed: {apply_proc.stderr.strip() or apply_proc.stdout.strip()}"
                )
                return PatchVerificationResult(
                    passed=False,
                    patch_sha256=patch_sha256,
                    files_changed=files_changed,
                    lines_added=lines_added,
                    lines_removed=lines_removed,
                    errors=errors,
                )
            git_apply_clean = True

            # Verify no unexpected symlinks or paths appeared in working tree
            status_proc = self._git(["status", "--porcelain"], cwd=wt_dir)
            actual_paths: set[str] = set()
            for line in status_proc.stdout.splitlines():
                if len(line) >= 4:
                    rel_item = line[3:].strip().strip('"').replace("\\", "/")
                    if rel_item:
                        actual_paths.add(rel_item)
            expected_set = set(files_changed)
            if actual_paths != expected_set:
                errors.append(
                    f"Post-apply working tree mismatch: expected {sorted(expected_set)}, got {sorted(actual_paths)}."
                )

            # Check AST offline/security policy on all changed Python files
            sast_ok = True
            for rel_path in files_changed:
                target_file = self.path_manager.resolve_within(wt_dir, rel_path, allow_symlinks=False)
                if not target_file.exists():
                    errors.append(f"Changed file missing after git apply: '{rel_path}'.")
                    sast_ok = False
                    continue
                if target_file.suffix == ".py":
                    src = target_file.read_text(encoding="utf-8")
                    ast_res = self.ast_checker.check_source(src, filename=rel_path)
                    base_counts: Counter[tuple[str, str]] = Counter()
                    base_proc = self._git(["show", f"{base_commit}:{rel_path}"], cwd=wt_dir)
                    if base_proc.returncode == 0 and base_proc.stdout:
                        base_res = self.ast_checker.check_source(base_proc.stdout, filename=rel_path)
                        base_counts = Counter((v.code, v.message) for v in base_res.violations)
                    new_violations = []
                    seen_budget = Counter(base_counts)
                    for v in ast_res.violations:
                        key = (v.code, v.message)
                        if v.code != "syntax_error" and seen_budget[key] > 0:
                            seen_budget[key] -= 1
                            continue
                        new_violations.append(v)
                    if new_violations:
                        sast_ok = False
                        for v in new_violations:
                            errors.append(f"AST policy failure in {rel_path}:{v.line or '?'}: {v.message}")
                        ast_findings.append(
                            {
                                "file": rel_path,
                                "passed": False,
                                "violations": [
                                    {"code": v.code, "message": v.message, "line": v.line}
                                    for v in new_violations
                                ],
                            }
                        )
            sast_passed = sast_ok and len(errors) == 0

            # Verify solve.sh roundtrip integrity before container compile check
            solve_sh_text = render_solve_sh(normalized_diff)
            solve_errors = validate_solve_sh(solve_sh_text, patch_sha256)
            if solve_errors:
                errors.extend(solve_errors)
                sast_passed = False

            if verify_in_docker and sast_passed:
                py_targets = [p for p in files_changed if p.endswith(".py")]
                compile_targets = py_targets if py_targets else ["src"]
                cmd = ["python", "-m", "py_compile", *compile_targets] if py_targets else [
                    "python",
                    "-m",
                    "compileall",
                    "-q",
                    ".",
                ]
                run_res, _ = self.execution_runner.run_command(
                    command=cmd,
                    workspace_src=wt_dir,
                    db=db,
                    job_id=job_id,
                    snapshot_id=snapshot_id,
                    owner_id=owner_id,
                    timeout_sec=self.settings.patch_syntax_check_timeout_sec,
                    cancel_check=cancel_check,
                    heartbeat_callback=heartbeat_callback,
                )
                execution_run_id = run_res.execution_run_id
                if run_res.classification != "SUCCESS" or run_res.exit_code != 0:
                    if run_res.classification == "INFRASTRUCTURE_ERROR":
                        infrastructure_error = True
                    errors.append(
                        f"Docker syntax check failed ({run_res.classification}, exit={run_res.exit_code}): "
                        f"{(run_res.stderr or run_res.stdout)[:800]}"
                    )
                else:
                    docker_syntax_passed = True
            elif not verify_in_docker:
                docker_syntax_passed = True

        finally:
            self.path_manager.cleanup_temp_dir(scope_dir)

        passed = (
            git_apply_clean
            and sast_passed
            and docker_syntax_passed
            and len(errors) == 0
        )
        return PatchVerificationResult(
            passed=passed,
            patch_sha256=patch_sha256,
            files_changed=files_changed,
            lines_added=lines_added,
            lines_removed=lines_removed,
            git_apply_clean=git_apply_clean,
            sast_passed=sast_passed,
            docker_syntax_passed=docker_syntax_passed,
            infrastructure_error=infrastructure_error,
            execution_run_id=execution_run_id,
            errors=errors,
            ast_findings=ast_findings,
        )

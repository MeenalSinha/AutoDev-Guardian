"""Isolated per-mutant Docker workspace runner via existing ExecutionRunner."""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Callable, Optional

from sqlalchemy.orm import Session

from core.config import Settings, get_settings
from core.path_manager import PathManager
from services.execution_runner import ContainerExecutionResult, ExecutionRunner
from services.quality.schemas import MutantSpec


class MutantDockerRunner:
    """Executes one mutant at a time in its own disposable workspace inside isolated Docker."""

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        execution_runner: Optional[ExecutionRunner] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.execution_runner = execution_runner or ExecutionRunner(settings=self.settings)
        self.path_manager = PathManager.from_settings(self.settings)

    @staticmethod
    def _git(args: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        return subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            shell=False,
            check=False,
        )

    def prepare_patched_reference_tree(
        self,
        *,
        repo_path: Path,
        base_commit: str,
        diff_text: str,
        dest_dir: Path,
    ) -> None:
        """Create a fresh disposable baseline clone and apply the reference patch cleanly."""
        if (repo_path / ".git").exists():
            cl = self._git(
                ["clone", "--local", "--no-hardlinks", str(repo_path), str(dest_dir)],
                cwd=repo_path.parent,
            )
            if cl.returncode != 0:
                raise RuntimeError(f"Disposable git clone failed: {cl.stderr.strip()}")
            co = self._git(["checkout", base_commit], cwd=dest_dir)
            if co.returncode != 0:
                raise RuntimeError(f"git checkout '{base_commit}' failed: {co.stderr.strip()}")
            patch_proc = subprocess.run(
                ["git", "apply", "--whitespace=nowarn", "-"],
                input=diff_text.replace("\r\n", "\n"),
                cwd=str(dest_dir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                shell=False,
                check=False,
            )
            if patch_proc.returncode != 0:
                raise RuntimeError(f"git apply failed preparing reference tree: {patch_proc.stderr.strip()}")
        else:
            raise RuntimeError(f"Verified repository directory '{repo_path}' lacks .git metadata.")

    def execute_mutant(
        self,
        *,
        patched_tree: Path,
        mutant: MutantSpec,
        test_files: dict[str, str],
        fail_to_pass_nodeids: list[str],
        db: Optional[Session],
        job_id: Optional[str],
        snapshot_id: Optional[str],
        owner_id: Optional[str],
        cancel_check: Optional[Callable[[], bool]] = None,
        heartbeat_callback: Optional[Callable[[], None]] = None,
    ) -> tuple[ContainerExecutionResult, bytes]:
        """Materialize a per-mutant workspace, overlay mutated file & tests, and execute in Docker."""
        scope_id = f"mut_{mutant.mutant_id}_{uuid.uuid4().hex[:6]}"
        work_root = self.path_manager.get_temp_dir(scope_id)
        mutant_ws = work_root / "ws"
        try:
            shutil.copytree(patched_tree, mutant_ws, ignore=shutil.ignore_patterns(".git", "__pycache__"))
            target_file = self.path_manager.resolve_within(
                mutant_ws, mutant.file_path, allow_symlinks=False
            )
            target_file.write_text(mutant.mutated_source, encoding="utf-8", newline="\n")

            for rel_t, content_t in test_files.items():
                clean_rel = rel_t.replace("\\", "/").lstrip("/")
                tp = self.path_manager.resolve_within(mutant_ws, clean_rel, allow_symlinks=False)
                tp.parent.mkdir(parents=True, exist_ok=True)
                tp.write_text(content_t, encoding="utf-8", newline="\n")

            junit_rel = "_rtf_mutant_junit.xml"
            quoted_nodes = " ".join(shlex.quote(n) for n in fail_to_pass_nodeids)
            script = (
                "mkdir -p /tmp/pybase .rtf_mut_tmp && "
                "python -m pip install --user --no-build-isolation --no-deps --no-index -e . >/tmp/install.log 2>&1 || "
                "{ cat /tmp/install.log >&2; echo '__RTF_MUTANT_INSTALL_FAILED__=1'; echo '__RTF_MUTANT_RC__=2'; exit 0; }; "
                "set +e; "
                f"pytest --basetemp=.rtf_mut_tmp -q --junitxml={shlex.quote(junit_rel)} {quoted_nodes}; "
                "RC=$?; "
                "set -e; "
                'echo "__RTF_MUTANT_RC__=${RC}"; '
                "exit 0"
            )
            run_res, copied = self.execution_runner.run_command(
                command=["/bin/sh", "-ec", script],
                workspace_src=mutant_ws,
                db=db,
                job_id=job_id,
                snapshot_id=snapshot_id,
                owner_id=owner_id,
                timeout_sec=int(self.settings.mutation_timeout_sec),
                cancel_check=cancel_check,
                heartbeat_callback=heartbeat_callback,
                copy_out_relpaths=[junit_rel],
            )
            return run_res, copied.get(junit_rel, b"")
        finally:
            self.path_manager.cleanup_temp_dir(work_root)

"""Harbor 0.25.x Task Packager & Linter Validator (Phase 13 / DAG Stage 12)."""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import harbor as _harbor_sdk
import tomli_w
from harbor.models.task.config import TaskConfig
from harbor.models.task.task import Task as HarborSDKTask
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.artifacts import ArtifactStore
from core.config import Settings, get_settings
from core.models import (
    FeatureCandidate,
    FeatureSpecification,
    HarborTask,
    ReferencePatch,
    TestSuite,
)
from core.path_manager import PathManager
from core.repositories import TaskRepository
from core.repo_allowlist import validate_repository_identity

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9-]+")


class HarborPackagingError(RuntimeError):
    """Raised when Harbor task packaging, visibility check, or harbor lint fails."""


@dataclass
class HarborLintOutcome:
    harbor_version: str
    sdk_valid: bool
    lint_passed: bool
    exit_code: int
    findings: list[dict[str, Any]] = field(default_factory=list)
    raw_output: str = ""


def normalize_task_slug(raw_slug: str, index: int) -> str:
    slug = _SLUG_CLEAN_RE.sub("-", raw_slug.lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    if not slug:
        slug = f"task-{index:03d}"
    return slug[:64].rstrip("-")


def build_task_toml(
    *,
    task_slug: str,
    title: str,
    repo_slug: str,
    base_commit: str,
    license_spdx: str,
    subsystem: str,
    settings: Settings,
) -> str:
    """Build Harbor `0.25.0` schema v1.4 `task.toml` via `tomli_w` and validate via `TaskConfig`."""
    clean_sha = str(base_commit or "").strip()
    if not re.fullmatch(r"[0-9a-f]{40}", clean_sha):
        raise HarborPackagingError(f"Invalid 40-character base_commit SHA for task.toml: {base_commit!r}")
    if not str(license_spdx or "").strip():
        raise HarborPackagingError("Verified license_spdx is required for task.toml.")
    try:
        validate_repository_identity(repo_slug)
    except Exception as exc:
        raise HarborPackagingError(f"Repository '{repo_slug}' is not allowlisted: {exc}") from exc

    payload: dict[str, Any] = {
        "schema_version": str(settings.harbor_schema_version),
        "task": {
            "name": f"repotask-forge/{task_slug}",
            "version": "1.0.0",
            "description": title[:300],
        },
        "metadata": {
            "repository": repo_slug,
            "base_commit": clean_sha,
            "task_slug": task_slug,
            "license": license_spdx,
            "subsystem": subsystem,
            "harbor": {
                "lint": {
                    "ignore": list(settings.harbor_lint_ignored_rules),
                }
            },
        },
        "verifier": {
            "timeout_sec": float(settings.harbor_verifier_timeout_sec),
            "environment_mode": str(settings.harbor_verifier_environment_mode),
        },
        "agent": {
            "timeout_sec": float(settings.harbor_agent_timeout_sec),
            "user": str(settings.harbor_runner_dockerfile_user),
        },
        "environment": {
            "build_timeout_sec": float(settings.harbor_env_build_timeout_sec),
            "os": "linux",
            "cpus": int(settings.harbor_env_cpus),
            "memory_mb": int(settings.harbor_env_memory_mb),
            "storage_mb": int(settings.harbor_env_storage_mb),
        },
        "solution": {},
    }
    toml_text = tomli_w.dumps(payload).replace("\r\n", "\n")
    # Strict schema validation using installed Harbor 0.25.0 Pydantic model
    TaskConfig.model_validate_toml(toml_text)
    return toml_text


def build_environment_dockerfile(
    *,
    repo_slug: str,
    base_commit: str,
    settings: Settings,
) -> str:
    """Generate digest-pinned, non-root, offline-capable Harbor `environment/Dockerfile`."""
    user = settings.harbor_runner_dockerfile_user
    uid = settings.harbor_runner_uid
    gid = settings.harbor_runner_gid
    lines = [
        f"FROM {settings.harbor_base_docker_image}",
        "",
        "ENV PYTHONDONTWRITEBYTECODE=1 \\",
        "    PYTHONUNBUFFERED=1 \\",
        "    PIP_DISABLE_PIP_VERSION_CHECK=1 \\",
        "    PIP_NO_CACHE_DIR=1",
        "",
        f"# Pinned baseline commit: {base_commit} ({repo_slug})",
        "RUN apt-get update \\",
        "    && apt-get install -y --no-install-recommends git \\",
        "    && rm -rf /var/lib/apt/lists/* \\",
        f"    && pip install --no-cache-dir pip=={settings.harbor_pip_pin} setuptools=={settings.harbor_setuptools_pin} wheel=={settings.harbor_wheel_pin} \\",
        f"    && pip install --no-cache-dir pytest=={settings.harbor_pytest_pin} flit-core=={settings.harbor_flit_core_pin} packaging=={settings.harbor_packaging_pin}",
        "",
        f"RUN groupadd -g {gid} {user} \\",
        f"    && useradd -u {uid} -g {gid} -m -d /home/{user} -s /bin/sh {user} \\",
        "    && mkdir -p /workspace \\",
        f"    && chown -R {uid}:{gid} /workspace",
        "",
        "WORKDIR /workspace",
        f"COPY --chown={uid}:{gid} repo /workspace",
        "RUN pip install --no-cache-dir --no-build-isolation --no-deps --no-index -e . \\",
        f"    && chown -R {uid}:{gid} /workspace",
        "",
        f"USER {user}",
        "",
    ]
    return "\n".join(lines)


def check_visibility_separation(task_dir: Path) -> list[str]:
    """Ensure agent-visible files do not embed hidden solution/verifier artifacts or markers."""
    errors: list[str] = []
    instr_path = task_dir / "instruction.md"
    if not instr_path.is_file() or not instr_path.read_text(encoding="utf-8").strip():
        errors.append("instruction.md missing or empty.")
    else:
        instr_low = instr_path.read_text(encoding="utf-8").lower()
        for marker in (
            "/solution/solve.sh",
            "/tests/test.sh",
            "fail_to_pass.json",
            "pass_to_pass.json",
            "reference.patch",
            "verifier_details.json",
            "/logs/verifier",
            "diff --git",
        ):
            if marker in instr_low:
                errors.append(f"instruction.md leaks hidden marker '{marker}'.")

    env_dir = task_dir / "environment"
    dockerfile = env_dir / "Dockerfile"
    if not dockerfile.is_file():
        errors.append("environment/Dockerfile missing.")
    else:
        df_bytes = dockerfile.read_bytes()
        df_text = df_bytes.decode("utf-8", errors="replace")
        if b"\r" in df_bytes:
            errors.append("environment/Dockerfile must use LF line endings.")
        for leak in ("solution/solve.sh", "tests/test.sh", "reference.patch", "fail_to_pass.json"):
            if leak in df_text:
                errors.append(f"environment/Dockerfile leaks '{leak}'.")

    env_repo = env_dir / "repo"
    if not env_repo.is_dir():
        errors.append("environment/repo directory missing.")
    elif (env_repo / ".git").exists():
        errors.append("environment/repo must not expose .git history to evaluated agent.")

    return errors


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _create_deterministic_targz(
    source_dir: Path,
    *,
    max_archive_bytes: int = 128 * 1024 * 1024,
) -> tuple[bytes, dict[str, Any]]:
    """Build deterministic gzip tarball (mtime=0 in gzip & tar headers) + sorted SHA-256 manifest."""
    buf = io.BytesIO()
    file_entries: list[dict[str, Any]] = []
    files = sorted(
        (p for p in source_dir.rglob("*") if p.is_file() or p.is_symlink()),
        key=lambda p: p.relative_to(source_dir).as_posix(),
    )
    total_raw = 0
    with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=6, mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w") as tf:
            for path in files:
                if path.is_symlink():
                    raise HarborPackagingError(
                        f"Symlink entry '{path.relative_to(source_dir).as_posix()}' is prohibited inside Harbor package."
                    )
                rel = path.relative_to(source_dir).as_posix()
                raw = path.read_bytes()
                total_raw += len(raw)
                if total_raw > max_archive_bytes:
                    raise HarborPackagingError(
                        f"Task package raw content exceeds max archive bound ({max_archive_bytes} bytes)."
                    )
                info = tarfile.TarInfo(name=rel)
                info.size = len(raw)
                info.mtime = 0
                info.uid = 0
                info.gid = 0
                info.uname = "root"
                info.gname = "root"
                info.mode = 0o755 if rel in {"solution/solve.sh", "tests/test.sh"} else 0o644
                tf.addfile(info, io.BytesIO(raw))
                file_entries.append(
                    {
                        "path": rel,
                        "size_bytes": len(raw),
                        "sha256": _sha256_bytes(raw),
                        "mode": oct(info.mode),
                    }
                )
    archive_bytes = buf.getvalue()
    if len(archive_bytes) > max_archive_bytes:
        raise HarborPackagingError(
            f"Compressed archive size {len(archive_bytes)} exceeds max archive bound ({max_archive_bytes} bytes)."
        )
    manifest = {
        "file_count": len(file_entries),
        "archive_sha256": _sha256_bytes(archive_bytes),
        "files": file_entries,
    }
    return archive_bytes, manifest


class HarborPackager:
    """Assembles, validates with Harbor 0.25.x CLI + SDK, and atomically exports Harbor task bundles."""

    def __init__(self, *, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()
        self.path_manager = PathManager.from_settings(self.settings)

    def _next_task_version(self, db: Session, job_id: str, task_slug: str) -> int:
        max_ver = db.scalar(
            select(func.coalesce(func.max(HarborTask.task_version), 0)).where(
                HarborTask.job_id == job_id,
                HarborTask.task_slug == task_slug,
            )
        )
        return int(max_ver or 0) + 1

    def _verify_clean_baseline_checkout(self, repo_path: Path, base_commit: str) -> None:
        if not repo_path.is_dir() or not (repo_path / ".git").exists():
            raise HarborPackagingError(f"Baseline repository path '{repo_path}' is missing or not a git checkout.")
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        head_proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            shell=False,
            check=False,
        )
        actual_head = head_proc.stdout.strip()
        if head_proc.returncode != 0 or actual_head != base_commit:
            raise HarborPackagingError(
                f"Baseline repository HEAD mismatch: expected '{base_commit}', found '{actual_head}'."
            )
        status_proc = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=str(repo_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            shell=False,
            check=False,
        )
        if status_proc.returncode != 0 or status_proc.stdout.strip():
            raise HarborPackagingError(
                f"Baseline repository '{repo_path}' is dirty or has untracked files: {status_proc.stdout.strip()[:400]}"
            )
        repo_resolved = repo_path.resolve(strict=True)
        for root_str, dirnames, filenames in os.walk(repo_resolved, followlinks=False):
            dirnames[:] = [d for d in dirnames if d != ".git"]
            root_path = Path(root_str)
            for name in [*dirnames, *filenames]:
                entry = root_path / name
                if entry.is_symlink():
                    raise HarborPackagingError(
                        f"Symlink '{entry.relative_to(repo_resolved).as_posix()}' in baseline checkout is prohibited."
                    )

    def run_harbor_lint(self, task_dir: Path) -> HarborLintOutcome:
        sdk_version = str(getattr(_harbor_sdk, "__version__", "unknown"))
        sdk_valid = HarborSDKTask.is_valid_dir(task_dir, disable_verification=False)

        cli = self.settings.harbor_cli_executable
        ver_proc = subprocess.run(
            [cli, "--version"],
            capture_output=True,
            text=True,
            timeout=self.settings.harbor_lint_timeout_sec,
            shell=False,
            check=False,
        )
        harbor_version = (ver_proc.stdout or ver_proc.stderr).strip() or "unknown"
        if ver_proc.returncode != 0 or not harbor_version.startswith("0.25.") or not sdk_version.startswith("0.25."):
            return HarborLintOutcome(
                harbor_version=harbor_version,
                sdk_valid=sdk_valid,
                lint_passed=False,
                exit_code=ver_proc.returncode,
                findings=[
                    {
                        "rule": "incompatible-harbor-version",
                        "message": f"Expected Harbor 0.25.x, got CLI={harbor_version!r}, SDK={sdk_version!r}",
                    }
                ],
                raw_output=harbor_version,
            )

        lint_proc = subprocess.run(
            [cli, "lint", "--json", str(task_dir)],
            capture_output=True,
            text=True,
            timeout=self.settings.harbor_lint_timeout_sec,
            shell=False,
            check=False,
        )
        raw_out = (lint_proc.stdout or lint_proc.stderr or "").strip()
        findings: list[dict[str, Any]] = []
        if not raw_out:
            findings = [{"rule": "lint-empty-output", "message": "harbor lint --json emitted empty output."}]
        else:
            try:
                parsed = json.loads(raw_out)
                if isinstance(parsed, list):
                    findings = parsed
                elif isinstance(parsed, dict):
                    findings = list(parsed.get("findings") or [])
                else:
                    findings = [{"rule": "lint-parse-error", "message": f"Unexpected JSON type: {type(parsed).__name__}"}]
            except json.JSONDecodeError:
                findings = [{"rule": "lint-parse-error", "message": raw_out}]

        lint_passed = sdk_valid and lint_proc.returncode == 0 and len(findings) == 0
        return HarborLintOutcome(
            harbor_version=harbor_version,
            sdk_valid=sdk_valid,
            lint_passed=lint_passed,
            exit_code=lint_proc.returncode,
            findings=findings,
            raw_output=raw_out,
        )

    def package_task(
        self,
        *,
        db: Session,
        job_id: str,
        project_id: str,
        owner_id: str,
        task_slug: str,
        repo_path: Path,
        repo_slug: str,
        license_spdx: str,
        base_commit: str,
        candidate: FeatureCandidate,
        spec: FeatureSpecification,
        patch: ReferencePatch,
        test_suite: TestSuite,
        output_parent_dir: Optional[Path] = None,
    ) -> HarborTask:
        if spec.lint_status != "passed" or not spec.immutable_locked:
            raise HarborPackagingError(f"Spec '{spec.id}' is not passed & locked.")
        if patch.verification_status != "passed" or not patch.patch_artifact_id or not patch.solve_sh_artifact_id:
            raise HarborPackagingError(f"ReferencePatch '{patch.id}' is not verified.")
        if test_suite.differential_status != "passed" or not test_suite.test_files_artifact_id or not test_suite.test_sh_artifact_id:
            raise HarborPackagingError(f"TestSuite '{test_suite.id}' has not passed differential validation.")

        store = ArtifactStore.from_settings(self.settings)
        _, instr_bytes = store.retrieve_bytes(db, str(spec.instruction_md_artifact_id), actor_user_id=owner_id, is_admin=True)
        _, patch_bytes = store.retrieve_bytes(db, str(patch.patch_artifact_id), actor_user_id=owner_id, is_admin=True)
        _, solve_bytes = store.retrieve_bytes(db, str(patch.solve_sh_artifact_id), actor_user_id=owner_id, is_admin=True)
        _, tests_bundle_bytes = store.retrieve_bytes(db, str(test_suite.test_files_artifact_id), actor_user_id=owner_id, is_admin=True)
        _, test_sh_bytes = store.retrieve_bytes(db, str(test_suite.test_sh_artifact_id), actor_user_id=owner_id, is_admin=True)

        tests_bundle = json.loads(tests_bundle_bytes.decode("utf-8"))
        test_files: dict[str, str] = dict(tests_bundle.get("test_files") or {})
        if not test_files:
            raise HarborPackagingError(f"TestSuite '{test_suite.id}' contains no generated test files.")

        self._verify_clean_baseline_checkout(repo_path, base_commit)

        target_parent = (output_parent_dir or (self.settings.harbor_output_root / job_id)).resolve(strict=False)
        target_parent.mkdir(parents=True, exist_ok=True)
        task_version = self._next_task_version(db, job_id, task_slug)
        staging_dir = target_parent / f".staging_{task_slug}_v{task_version}_{uuid.uuid4().hex[:8]}"
        final_dir = target_parent / f"{task_slug}_v{task_version}"

        try:
            staging_dir.mkdir(parents=True, exist_ok=False)
            (staging_dir / "environment").mkdir(parents=True, exist_ok=True)
            (staging_dir / "solution").mkdir(parents=True, exist_ok=True)
            (staging_dir / "tests").mkdir(parents=True, exist_ok=True)

            # 1. instruction.md
            instr_text = instr_bytes.decode("utf-8").replace("\r\n", "\n")
            if not instr_text.endswith("\n"):
                instr_text += "\n"
            (staging_dir / "instruction.md").write_text(instr_text, encoding="utf-8", newline="\n")

            # 2. task.toml
            toml_text = build_task_toml(
                task_slug=task_slug,
                title=candidate.title,
                repo_slug=repo_slug,
                base_commit=base_commit,
                license_spdx=license_spdx,
                subsystem=candidate.target_subsystem,
                settings=self.settings,
            )
            (staging_dir / "task.toml").write_text(toml_text, encoding="utf-8", newline="\n")

            # 3. environment/Dockerfile + clean offline repo/ without .git or generated tests
            df_text = build_environment_dockerfile(
                repo_slug=repo_slug,
                base_commit=base_commit,
                settings=self.settings,
            )
            (staging_dir / "environment" / "Dockerfile").write_text(df_text, encoding="utf-8", newline="\n")
            shutil.copytree(
                repo_path,
                staging_dir / "environment" / "repo",
                symlinks=True,
                ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"),
            )

            # 4. solution/reference.patch + solution/solve.sh (LF + 0o755)
            norm_patch = patch_bytes.decode("utf-8").replace("\r\n", "\n")
            norm_solve = solve_bytes.decode("utf-8").replace("\r\n", "\n")
            (staging_dir / "solution" / "reference.patch").write_text(norm_patch, encoding="utf-8", newline="\n")
            solve_path = staging_dir / "solution" / "solve.sh"
            solve_path.write_text(norm_solve, encoding="utf-8", newline="\n")
            os.chmod(solve_path, 0o700)

            # 5. tests/test.sh + fail_to_pass.json + pass_to_pass.json + generated test_*.py (excluding feature tests from environment/repo!)
            test_sh_path = staging_dir / "tests" / "test.sh"
            test_sh_path.write_text(test_sh_bytes.decode("utf-8").replace("\r\n", "\n"), encoding="utf-8", newline="\n")
            os.chmod(test_sh_path, 0o700)

            (staging_dir / "tests" / "fail_to_pass.json").write_text(
                json.dumps(list(test_suite.fail_to_pass_json or []), indent=2) + "\n",
                encoding="utf-8",
                newline="\n",
            )
            (staging_dir / "tests" / "pass_to_pass.json").write_text(
                json.dumps(list(test_suite.pass_to_pass_json or []), indent=2) + "\n",
                encoding="utf-8",
                newline="\n",
            )
            seen_test_names: set[str] = set()
            for rel_test, code in test_files.items():
                fname = Path(rel_test.replace("\\", "/")).name
                if fname in seen_test_names:
                    raise HarborPackagingError(
                        f"Duplicate generated test filename collision '{fname}' in suite '{test_suite.id}'."
                    )
                seen_test_names.add(fname)
                existing_baseline_test = staging_dir / "environment" / "repo" / "tests" / fname
                if existing_baseline_test.exists():
                    raise HarborPackagingError(
                        f"Generated test '{fname}' collides with existing baseline test at tests/{fname}."
                    )
                (staging_dir / "tests" / fname).write_text(
                    code.replace("\r\n", "\n"),
                    encoding="utf-8",
                    newline="\n",
                )

            # 6. Visibility check + Harbor SDK + Harbor CLI lint
            vis_errors = check_visibility_separation(staging_dir)
            if vis_errors:
                raise HarborPackagingError(
                    f"Visibility check failed for '{task_slug}': {'; '.join(vis_errors)}"
                )

            lint_outcome = self.run_harbor_lint(staging_dir)

            # 7. Deterministic archive & SHA-256 manifest
            archive_bytes, manifest = _create_deterministic_targz(staging_dir)
            pkg_sha = manifest["archive_sha256"]

            # Atomically move staging -> final_dir ONLY if lint passes (or preserve failed task record)
            if not lint_outcome.lint_passed:
                TaskRepository.create_harbor_task(
                    db,
                    job_id=job_id,
                    task_slug=task_slug,
                    base_commit=base_commit,
                    candidate_id=str(candidate.id),
                    test_suite_id=str(test_suite.id),
                    task_version=self._next_task_version(db, job_id, task_slug),
                    harbor_schema_version=self.settings.harbor_schema_version,
                    harbor_version=lint_outcome.harbor_version,
                    package_dir=None,
                    status="lint_failed",
                    lint_passed=False,
                    lint_report_json={
                        "sdk_valid": lint_outcome.sdk_valid,
                        "exit_code": lint_outcome.exit_code,
                        "findings": lint_outcome.findings,
                        "raw_output": lint_outcome.raw_output,
                    },
                    manifest_json=manifest,
                    package_checksum_sha256=pkg_sha,
                )
                db.commit()
                raise HarborPackagingError(
                    f"Harbor lint failed for '{task_slug}' (sdk_valid={lint_outcome.sdk_valid}, "
                    f"exit={lint_outcome.exit_code}): {lint_outcome.findings}"
                )

            if final_dir.exists():
                raise HarborPackagingError(
                    f"Immutable package version directory '{final_dir}' already exists; refusing to overwrite."
                )
            os.replace(staging_dir, final_dir)

            try:
                pkg_art = store.store_bytes(
                    db,
                    owner_id=owner_id,
                    artifact_type="harbor_package",
                    logical_name=f"{task_slug}_v{task_version}.tar.gz",
                    data=archive_bytes,
                    media_type="application/gzip",
                    project_id=project_id,
                    job_id=job_id,
                )
                for _ in range(5):
                    try:
                        with db.begin_nested():
                            return TaskRepository.create_harbor_task(
                                db,
                                job_id=job_id,
                                task_slug=task_slug,
                                base_commit=base_commit,
                                candidate_id=str(candidate.id),
                                test_suite_id=str(test_suite.id),
                                task_version=task_version,
                                harbor_schema_version=self.settings.harbor_schema_version,
                                harbor_version=lint_outcome.harbor_version,
                                package_dir=str(final_dir),
                                status="packaged",
                                lint_passed=True,
                                lint_report_json={
                                    "sdk_valid": lint_outcome.sdk_valid,
                                    "exit_code": lint_outcome.exit_code,
                                    "findings": lint_outcome.findings,
                                },
                                manifest_json=manifest,
                                package_checksum_sha256=pkg_sha,
                                package_artifact_id=str(pkg_art.id),
                            )
                    except IntegrityError:
                        task_version = self._next_task_version(db, job_id, task_slug)
                        new_final = target_parent / f"{task_slug}_v{task_version}"
                        os.replace(final_dir, new_final)
                        final_dir = new_final
                raise HarborPackagingError(
                    f"Failed to allocate unique HarborTask version for '{task_slug}' after concurrent retries."
                )
            except Exception:
                shutil.rmtree(final_dir, ignore_errors=True)
                raise
        finally:
            if staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)

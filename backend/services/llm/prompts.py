"""Versioned external prompt template registry loaded from YAML/JSON files."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import yaml

from services.llm.errors import LLMConfigurationError
from services.llm.security import UNTRUSTED_SYSTEM_PREAMBLE


@dataclass(frozen=True)
class PromptTemplate:
    prompt_id: str
    version: str
    description: str
    system_prompt: str
    user_template: str
    sha256: str
    source_path: Path

    def render(
        self,
        *,
        variables: Optional[dict[str, Any]] = None,
        enforce_untrusted_preamble: bool = True,
    ) -> tuple[str, str]:
        vals = dict(variables or {})
        try:
            sys_text = self.system_prompt.format(**vals).strip()
            user_text = self.user_template.format(**vals).strip()
        except KeyError as exc:
            raise LLMConfigurationError(
                f"Missing template variable {exc} for prompt '{self.prompt_id}' v{self.version}."
            ) from exc

        if enforce_untrusted_preamble and "UNTRUSTED DATA POLICY" not in sys_text:
            sys_text = f"{sys_text}\n\n{UNTRUSTED_SYSTEM_PREAMBLE}".strip()
        return sys_text, user_text


class PromptRegistry:
    """Loads versioned prompt definitions from disk without embedding prompt text in services."""

    def __init__(self, prompts_dir: Path) -> None:
        self.prompts_dir = Path(prompts_dir)

    def load(self, prompt_id: str, version: Optional[str] = None) -> PromptTemplate:
        if not self.prompts_dir.is_dir():
            raise LLMConfigurationError(
                f"Prompts directory does not exist: {self.prompts_dir}"
            )
        candidates: list[PromptTemplate] = []
        for path in sorted(self.prompts_dir.glob("*.yaml")):
            raw = path.read_text(encoding="utf-8")
            data = yaml.safe_load(raw) or {}
            if data.get("prompt_id") != prompt_id:
                continue
            ver = str(data.get("version") or "1.0.0")
            if version is not None and ver != version:
                continue
            candidates.append(
                PromptTemplate(
                    prompt_id=prompt_id,
                    version=ver,
                    description=str(data.get("description") or ""),
                    system_prompt=str(data.get("system_prompt") or ""),
                    user_template=str(data.get("user_template") or ""),
                    sha256=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
                    source_path=path,
                )
            )
        if not candidates:
            raise LLMConfigurationError(
                f"Prompt '{prompt_id}' (version={version or 'latest'}) not found in {self.prompts_dir}."
            )
        candidates.sort(key=lambda t: t.version, reverse=True)
        return candidates[0]

    def list_templates(self) -> list[PromptTemplate]:
        if not self.prompts_dir.is_dir():
            return []
        templates: list[PromptTemplate] = []
        for path in sorted(self.prompts_dir.glob("*.yaml")):
            raw = path.read_text(encoding="utf-8")
            data = yaml.safe_load(raw) or {}
            if "prompt_id" not in data:
                continue
            templates.append(
                PromptTemplate(
                    prompt_id=str(data["prompt_id"]),
                    version=str(data.get("version") or "1.0.0"),
                    description=str(data.get("description") or ""),
                    system_prompt=str(data.get("system_prompt") or ""),
                    user_template=str(data.get("user_template") or ""),
                    sha256=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
                    source_path=path,
                )
            )
        return templates

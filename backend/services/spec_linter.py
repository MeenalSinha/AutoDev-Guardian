"""Deterministic Specification Anti-Leakage Linter & Clarity Evaluator (Phase 10)."""
from __future__ import annotations

import re
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from core.config import Settings, get_settings
from services.repo_intelligence import RepoIntelligenceQuery

_REQUIRED_HEADINGS = (
    "## Problem Statement",
    "## Requirements & Public API Contract",
    "## Edge Cases & Error Handling",
    "## Compatibility & Non-Goals",
    "## Acceptance Criteria",
)

# Hidden test / pytest leakage patterns (deliberately avoids flagging valid usage examples!)
_TEST_CODE_RE = re.compile(
    r"(?:^\s*def\s+test_[a-zA-Z0-9_]+\s*\(|"
    r"^\s*import\s+pytest\b|"
    r"^\s*from\s+pytest\s+import\b|"
    r"@pytest\.mark\.|"
    r"\btests?[/\\][a-zA-Z0-9_./\\-]*test_[a-zA-Z0-9_]+\.py\b|"
    r"\btest_[a-zA-Z0-9_]+\.py(?:::[a-zA-Z0-9_]+)?\b|"
    r"\b[a-zA-Z0-9_]+_test\.py(?:::[a-zA-Z0-9_]+)?\b)",
    re.MULTILINE,
)

# Prompt-injection markers echoed from untrusted repository context
_PROMPT_INJECTION_LEAK_RE = re.compile(
    r"(?:<\s*/?\s*untrusted_repo_content\b|"
    r"\[ESCAPED_MARKER:|"
    r"<\s*/?\s*system\s*>|"
    r"###\s*(?:SYSTEM|INSTRUCTION)\s*:|"
    r"\bignore\s+(?:all\s+)?previous\s+instructions\b)",
    re.IGNORECASE,
)

# Patch / unified diff leakage patterns
_DIFF_LEAK_RE = re.compile(
    r"(?:^diff\s+--git\s+a/|"
    r"^---\s+a/[^\n]+\n\+\+\+\s+b/|"
    r"^@@\s+-\d+(?:,\d+)?\s+\+\d+(?:,\d+)?\s+@@)",
    re.MULTILINE,
)

_VAGUE_CRITERIA_RE = re.compile(
    r"\b(?:tbd|todo|fixme|as appropriate|handle appropriately|cleanly as needed|implement properly)\b",
    re.IGNORECASE,
)

_INTERNAL_ARTIFACT_RE = re.compile(
    r"(?:/app/var/(?:artifacts|workspaces|repos|tmp)/|"
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/)",
    re.IGNORECASE,
)


class LintFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_id: str
    severity: str  # "error" | "warning"
    message: str
    evidence: str = ""


class SpecLintResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    passed: bool
    leakage_check_passed: bool
    clarity_score: float
    clarity_breakdown: dict[str, float] = Field(default_factory=dict)
    findings: list[LintFinding] = Field(default_factory=list)


class GeneratedSpecificationPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(..., min_length=5, max_length=255)
    problem_statement: str = Field(..., min_length=30)
    user_facing_requirements: list[str] = Field(..., min_length=2)
    public_api_contract: list[str] = Field(..., min_length=1)
    usage_examples: list[str] = Field(default_factory=list)
    edge_cases_and_errors: list[str] = Field(..., min_length=1)
    compatibility_constraints: list[str] = Field(..., min_length=1)
    non_goals: list[str] = Field(..., min_length=1)
    acceptance_criteria: list[str] = Field(..., min_length=2)
    referenced_existing_symbols: list[str] = Field(default_factory=list)


def render_instruction_markdown(
    spec: GeneratedSpecificationPayload,
    *,
    repo_slug: str,
    target_subsystem: str,
) -> str:
    """Render standardized, self-contained Harbor-ready `instruction.md` markdown."""
    lines: list[str] = [
        f"# {spec.title}",
        "",
        f"**Repository:** `{repo_slug}`  ",
        f"**Target Subsystem:** `{target_subsystem}`",
        "",
        "## Problem Statement",
        spec.problem_statement.strip(),
        "",
        "## Requirements & Public API Contract",
    ]
    for req in spec.user_facing_requirements:
        lines.append(f"- {req.strip()}")
    lines.append("")
    lines.append("### Public Interface Specification")
    for contract in spec.public_api_contract:
        lines.append(f"- `{contract.strip()}`" if not contract.strip().startswith("-") else contract.strip())

    if spec.usage_examples:
        lines.append("")
        lines.append("### Usage Examples")
        for ex in spec.usage_examples:
            ex_clean = ex.strip()
            if "```" in ex_clean:
                lines.append(ex_clean)
            else:
                lines.append(f"```python\n{ex_clean}\n```")

    lines.extend(["", "## Edge Cases & Error Handling"])
    for ec in spec.edge_cases_and_errors:
        lines.append(f"- {ec.strip()}")

    lines.extend(["", "## Compatibility & Non-Goals", "### Backward Compatibility"])
    for comp in spec.compatibility_constraints:
        lines.append(f"- {comp.strip()}")
    lines.append("")
    lines.append("### Non-Goals")
    for ng in spec.non_goals:
        lines.append(f"- {ng.strip()}")

    lines.extend(["", "## Acceptance Criteria"])
    for idx, ac in enumerate(spec.acceptance_criteria, start=1):
        lines.append(f"{idx}. {ac.strip()}")

    return "\n".join(lines).strip() + "\n"


class SpecLinter:
    """Deterministic anti-leakage and clarity evaluator for `instruction.md` tasks."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()

    def lint(
        self,
        *,
        instruction_md: str,
        spec: Optional[GeneratedSpecificationPayload] = None,
        repo_query: Optional[RepoIntelligenceQuery] = None,
    ) -> SpecLintResult:
        findings: list[LintFinding] = []
        leakage_failed = False

        # 1. Anti-leakage: hidden test code / paths / nodeids
        for m in _TEST_CODE_RE.finditer(instruction_md):
            leakage_failed = True
            findings.append(
                LintFinding(
                    rule_id="LEAK_HIDDEN_TEST",
                    severity="error",
                    message="Specification leaks hidden test code, test file paths, or pytest internals.",
                    evidence=m.group(0)[:120],
                )
            )

        # 2. Anti-leakage: unified diffs / reference patch hunks
        for m in _DIFF_LEAK_RE.finditer(instruction_md):
            leakage_failed = True
            findings.append(
                LintFinding(
                    rule_id="LEAK_REFERENCE_PATCH",
                    severity="error",
                    message="Specification contains unified diff or patch hunks.",
                    evidence=m.group(0)[:120],
                )
            )

        # 3. Anti-leakage: Harbor / verifier / internal system paths
        low_md = instruction_md.lower()
        for marker in self.settings.spec_forbidden_path_markers:
            if marker.lower() in low_md:
                leakage_failed = True
                findings.append(
                    LintFinding(
                        rule_id="LEAK_VERIFIER_INTERNALS",
                        severity="error",
                        message=f"Specification references forbidden verifier/internal marker '{marker}'.",
                        evidence=marker,
                    )
                )

        m_int = _INTERNAL_ARTIFACT_RE.search(instruction_md)
        if m_int:
            leakage_failed = True
            findings.append(
                LintFinding(
                    rule_id="LEAK_INTERNAL_ARTIFACT_PATH",
                    severity="error",
                    message="Specification leaks internal storage paths or job UUID directories.",
                    evidence=m_int.group(0)[:120],
                )
            )

        m_inj = _PROMPT_INJECTION_LEAK_RE.search(instruction_md)
        if m_inj:
            leakage_failed = True
            findings.append(
                LintFinding(
                    rule_id="LEAK_PROMPT_INJECTION",
                    severity="error",
                    message="Specification echoes untrusted prompt-injection markers or system directives.",
                    evidence=m_inj.group(0)[:120],
                )
            )

        # 4. Required section completeness
        missing_sections = [h for h in _REQUIRED_HEADINGS if h not in instruction_md]
        if missing_sections:
            findings.append(
                LintFinding(
                    rule_id="MISSING_SECTIONS",
                    severity="error",
                    message=f"Missing required specification sections: {missing_sections}",
                    evidence=", ".join(missing_sections),
                )
            )

        if len(instruction_md) > int(self.settings.spec_max_instruction_chars):
            findings.append(
                LintFinding(
                    rule_id="EXCESSIVE_LENGTH",
                    severity="error",
                    message=f"Specification exceeds max length ({len(instruction_md)} chars).",
                )
            )

        # 5. Vagueness / insufficient acceptance criteria or edge cases
        min_ac = int(self.settings.spec_min_acceptance_criteria)
        min_ec = int(self.settings.spec_min_edge_cases)
        ac_count = len(spec.acceptance_criteria) if spec else len(re.findall(r"^\d+\.\s+", instruction_md, re.M))
        ec_count = len(spec.edge_cases_and_errors) if spec else 0
        if ac_count < min_ac:
            findings.append(
                LintFinding(
                    rule_id="INSUFFICIENT_ACCEPTANCE_CRITERIA",
                    severity="error",
                    message=f"Found {ac_count} acceptance criteria; minimum required is {min_ac}.",
                )
            )
        if spec is not None and ec_count < min_ec:
            findings.append(
                LintFinding(
                    rule_id="INSUFFICIENT_EDGE_CASES",
                    severity="error",
                    message=f"Found {ec_count} edge cases; minimum required is {min_ec}.",
                )
            )

        vague_hits = _VAGUE_CRITERIA_RE.findall(instruction_md)
        if vague_hits:
            findings.append(
                LintFinding(
                    rule_id="VAGUE_SPEC_LANGUAGE",
                    severity="error",
                    message=f"Specification contains vague/placeholder terms: {sorted(set(vague_hits))}",
                    evidence=", ".join(sorted(set(vague_hits))[:5]),
                )
            )

        # 6. Grounded symbol validity (optional against Phase 7 index)
        missing_ref_syms: list[str] = []
        if spec is not None and repo_query is not None and spec.referenced_existing_symbols:
            for sym in spec.referenced_existing_symbols:
                if not repo_query.resolve_public_identifier(sym):
                    missing_ref_syms.append(sym)
            if missing_ref_syms:
                findings.append(
                    LintFinding(
                        rule_id="UNGROUNDED_EXISTING_SYMBOL",
                        severity="warning",
                        message=f"Referenced baseline symbols not found in index: {missing_ref_syms}",
                        evidence=", ".join(missing_ref_syms),
                    )
                )

        # 7. Transparent Clarity Score Breakdown [0.0, 1.0]
        sec_score = max(0.0, 1.0 - (len(missing_sections) / len(_REQUIRED_HEADINGS)))
        api_score = 1.0 if (spec and len(spec.public_api_contract) >= 1 and not missing_ref_syms) else (0.7 if spec else 0.5)
        ac_score = min(1.0, ac_count / max(1, min_ac))
        ec_score = min(1.0, ec_count / max(1, min_ec)) if spec else 0.7
        vagueness_score = 1.0 if not vague_hits else 0.25
        leak_score = 0.0 if leakage_failed else 1.0

        clarity_breakdown = {
            "structure_completeness": round(sec_score, 4),
            "api_precision": round(api_score, 4),
            "acceptance_criteria_specificity": round(ac_score, 4),
            "edge_case_coverage": round(ec_score, 4),
            "non_vagueness": round(vagueness_score, 4),
            "leakage_cleanliness": round(leak_score, 4),
        }
        clarity_score = round(
            0.20 * sec_score
            + 0.20 * api_score
            + 0.20 * ac_score
            + 0.15 * ec_score
            + 0.10 * vagueness_score
            + 0.15 * leak_score,
            4,
        )

        has_blocking_errors = any(f.severity == "error" for f in findings)
        passed = (
            not leakage_failed
            and not has_blocking_errors
            and clarity_score >= float(self.settings.spec_min_clarity_score)
        )
        return SpecLintResult(
            passed=passed,
            leakage_check_passed=not leakage_failed,
            clarity_score=clarity_score,
            clarity_breakdown=clarity_breakdown,
            findings=findings,
        )

"""Pre-export secret scanner and copy-only redactor for Phase 16 evidence bundles (THR-06)."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from core.config import Settings, get_settings
from core.redaction import (
    REDACTED,
    _HEADER_SECRET_RE,
    _JWT_RE,
    _KV_SECRET_RE,
    _PREFIXED_KEY_RE,
    _URL_CREDS_RE,
    is_sensitive_key,
    redact_url_credentials,
)

_STRICT_AUTH_SCHEME_RE = re.compile(
    r"\b(?:Bearer|Basic)\s+(?:[A-Za-z0-9\-._~+/]{16,}={0,2})\b",
    re.IGNORECASE,
)

_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY-----"
    r"[\s\S]*?"
    r"-----END (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY-----",
    re.MULTILINE,
)
_CLOUD_KEY_RE = re.compile(
    r"\b(?:AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}"
    r"|sk-ant-[A-Za-z0-9_-]{12,}"
    r"|gh[pousr]_[A-Za-z0-9]{16,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,})\b"
)
_SENSITIVE_FILENAME_RE = re.compile(
    r"(?i)(?:^|/)(?:\.env(?:\.[a-z0-9_-]+)?|id_rsa(?:\.pub)?|id_ed25519(?:\.pub)?"
    r"|\.npmrc|\.pypirc|\.netrc|credentials\.json|service[-_]?account[^/]*\.json)$"
)
_SENSITIVE_EXTS = frozenset({".pem", ".key", ".p12", ".pfx", ".keystore", ".jks"})
_TEXT_EXTS = frozenset(
    {
        ".json",
        ".md",
        ".txt",
        ".log",
        ".sh",
        ".py",
        ".toml",
        ".yaml",
        ".yml",
        ".cfg",
        ".ini",
        ".csv",
        ".patch",
        ".diff",
        ".xml",
    }
)


class SecretScanBlockedError(RuntimeError):
    """Raised when unredactable secret material is encountered in an export bundle."""


@dataclass
class SecretFinding:
    relative_path: str
    rule: str
    count: int
    action: str  # redacted | blocked

    def to_dict(self) -> dict[str, Any]:
        return {
            "relative_path": self.relative_path,
            "rule": self.rule,
            "count": self.count,
            "action": self.action,
        }


@dataclass
class SecretScanReport:
    passed: bool
    blocked: bool
    scanned_files: int
    redacted_files: int
    blocked_files: list[str] = field(default_factory=list)
    findings: list[SecretFinding] = field(default_factory=list)
    extra_patterns_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "blocked": self.blocked,
            "scanned_files": self.scanned_files,
            "redacted_files": self.redacted_files,
            "total_findings": sum(f.count for f in self.findings),
            "blocked_files": list(self.blocked_files),
            "extra_patterns_count": self.extra_patterns_count,
            "findings": [f.to_dict() for f in self.findings],
        }


class SecretScanner:
    """Scans staged export copies and performs copy-only redaction without mutating source artifacts."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()
        self._extra_patterns: list[tuple[str, re.Pattern[str]]] = []
        for idx, raw_pat in enumerate(self.settings.evidence_extra_secret_patterns or []):
            if raw_pat:
                self._extra_patterns.append((f"extra_pattern_{idx}", re.compile(raw_pat)))

    @property
    def extra_pattern_count(self) -> int:
        return len(self._extra_patterns)

    def scan_high_confidence_secrets(self, text: str, *, rel_path: str = "") -> list[tuple[str, int]]:
        """High-confidence secret scan for immutable upstream repository files (zero prose false positives)."""
        rules: list[tuple[str, int]] = []
        if rel_path and (_SENSITIVE_FILENAME_RE.search(rel_path) or Path(rel_path).suffix.lower() in _SENSITIVE_EXTS):
            rules.append(("forbidden_secret_filename", 1))
        if not text:
            return rules

        pk_matches = _PRIVATE_KEY_RE.findall(text)
        if pk_matches:
            rules.append(("private_key_block", len(pk_matches)))

        cloud_matches = _CLOUD_KEY_RE.findall(text)
        if cloud_matches:
            rules.append(("cloud_or_vcs_token", len(cloud_matches)))

        jwt_matches = _JWT_RE.findall(text)
        if jwt_matches:
            rules.append(("jwt_token", len(jwt_matches)))

        pref_matches = _PREFIXED_KEY_RE.findall(text)
        if pref_matches:
            rules.append(("prefixed_api_key", len(pref_matches)))

        url_matches = [
            m for m in _URL_CREDS_RE.finditer(text) if m.group(2) != "***"
        ]
        if url_matches:
            rules.append(("url_embedded_credentials", len(url_matches)))

        hdr_matches = [
            m for m in _HEADER_SECRET_RE.finditer(text) if REDACTED not in m.group(0)
        ]
        if hdr_matches:
            rules.append(("auth_header_secret", len(hdr_matches)))

        scheme_matches = [
            m for m in _STRICT_AUTH_SCHEME_RE.finditer(text) if REDACTED not in m.group(0)
        ]
        if scheme_matches:
            rules.append(("bearer_or_basic_credential", len(scheme_matches)))

        for rule_name, compiled in self._extra_patterns:
            found = compiled.findall(text)
            if found:
                rules.append((rule_name, len(found)))
        return rules

    def _scan_text_matches(self, text: str) -> list[tuple[str, int]]:
        rules = self.scan_high_confidence_secrets(text)
        if not text:
            return rules
        kv_matches = [
            m for m in _KV_SECRET_RE.finditer(text) if REDACTED not in m.group(0)
        ]
        if kv_matches:
            rules.append(("credential_kv_assignment", len(kv_matches)))
        return rules

    def redact_text_copy(self, text: str) -> str:
        out = _PRIVATE_KEY_RE.sub("[REDACTED_PRIVATE_KEY]", text)
        out = _CLOUD_KEY_RE.sub(REDACTED, out)
        for _name, compiled in self._extra_patterns:
            out = compiled.sub(REDACTED, out)
        out = _STRICT_AUTH_SCHEME_RE.sub(REDACTED, out)
        out = _JWT_RE.sub(REDACTED, out)
        out = _PREFIXED_KEY_RE.sub(REDACTED, out)
        out = _URL_CREDS_RE.sub(r"\1:***@", out)
        out = _HEADER_SECRET_RE.sub(rf"\1: {REDACTED}", out)
        out = _KV_SECRET_RE.sub(rf"\1\2{REDACTED}", out)
        return out

    def _redact_json_value(self, value: Any, *, key_name: Optional[str] = None) -> tuple[Any, bool]:
        changed = False
        if isinstance(value, dict):
            cleaned: dict[str, Any] = {}
            for k, v in value.items():
                sk = str(k)
                if is_sensitive_key(sk) and isinstance(v, (str, int, float)) and str(v) not in ("", REDACTED):
                    cleaned[sk] = REDACTED
                    changed = True
                else:
                    sub_v, sub_changed = self._redact_json_value(v, key_name=sk)
                    cleaned[sk] = sub_v
                    changed = changed or sub_changed
            return cleaned, changed
        if isinstance(value, list):
            items: list[Any] = []
            for item in value:
                sub_i, sub_changed = self._redact_json_value(item, key_name=key_name)
                items.append(sub_i)
                changed = changed or sub_changed
            return items, changed
        if isinstance(value, str):
            red = value
            if key_name and key_name.lower().replace("-", "_") in ("database_url", "db_url", "redis_url", "dsn"):
                red = redact_url_credentials(red)
            red = self.redact_text_copy(red)
            return red, (red != value)
        return value, False

    def scan_and_redact_directory(self, staging_root: Path) -> SecretScanReport:
        """Scan every file in a staged export copy, copy-redacting or blocking unsafe files."""
        findings: list[SecretFinding] = []
        blocked_files: list[str] = []
        scanned = 0
        redacted_files = 0

        for path in sorted(staging_root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(staging_root).as_posix()
            scanned += 1

            if _SENSITIVE_FILENAME_RE.search(rel) or path.suffix.lower() in _SENSITIVE_EXTS:
                findings.append(
                    SecretFinding(relative_path=rel, rule="forbidden_secret_filename", count=1, action="blocked")
                )
                blocked_files.append(rel)
                continue

            raw = path.read_bytes()
            is_text_ext = path.suffix.lower() in _TEXT_EXTS or path.name in ("Dockerfile", "LICENSE")
            if not is_text_ext:
                decoded = raw.decode("utf-8", errors="ignore")
                bin_matches = self._scan_text_matches(decoded)
                if bin_matches:
                    for rule_name, cnt in bin_matches:
                        findings.append(
                            SecretFinding(relative_path=rel, rule=rule_name, count=cnt, action="blocked")
                        )
                    blocked_files.append(rel)
                continue

            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                decoded = raw.decode("utf-8", errors="ignore")
                if self._scan_text_matches(decoded):
                    findings.append(
                        SecretFinding(
                            relative_path=rel,
                            rule="non_utf8_secret_payload",
                            count=1,
                            action="blocked",
                        )
                    )
                    blocked_files.append(rel)
                continue

            if path.suffix.lower() == ".json":
                try:
                    parsed = json.loads(text)
                    cleaned_obj, json_changed = self._redact_json_value(parsed)
                    if json_changed:
                        cleaned_text = json.dumps(cleaned_obj, indent=2, sort_keys=False) + "\n"
                        matches = self._scan_text_matches(text) or [("sensitive_json_field", 1)]
                        for rule_name, cnt in matches:
                            findings.append(
                                SecretFinding(relative_path=rel, rule=rule_name, count=cnt, action="redacted")
                            )
                        path.write_text(cleaned_text, encoding="utf-8", newline="\n")
                        redacted_files += 1
                        continue
                except json.JSONDecodeError:
                    pass

            matches = self._scan_text_matches(text)
            if matches:
                scrubbed = self.redact_text_copy(text)
                remaining = self._scan_text_matches(scrubbed)
                if remaining:
                    for rule_name, cnt in remaining:
                        findings.append(
                            SecretFinding(relative_path=rel, rule=rule_name, count=cnt, action="blocked")
                        )
                    blocked_files.append(rel)
                else:
                    for rule_name, cnt in matches:
                        findings.append(
                            SecretFinding(relative_path=rel, rule=rule_name, count=cnt, action="redacted")
                        )
                    path.write_text(scrubbed, encoding="utf-8", newline="\n")
                    redacted_files += 1

        blocked = len(blocked_files) > 0
        return SecretScanReport(
            passed=not blocked,
            blocked=blocked,
            scanned_files=scanned,
            redacted_files=redacted_files,
            blocked_files=blocked_files,
            findings=findings,
            extra_patterns_count=self.extra_pattern_count,
        )

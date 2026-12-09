"""
Static analysis — shared data model.

A StaticFinding is one result from a deterministic tool (ruff, Bandit, the
secret scanner, a language parser, ESLint), already mapped onto Pulse's
agent domains and categories.

Two roles:
  - signal       → shown to the owning agent as a hint; the LLM confirms or
                   rejects it and writes the explanation
  - auto_report  → certain enough to report even if the LLM misses it or fails
                   (parser syntax errors, provider-format secrets, undefined
                   names, Bandit HIGH/HIGH)
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from app.models.agent_models import Finding, Severity


@dataclass
class StaticFinding:
    tool: str             # ruff | bandit | secrets | syntax | eslint
    rule_id: str          # e.g. F821, B608, aws-access-key, invalid-syntax
    agent: str            # security | performance | code_quality
    category: str         # a category the agent is allowed to report
    severity: Severity
    confidence: float
    file: str             # repo-relative, forward slashes
    line: int
    message: str
    evidence: str = ""    # the source line
    auto_report: bool = False

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["severity"] = self.severity.value
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "StaticFinding":
        return cls(**{**d, "severity": Severity(d["severity"])})

    def to_finding(self) -> Finding:
        return Finding(
            file=self.file,
            line=self.line,
            severity=self.severity,
            category=self.category,
            title=self.message if len(self.message) <= 90 else self.message[:87] + "...",
            explanation=f"Detected by {self.tool} ({self.rule_id}): {self.message}",
            suggested_fix="",
            confidence=self.confidence,
            evidence=self.evidence,
            source="static",
            rule_id=f"{self.tool}:{self.rule_id}",
        )


@dataclass
class StaticReport:
    findings: list[StaticFinding]
    tools_run: list[str]
    tools_unavailable: list[str]
    files_scanned: list[str]
    files_skipped: list[str]   # not on disk, or disk content doesn't match the diff
    duration_seconds: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "findings": [f.to_dict() for f in self.findings],
            "tools_run": self.tools_run,
            "tools_unavailable": self.tools_unavailable,
            "files_scanned": self.files_scanned,
            "files_skipped": self.files_skipped,
            "duration_seconds": self.duration_seconds,
        }

"""
Static analysis — built-in secret scanner (no external dependency).

Two kinds of rules:
  - provider formats (AWS, GitHub, Slack, Stripe, Google, OpenAI, Anthropic,
    Groq, private keys): the format itself proves it is a credential
    → critical, auto-reported
  - generic assignments (`api_key = "..."`, `password: "..."`): reported
    automatically only when the value looks random (high entropy) and is not
    an obvious placeholder; otherwise passed to the security agent as a hint
"""

from __future__ import annotations

import math
import re
from collections import Counter

from app.models.agent_models import Severity
from app.static_analysis.models import StaticFinding

PROVIDER_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    ("aws-access-key", "AWS access key ID", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github-token", "GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b|\bgithub_pat_[A-Za-z0-9_]{60,}\b")),
    ("slack-token", "Slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("stripe-secret-key", "Stripe secret key", re.compile(r"\b(?:sk|rk)_live_[0-9A-Za-z]{20,}\b")),
    ("google-api-key", "Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("anthropic-api-key", "Anthropic API key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}")),
    ("openai-api-key", "OpenAI API key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{32,}")),
    ("groq-api-key", "Groq API key", re.compile(r"\bgsk_[A-Za-z0-9]{20,}\b")),
    ("private-key", "private key", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY-----")),
]

GENERIC_ASSIGNMENT = re.compile(
    r"""(?ix)
    \b([A-Za-z0-9_]*(?:secret|passwd|password|api_?key|apikey|token|private_?key|access_?key|client_?secret)[A-Za-z0-9_]*)
    ["']?\s*[:=]\s*
    ["']([^"'\s]{12,})["']
    """
)

PLACEHOLDER_HINTS = (
    "example", "placeholder", "changeme", "change_me", "dummy", "your_", "your-",
    "xxxx", "<", ">", "${", "{{", "process.env", "os.environ", "getenv", "redacted",
    "*****", "insert", "todo",
)

MIN_ENTROPY = 3.5


def shannon_entropy(value: str) -> float:
    if not value:
        return 0.0
    counts = Counter(value)
    n = len(value)
    return -sum(c / n * math.log2(c / n) for c in counts.values())


def _looks_like_placeholder(value: str) -> bool:
    lower = value.lower()
    return any(h in lower for h in PLACEHOLDER_HINTS) or len(set(value)) <= 3


def scan_secrets(content: str, rel_path: str) -> list[StaticFinding]:
    findings: list[StaticFinding] = []
    for line_no, line in enumerate(content.splitlines(), start=1):
        if len(line) > 2000:  # minified bundles, embedded blobs
            continue
        evidence = line.strip()
        matched_provider = False

        for rule_id, label, pattern in PROVIDER_PATTERNS:
            if pattern.search(line):
                findings.append(StaticFinding(
                    tool="secrets", rule_id=rule_id, agent="security",
                    category="hardcoded-secret", severity=Severity.CRITICAL,
                    confidence=0.95, file=rel_path, line=line_no,
                    message=f"Hardcoded {label} committed to source",
                    evidence=evidence, auto_report=True,
                ))
                matched_provider = True
                break
        if matched_provider:
            continue

        m = GENERIC_ASSIGNMENT.search(line)
        if not m:
            continue
        name, value = m.group(1), m.group(2)
        if _looks_like_placeholder(value):
            continue
        entropy = shannon_entropy(value)
        random_looking = entropy >= MIN_ENTROPY and len(value) >= 16
        findings.append(StaticFinding(
            tool="secrets", rule_id="generic-secret", agent="security",
            category="hardcoded-secret",
            severity=Severity.CRITICAL if random_looking else Severity.WARNING,
            confidence=0.85 if random_looking else 0.6,
            file=rel_path, line=line_no,
            message=f"Possible hardcoded secret assigned to `{name}`",
            evidence=evidence, auto_report=random_looking,
        ))
    return findings

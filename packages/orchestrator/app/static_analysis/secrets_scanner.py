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

# (?=...) looks for the word once per name; trying every split of a long name is very slow
GENERIC_ASSIGNMENT = re.compile(
    r"""(?ix)
    \b(?=[A-Za-z0-9_]*(?:secret|passwd|password|api_?key|apikey|token|private_?key|access_?key|client_?secret))
    ([A-Za-z0-9_]+)
    ["']?\s*[:=]\s*
    ["']([^"'\s]{12,})["']
    """
)

# Unquoted `.env` style: API_TOKEN=abc123...
ENV_ASSIGNMENT = re.compile(
    r"""(?mx)
    ^[+\s]*(?:export\s+)?
    (?=[A-Z0-9_]*(?:SECRET|PASSWD|PASSWORD|API_?KEY|APIKEY|TOKEN|PRIVATE_?KEY|ACCESS_?KEY))
    ([A-Z0-9_]+)
    \s*=\s*
    ([^\s"'#]{12,})\s*$
    """
)

PRIVATE_KEY_BLOCK = re.compile(
    r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"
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

        m = GENERIC_ASSIGNMENT.search(line) or ENV_ASSIGNMENT.search(line)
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


# ─── Redaction (before anything is sent to an LLM provider) ───

REDACTION_PREFIX = "<REDACTED_SECRET_"


def _is_redactable_generic(value: str) -> bool:
    return (
        not _looks_like_placeholder(value)
        and len(value) >= 16
        and shannon_entropy(value) >= MIN_ENTROPY
    )


def redact_secrets(text: str) -> tuple[str, dict[str, str]]:
    """
    Replace credentials in `text` with numbered placeholders.

    Returns (redacted_text, mapping placeholder -> original). The same secret
    always gets the same placeholder within one call. Covers provider key
    formats, private key blocks, and high-entropy values assigned to
    secret-named variables (quoted or .env style). Variable names are kept, so
    the security agent can still see that a secret was hardcoded.
    """
    mapping: dict[str, str] = {}
    reverse: dict[str, str] = {}

    def placeholder(original: str) -> str:
        if original not in reverse:
            token = f"{REDACTION_PREFIX}{len(reverse) + 1}>"
            reverse[original] = token
            mapping[token] = original
        return reverse[original]

    text = PRIVATE_KEY_BLOCK.sub(lambda m: placeholder(m.group(0)), text)
    for _rule, _label, pattern in PROVIDER_PATTERNS:
        if _rule == "private-key":
            continue
        text = pattern.sub(lambda m: placeholder(m.group(0)), text)

    def replace_value(m: re.Match[str]) -> str:
        value = m.group(2)
        if value.startswith(REDACTION_PREFIX) or not _is_redactable_generic(value):
            return m.group(0)
        start, end = m.span(2)
        whole = m.group(0)
        offset = m.start(0)
        return whole[: start - offset] + placeholder(value) + whole[end - offset:]

    text = GENERIC_ASSIGNMENT.sub(replace_value, text)
    text = ENV_ASSIGNMENT.sub(replace_value, text)
    return text, mapping


def restore_secrets(value, mapping: dict[str, str]):
    """Put the originals back into a string or any JSON-like structure."""
    if not mapping:
        return value
    if isinstance(value, str):
        if REDACTION_PREFIX not in value:
            return value
        for token, original in mapping.items():
            value = value.replace(token, original)
        return value
    if isinstance(value, list):
        return [restore_secrets(v, mapping) for v in value]
    if isinstance(value, dict):
        return {k: restore_secrets(v, mapping) for k, v in value.items()}
    return value

"""
Remove secrets from what Pulse writes to disk (review history, feedback).

The scanner in static_analysis only knows key formats and random-looking
values. An agent can also report a plain password ("letmein99"), and then the
finding quotes it and its patch removes it. So this also collects the values
that `hardcoded-secret` findings point at and removes those everywhere in the
saved text. Saved text is only for reading: a scrubbed patch is never applied.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

from app.static_analysis.secrets_scanner import redact_secrets

MARK = "<REDACTED_SECRET>"
MARKED = re.compile(r"<REDACTED_SECRET(?:_\d+)?>")

# Starts only where a name starts, and looks for the word once. Trying every
# position of a long name took minutes for one long line of a log.
_NAME = (
    r"(?<![\w.\-])(?=[\w.\-]*(?:secret|passw|passphrase|pwd|token|api_?-?key|private_?-?key|access_?-?key|credential))"
    r"[\w.\-]+"
)
_QUOTED_VALUE = re.compile(rf"(?i){_NAME}[\"']?\s*[:=]\s*[\"'`]([^\"'`\n]{{6,}})[\"'`]")
_ENV_VALUE = re.compile(r"(?m)^[+\-\s]*(?:export\s+)?[A-Z0-9_]*(?:SECRET|PASSW|PWD|TOKEN|KEY)[A-Z0-9_]*\s*=\s*([^\s\"'#(]{6,})\s*$")
_URL_PASSWORD = re.compile(r"(://[^\s:/@\"']*:)([^\s@/\"']+)(@)")
_LITERAL = re.compile(r"[\"'`]([^\"'`\s]{8,})[\"'`]")
_NOT_A_VALUE = ("<", "${", "{{", "process.env", "os.environ")

# the parts of a finding or repair that can quote code
_FINDING_TEXT = ("title", "explanation", "suggested_fix", "evidence")
_REPAIR_TEXT = ("finding_title", "patch", "explanation", "test_output", "error")


def is_scrubbed(text: str) -> bool:
    return bool(MARKED.search(text or ""))


def _values(code: str) -> set[str]:
    """Secret values in code that a finding says contains one."""
    found = {m.group(1) for p in (_QUOTED_VALUE, _ENV_VALUE) for m in p.finditer(code)}
    # any other quoted value that mixes letters and digits: connect("db", "hunter2024")
    found |= {
        v for v in _LITERAL.findall(code)
        if re.search(r"\d", v) and re.search(r"[A-Za-z]", v)
    }
    return {v for v in found if not any(n in v for n in _NOT_A_VALUE)}


def _is_secret(finding: dict) -> bool:
    categories = [finding.get("category"), *(finding.get("also_categories") or [])]
    return any("secret" in (c or "").lower() or "credential" in (c or "").lower() for c in categories)


def _known_values(findings: list[dict], repairs: list[dict]) -> list[str]:
    values: set[str] = set()
    for f in findings:
        if _is_secret(f):
            values |= _values(f.get("evidence") or "")
    for r in repairs:
        for i in r.get("finding_indices") or [r.get("finding_index")]:
            if isinstance(i, int) and 0 <= i < len(findings) and _is_secret(findings[i]):
                removed = [l[1:] for l in (r.get("patch") or "").splitlines() if l.startswith("-") and not l.startswith("---")]
                values |= _values("\n".join(removed))
    return sorted(values, key=len, reverse=True)  # longest first: one may contain another


def scrub(text: str, known: Iterable[str] = ()) -> str:
    if not text:
        return text
    for value in known:
        text = text.replace(value, MARK)
    text = _URL_PASSWORD.sub(
        lambda m: m.group(0) if any(n in m.group(2) for n in _NOT_A_VALUE) else m.group(1) + MARK + m.group(3), text
    )
    return MARKED.sub(MARK, redact_secrets(text)[0])


_LOG_VALUE = re.compile(rf"(?i)({_NAME}[\"']?\s*[:=]\s*[\"']?)([^\s\"',;&}}]{{4,}})")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[\w.+/=~-]{8,}")
_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def scrub_log(text: str) -> str:
    """A live app's log, as it would be saved: also without inline values and emails."""
    text = scrub(text)
    text = _BEARER.sub(lambda m: f"{m.group(1)} {MARK}", text)
    text = _LOG_VALUE.sub(lambda m: m.group(1) + (m.group(2) if m.group(2).startswith("<") else MARK), text)
    return _EMAIL.sub("<EMAIL>", text)


def scrub_evidence(category: str, evidence: str) -> str:
    """One finding's quoted code, as it would be saved."""
    known = _known_values([{"category": category, "evidence": evidence}], [])
    return scrub(evidence, known)


def scrub_record(record: dict[str, Any]) -> dict[str, Any]:
    """A copy of a review record (history format) with the secrets removed."""
    results = [dict(r) for r in record.get("results") or []]
    findings = [f for r in results for f in r.get("findings") or []]
    repairs = [dict(r) for r in record.get("repair_results") or []]
    known = _known_values(findings, repairs)

    def clean(item: dict, keys: Iterable[str]) -> dict:
        return {**item, **{k: scrub(item[k], known) for k in keys if isinstance(item.get(k), str)}}

    for r in results:
        r["findings"] = [clean(f, _FINDING_TEXT) for f in r.get("findings") or []]
        r.update(clean(r, ("summary", "error")))
    return {
        **record,
        "diff": scrub(record.get("diff") or "", known),
        "message": scrub(record.get("message") or "", known),
        "results": results,
        "repair_results": [clean(r, _REPAIR_TEXT) for r in repairs],
    }

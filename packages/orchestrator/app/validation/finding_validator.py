"""
Post-agent validation gate — rejects hallucinated or out-of-domain findings.
"""

from __future__ import annotations

from app.agents.repair_planner import quoted_at
from app.context.diff_parser import ParsedDiff
from app.models.agent_models import AgentResult, Finding
from app.settings_store import get_setting
from app.utils.logger import setup_logger

logger = setup_logger("pulse.validation.findings")

# Each agent's own categories. A finding with a category listed here for a
# DIFFERENT agent is out of domain and dropped (that agent reports it). A
# category no agent lists (e.g. a new name the model invented) is kept: it
# used to be dropped silently, which hid real issues like open redirects.
AGENT_ALLOWED_CATEGORIES: dict[str, set[str]] = {
    "security": {
        "security", "sql-injection", "nosql-injection", "command-injection", "code-injection",
        "xss", "hardcoded-secret", "path-traversal", "insecure-auth", "broken-access-control",
        "missing-auth", "weak-crypto", "insecure-randomness", "unsafe-deserialization",
        "missing-validation", "mass-assignment", "open-redirect", "ssrf", "csrf", "cors",
        "security-misconfiguration", "info-disclosure", "sensitive-logging",
        "insecure-storage", "prototype-pollution", "insecure-dependency",
    },
    "performance": {
        "performance", "n-plus-one", "missing-index", "memory-leak", "inefficient-loop",
        "re-render", "blocking-io", "missing-pagination", "unbounded-query",
        "resource-leak", "unnecessary-computation",
    },
    "code_quality": {
        "code_quality", "dead-code", "complexity", "naming", "code-duplication",
        "anti-pattern", "syntax-error", "syntax", "bug", "logic-error", "error-handling",
        "unchecked-response", "race-condition", "config-order", "type-safety",
        "maintainability",
    },
}


def category_owner(category: str) -> str | None:
    """The agent whose domain a category belongs to, or None if no agent lists it."""
    c = category.lower().strip()
    for agent, cats in AGENT_ALLOWED_CATEGORIES.items():
        if c in cats:
            return agent
    return None




def _evidence_in_diff(finding: Finding, diff: str, parsed: ParsedDiff, changed_files: list[str]) -> bool:
    evidence = (finding.evidence or "").strip()
    if not evidence:
        return not get_setting("strict_evidence_validation", True)

    # Strip markdown code blocks/backticks
    if evidence.startswith("```") and evidence.endswith("```"):
        evidence = "\n".join(evidence.split("\n")[1:-1]).strip()
    evidence = evidence.strip("`").strip()

    # Normalize by removing all leading '+' and spaces on EVERY line
    evidence_lines = [line.lstrip("+").strip() for line in evidence.split("\n") if line.strip()]
    if not evidence_lines:
        return False

    # Check against raw diff
    diff_lines = [line.lstrip("+").strip() for line in diff.split("\n") if line.strip()]
    
    # Simple check: are all non-empty evidence lines found somewhere in the diff?
    all_found_in_diff = all(any(e_line in d_line for d_line in diff_lines) for e_line in evidence_lines)
    if all_found_in_diff:
        return True

    # Fallback to checking parsed hunks, resolving file name if it's just a basename
    actual_file = parsed.resolve_file(finding.file)

    added_contents = [content.strip() for _, content in parsed.added_lines.get(actual_file, [])]
    
    # Are all evidence lines found in the added lines of the correct file?
    all_found_in_added = all(any(e_line in a_line for a_line in added_contents) for e_line in evidence_lines)
    return all_found_in_added


def _file_of(finding: Finding, parsed: ParsedDiff) -> str:
    """
    The file's full path. Agents often shorten it, and then the finding was not
    recognised as a duplicate, not repaired and not suppressed. When two files
    share the short name, the quoted code says which one is meant.
    """
    files = parsed.files_named(finding.file)
    quoted = [line.lstrip("+").strip() for line in (finding.evidence or "").splitlines() if line.strip()]
    for file in files if len(files) > 1 and quoted else []:
        added = [text for _, text in parsed.added_lines.get(file, [])]
        if all(any(q in text for text in added) for q in quoted):
            return file
    return files[0] if files else finding.file


def _line_of(finding: Finding, parsed: ParsedDiff) -> int:
    """
    The line of the quoted code. Agents miscount: the wrong line was shown, an
    ignore comment was not seen, and far off the finding was thrown away.
    """
    quoted = quoted_at(finding, parsed.new_lines(finding.file))
    if not quoted or min(quoted) <= finding.line <= max(quoted):
        return finding.line
    return quoted[0]


def validate_finding(
    finding: Finding,
    agent_name: str,
    diff: str,
    parsed: ParsedDiff,
    changed_files: list[str],
) -> tuple[bool, str]:
    min_confidence = float(get_setting("min_confidence_threshold", 0.6))
    confidence = finding.confidence if finding.confidence is not None else 0.0

    if confidence < min_confidence:
        return False, f"confidence {confidence:.2f} below threshold"

    if changed_files and finding.file not in changed_files:
        basename_match = any(
            finding.file.endswith(f.split("/")[-1]) or f.endswith(finding.file.split("/")[-1])
            for f in changed_files
        )
        if not basename_match:
            return False, f"file '{finding.file}' not in changed files"

    if finding.line > 0 and not parsed.line_in_diff(finding.file, finding.line):
        return False, f"line {finding.line} not within any diff hunk for {finding.file}"

    owner = category_owner(finding.category)
    if agent_name in AGENT_ALLOWED_CATEGORIES and owner not in (None, agent_name):
        return False, f"category '{finding.category}' belongs to {owner}, not {agent_name}"

    if not _evidence_in_diff(finding, diff, parsed, changed_files):
        return False, "evidence not found in diff"

    return True, ""


def _reason_key(reason: str) -> str:
    """Short, countable label for a rejection reason."""
    if reason.startswith("confidence"):
        return "low confidence"
    if reason.startswith("file "):
        return "file not in the change"
    if reason.startswith("line "):
        return "line outside the change"
    if reason.startswith("category"):
        return "another agent's category"
    if reason.startswith("evidence"):
        return "quoted code not found"
    return "other"


def validate_agent_results(
    results: list[AgentResult],
    diff: str,
    parsed: ParsedDiff,
    changed_files: list[str],
) -> list[AgentResult]:
    """Filter invalid findings from each agent result."""
    validated: list[AgentResult] = []

    for result in results:
        kept: list[Finding] = []
        filtered = dict(result.filtered)
        for finding in result.findings:
            finding.file = _file_of(finding, parsed)
            finding.line = _line_of(finding, parsed)
            ok, reason = validate_finding(
                finding, result.agent_name, diff, parsed, changed_files
            )
            if ok:
                kept.append(finding)
            else:
                key = _reason_key(reason)
                filtered[key] = filtered.get(key, 0) + 1
                logger.info(
                    f"Rejected finding '{finding.title}' from {result.agent_name}: {reason}"
                )

        validated.append(
            AgentResult(
                agent_name=result.agent_name,
                findings=kept,
                summary=result.summary,
                token_usage=result.token_usage,
                duration_seconds=result.duration_seconds,
                error=result.error,
                filtered=filtered,
            )
        )

    return validated

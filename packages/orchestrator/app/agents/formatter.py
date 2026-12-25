"""
Pulse Orchestrator — Agent Result Formatter

Converts an AgentResult into formatted Markdown for different outputs:
  - GitHub PR comments
  - Terminal output (CLI)
  - Dashboard display

Each agent's findings are formatted the same way — consistent
experience regardless of which agent produced them.
"""

import re

from app.models.agent_models import AgentResult, Finding, Severity, RepairResult
from app.validation.secret_scrub import scrub_record


COMMENT_LIMIT = 65_000  # GitHub refuses comments over 65,536 characters
FINDING_END = "\n---\n"

# Severity → emoji mapping
SEVERITY_ICONS = {
    Severity.CRITICAL: "🔴",
    Severity.WARNING: "🟡",
    Severity.INFO: "🔵",
}

SEVERITY_LABELS = {
    Severity.CRITICAL: "Critical",
    Severity.WARNING: "Warning",
    Severity.INFO: "Info",
}


def code_block(code: str, language: str = "") -> str:
    """A Markdown block whose fence is longer than any fence inside the code."""
    longest = max((len(run) for run in re.findall(r"`{3,}", code)), default=2)
    fence = "`" * (longest + 1)
    return f"{fence}{language}\n{code.rstrip()}\n{fence}"


def plain(text: str) -> str:
    """Text from an agent, shown as it is: no HTML, and "@name" notifies nobody. `Code` stays untouched."""
    parts = re.split(r"(`[^`]+`)", text)
    parts[::2] = [p.replace("<", "&lt;").replace("@", "@\u200b") for p in parts[::2]]
    return "".join(parts)


def format_as_github_comment(
    results: list[AgentResult],
    repair_results: list[RepairResult] | None = None,
) -> str:
    """
    Format one or more AgentResults as a GitHub PR comment.

    Produces a clean, scannable Markdown comment that groups
    findings by severity and includes suggested fixes.
    Optionally includes repair patches if available. A secret that a finding is
    about is never repeated: the comment would outlive the commit with the secret.
    """
    clean = scrub_record({
        "results": [r.model_dump(mode="json") for r in results],
        "repair_results": [r.model_dump(mode="json") for r in repair_results or []],
    })
    results = [AgentResult.model_validate(r) for r in clean["results"]]
    repairs = [RepairResult.model_validate(r) for r in clean["repair_results"]]
    body = _compose(results, repairs)
    if len(body) > COMMENT_LIMIT:  # the patches first: they are in the dashboard too
        body = _compose(results, [r.model_copy(update={"patch": ""}) for r in repairs], shortened=True)
    if len(body) > COMMENT_LIMIT:
        footer = _format_footer(results)
        body = body[: COMMENT_LIMIT - len(footer) - 200]
        body = f"{body[:body.rfind(FINDING_END)]}{FINDING_END}\n*The rest did not fit in one comment. It is in the Pulse dashboard.*\n{footer}"
    return body


def _compose(results: list[AgentResult], repair_results: list[RepairResult], shortened: bool = False) -> str:
    sections = []

    # Header
    sections.append("## 🫀 Pulse Code Review\n")

    # Aggregate stats across all agents
    total_findings = sum(len(r.findings) for r in results)
    total_critical = sum(
        1 for r in results for f in r.findings if f.severity == Severity.CRITICAL
    )
    total_warnings = sum(
        1 for r in results for f in r.findings if f.severity == Severity.WARNING
    )
    total_info = sum(
        1 for r in results for f in r.findings if f.severity == Severity.INFO
    )

    failed = [r for r in results if r.error]
    if failed:
        sections.append(_format_failed_agents(failed))

    if not results:
        sections.append("✅ **Nothing to review:** this change has no code that Pulse checks.\n")
    elif total_findings == 0 and not failed:
        sections.append("✅ **No issues found.** Your code looks good!\n")
    elif total_findings == 0 and len(failed) < len(results):
        sections.append("The other agents found no issues.\n")
    if total_findings == 0:
        sections.append(_format_footer(results))
        return "\n".join(sections)

    # Summary bar
    summary_parts = []
    if total_critical:
        summary_parts.append(f"🔴 {total_critical} critical")
    if total_warnings:
        summary_parts.append(f"🟡 {total_warnings} warning")
    if total_info:
        summary_parts.append(f"🔵 {total_info} info")
    sections.append(f"**{total_findings} issue(s) found:** {' · '.join(summary_parts)}\n")

    # Findings grouped by agent
    for result in results:
        if not result.findings:
            continue

        agent_label = result.agent_name.replace("_", " ").title()
        sections.append(f"### {agent_label} Agent\n")

        # Sort by severity: critical first
        sorted_findings = sorted(
            result.findings,
            key=lambda f: ["critical", "warning", "info"].index(f.severity.value),
        )

        for finding in sorted_findings:
            sections.append(_format_finding(finding))

    # Repair results (if any)
    if repair_results:
        sections.append(_format_repair_section(repair_results))

    if shortened:
        sections.append("\n*The patches did not fit in one comment. They are in the Pulse dashboard.*")

    # Footer
    sections.append(_format_footer(results))

    return "\n".join(sections)


def _format_failed_agents(failed: list[AgentResult]) -> str:
    """No findings from an agent that failed doesn't mean the code is fine: say so."""
    lines = ["⚠️ **This review is not complete.** The code was not checked by:\n"]
    for r in failed:
        reason = (r.error or "").strip().splitlines()[0][:200]
        lines.append(f"- {r.agent_name.replace('_', ' ').title()} Agent did not finish: {plain(reason)}")
    return "\n".join([*lines, ""])


def _format_finding(finding: Finding) -> str:
    """Format a single finding as Markdown."""
    icon = SEVERITY_ICONS.get(finding.severity, "⚪")
    label = SEVERITY_LABELS.get(finding.severity, "Unknown")

    lines = []
    lines.append(f"#### {icon} {label}: {plain(finding.title)}")
    lines.append(f"**File:** `{finding.file}` (line {finding.line})")
    lines.append("")
    lines.append(f"**Issue:** {plain(finding.explanation)}")
    lines.append("")

    if finding.suggested_fix:
        lines.append("<details>")
        lines.append("<summary>💡 Suggested Fix</summary>")
        lines.append("")
        lines.append(code_block(finding.suggested_fix))
        lines.append("</details>")
        lines.append("")

    lines.append("---")
    lines.append("")

    return "\n".join(lines)


def _format_footer(results: list[AgentResult]) -> str:
    """Format the footer with metadata."""
    total_tokens = sum(r.token_usage.total_tokens for r in results)
    total_duration = sum(r.duration_seconds for r in results)
    agent_names = ", ".join(
        r.agent_name.replace("_", " ").title() + " Agent" for r in results if not r.error
    )

    return (
        f"\n---\n"
        f"*{'Reviewed by Pulse ' + agent_names if agent_names else 'Pulse'} · "
        f"{total_duration:.1f}s · "
        f"{total_tokens:,} tokens*"
    )


def _format_repair_section(repair_results: list[RepairResult]) -> str:
    """Format repair results as a Markdown section."""
    lines = []
    lines.append("### 🔧 Automated Fixes\n")

    def having(status: str) -> list[RepairResult]:
        return [r for r in repair_results if r.status.value == status]

    for icon, title, repairs in (
        ("✅", "fix(es) generated and verified", having("succeeded")),
        ("⚠️", "fix(es) written, but not verified by tests: read them before you use them", having("unverified")),
    ):
        if repairs:
            lines.append(f"**{len(repairs)} {title}:**\n")
        for repair in repairs:
            lines.append(f"#### {icon} Fix: {plain(repair.finding_title)}")
            lines.append(f"**File:** `{repair.finding_file}`")
            lines.append(f"**Explanation:** {plain(repair.explanation)}")
            lines.append(f"**Confidence:** {repair.confidence:.0%}")
            lines.append(f"**Attempts:** {repair.attempts_taken}\n")

            if repair.patch:
                lines.append("<details>")
                lines.append("<summary>📋 View Patch</summary>\n")
                lines.append(code_block(repair.patch, "diff") + "\n")
                lines.append("</details>\n")

            lines.append("---\n")

    for icon, title, repairs in (
        ("❌", "issue(s) could not be auto-fixed", having("failed")),
        ("➖", "issue(s) did not need a fix any more", having("skipped")),
    ):
        if repairs:
            lines.append(f"\n**{len(repairs)} {title}:**\n")
        for repair in repairs:
            reason = " ".join((repair.error or "Unknown error").split())  # one line, or the list breaks
            lines.append(f"- {icon} {plain(repair.finding_title)} ({repair.finding_file}): {plain(reason[:300])}")

    return "\n".join(lines)


def format_as_terminal(results: list[AgentResult]) -> str:
    """
    Format results for terminal/CLI output.

    Uses ANSI colors and simpler formatting than the GitHub version.
    """
    lines = []
    lines.append("\n  Pulse Security Review")
    lines.append("  " + "=" * 40)

    total_findings = sum(len(r.findings) for r in results)

    if total_findings == 0:
        lines.append("  ✅ No issues found. Your code looks good!")
        return "\n".join(lines)

    for result in results:
        for finding in result.findings:
            icon = SEVERITY_ICONS.get(finding.severity, "⚪")
            lines.append("")
            lines.append(f"  {icon} [{finding.severity.value.upper()}] {finding.title}")
            lines.append(f"     File: {finding.file}:{finding.line}")
            lines.append(f"     {finding.explanation}")
            if finding.suggested_fix:
                lines.append(f"     Fix: {finding.suggested_fix[:100]}...")

    lines.append("")
    lines.append(f"  {total_findings} issue(s) found.")
    lines.append("")

    return "\n".join(lines)

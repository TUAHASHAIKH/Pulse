"""
Static analysis — orchestration.

    run_static_analysis()    scan the changed files with every available tool
    format_signals()         the hint block one agent sees in its prompt
    merge_static_findings()  after validation: add auto-report findings the
                             LLM missed (or couldn't report because it failed)

Safety rules:
  - Only files whose content on disk matches the diff are scanned. For a
    GitHub PR that isn't checked out locally the disk copy is a different
    version, so its line numbers would be wrong — those files are skipped.
  - Only results on ADDED lines are kept (whole files in full-audit mode).
    Syntax errors are kept anywhere in a touched file, because a parser
    often reports them after the line that caused them.
"""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from app.context.diff_parser import ParsedDiff, content_matches_diff
from app.models.agent_models import AgentResult, Finding, Severity
from app.static_analysis import tools
from app.static_analysis.models import StaticFinding, StaticReport
from app.static_analysis.secrets_scanner import scan_secrets
from app.utils.logger import setup_logger

logger = setup_logger("pulse.static")

MAX_FILES = 200
WORKERS = 4
MAX_FILE_BYTES = 300 * 1024
MAX_SIGNALS_PER_AGENT = 25
COVER_LINE_DISTANCE = 3

SEVERITY_RANK = {Severity.CRITICAL: 3, Severity.WARNING: 2, Severity.INFO: 1}


def _keep(f: StaticFinding, parsed: ParsedDiff, added_line_numbers: dict[str, set[int]]) -> bool:
    if parsed.full_file:
        return True
    if f.category == "syntax-error":
        return f.file in added_line_numbers
    return f.line in added_line_numbers.get(f.file, set())


def _dedupe(findings: list[StaticFinding]) -> list[StaticFinding]:
    """Same issue from two tools (e.g. ruff + ast syntax error) → keep the strongest."""
    best: dict[tuple[str, int, str], StaticFinding] = {}
    for f in findings:
        key = (f.file, f.line, f.category)
        cur = best.get(key)
        if cur is None or (f.auto_report, f.confidence) > (cur.auto_report, cur.confidence):
            best[key] = f
    return sorted(best.values(), key=lambda f: (f.file, f.line))


def run_static_analysis(
    changed_files: list[str],
    project_root: Optional[str],
    parsed: ParsedDiff,
) -> StaticReport:
    start = time.time()
    report = StaticReport(findings=[], tools_run=[], tools_unavailable=[], files_scanned=[], files_skipped=[])
    if not project_root or not Path(project_root).is_dir():
        report.files_skipped = list(changed_files)
        return report
    root = Path(project_root)

    contents: dict[str, str] = {}
    report.files_skipped += changed_files[MAX_FILES:]
    for rel in changed_files[:MAX_FILES]:
        rel = rel.replace("\\", "/")
        path = root / rel
        if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
            report.files_skipped.append(rel)
            continue
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            report.files_skipped.append(rel)
            continue
        if not parsed.full_file and not content_matches_diff(content, parsed.added_lines.get(rel, [])):
            logger.info(f"Static analysis: {rel} on disk differs from the diff — skipped")
            report.files_skipped.append(rel)
            continue
        contents[rel] = content
    report.files_scanned = list(contents)

    raw: list[StaticFinding] = []
    py_files = [root / rel for rel in contents if Path(rel).suffix.lower() in tools.PY_EXTS]
    js_files = [root / rel for rel in contents if Path(rel).suffix.lower() in tools.JS_EXTS]
    # every tool is a program of its own, and JavaScript needs one per file: side by side
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        linters = {
            name: pool.submit(runner, files, root)
            for name, runner, files in (
                ("ruff", tools.run_ruff, py_files),
                ("bandit", tools.run_bandit, py_files),
                ("eslint", tools.run_eslint, js_files),
            )
            if files
        }
        for syntax in pool.map(tools.run_syntax, contents, contents.values()):
            raw.extend(syntax)
        for rel, content in contents.items():
            raw.extend(scan_secrets(content, rel))
        report.tools_run += ["syntax", "secrets"]
        for name, job in linters.items():
            found, ran = job.result()
            (report.tools_run if ran else report.tools_unavailable).append(name)
            raw.extend(found)

    added_line_numbers = {
        path: {num for num, _ in lines} for path, lines in parsed.added_lines.items()
    }
    kept = [f for f in raw if _keep(f, parsed, added_line_numbers)]
    for f in kept:
        lines = contents.get(f.file, "").splitlines()
        if lines and f.line > len(lines):  # parsers report "end of input" past EOF
            f.line = len(lines)
        if not f.evidence:
            if 1 <= f.line <= len(lines):
                f.evidence = lines[f.line - 1].strip()
    report.findings = _dedupe(kept)
    report.duration_seconds = round(time.time() - start, 2)

    logger.info(
        f"Static analysis: {len(report.findings)} finding(s) "
        f"({sum(f.auto_report for f in report.findings)} auto-report) from "
        f"{', '.join(report.tools_run)} on {len(report.files_scanned)} file(s) "
        f"in {report.duration_seconds}s"
        + (f"; unavailable: {', '.join(report.tools_unavailable)}" if report.tools_unavailable else "")
    )
    return report


# ─── Agent hints ───

def format_signals(findings: list[StaticFinding], agent: str) -> str:
    mine = [f for f in findings if f.agent == agent]
    if not mine:
        return ""
    mine.sort(key=lambda f: (SEVERITY_RANK.get(f.severity, 0), f.confidence), reverse=True)
    mine = mine[:MAX_SIGNALS_PER_AGENT]
    lines = [
        "## Static Analysis Signals",
        "Deterministic tools flagged the changed lines below. Treat each as a lead, not a verdict:",
        "- Report it (in your usual JSON, with your own explanation and fix) if it is a real issue.",
        "- Ignore it if it is a false positive in this context.",
        "- Still look for issues the tools cannot see (logic, data flow, design).",
        "",
    ]
    for f in mine:
        tag = "certain" if f.auto_report else "hint"
        evidence = f" — `{f.evidence[:160]}`" if f.evidence else ""
        lines.append(
            f"- [{tag}] `{f.file}:{f.line}` {f.tool}:{f.rule_id} "
            f"({f.category}, {f.severity.value}): {f.message}{evidence}"
        )
    return "\n".join(lines)


# ─── Anchoring + guaranteed findings ───

_BACKTICK_IDENT = re.compile(r"`([A-Za-z_][A-Za-z0-9_\.]*)`")


# A tool rule with no specific mapping lands in its agent's catch-all bucket.
_GENERIC_CATEGORIES = {"security", "performance", "code_quality", "quality"}
_WORD = re.compile(r"[a-z0-9]{3,}")
_MESSAGE_FILLER = {
    "use", "used", "using", "for", "the", "and", "consider", "false", "true", "may", "possible",
    "security", "issue", "detected", "found", "call", "function", "code", "this", "with",
}


def _shares_terms(message: str, text: str) -> bool:
    """The tool's message and the finding name the same thing (md5, pickle, verify...)."""
    terms = set(_WORD.findall(message.lower())) - _MESSAGE_FILLER
    return bool(terms & set(_WORD.findall(text.lower())))


def _same_issue(sf: StaticFinding, f: Finding) -> bool:
    """
    Does an LLM finding describe the same issue as a tool result?
    Same category, or it names the identifier the tool complained about
    (ruff: "Undefined name `total`"). Proximity alone is NOT enough: a
    nearby finding may be about something else entirely. When the tool's
    category is only a catch-all ("security"), a shared term in the tool's
    message and the finding ("MD5") is enough.
    """
    if f.category.lower() == sf.category:
        return True
    text = f"{f.title} {f.explanation} {f.evidence}"
    for ident in _BACKTICK_IDENT.findall(sf.message):
        if re.search(rf"(?<![A-Za-z0-9_]){re.escape(ident)}(?![A-Za-z0-9_])", text):
            return True
    if sf.category in _GENERIC_CATEGORIES and _shares_terms(sf.message, text):
        return True
    return False


def _resolve(parsed: Optional[ParsedDiff], path: str) -> str:
    return parsed.resolve_file(path) if parsed else path


def anchor_llm_findings(
    results: list[AgentResult],
    static_findings: list[StaticFinding],
    parsed: Optional[ParsedDiff] = None,
) -> int:
    """
    Tools report exact lines; LLMs are often off by a few. When an LLM finding
    matches a nearby tool result (same agent, within COVER_LINE_DISTANCE lines,
    same issue), move it onto the tool's exact line and attach the rule id.
    For guaranteed (auto_report) results the tool's category and evidence win
    too. The LLM's title, explanation and suggested fix are kept.
    """
    anchored = 0
    for result in results:
        for f in result.findings:
            if f.source != "llm":
                continue
            file = _resolve(parsed, f.file)
            candidates = [
                sf for sf in static_findings
                if sf.agent == result.agent_name
                and _resolve(parsed, sf.file) == file
                and abs(sf.line - f.line) <= COVER_LINE_DISTANCE
                and _same_issue(sf, f)
            ]
            if not candidates:
                continue
            sf = min(candidates, key=lambda s: (abs(s.line - f.line), not s.auto_report))
            if f.line != sf.line:
                anchored += 1
            f.line = sf.line
            f.rule_id = f"{sf.tool}:{sf.rule_id}"
            if sf.auto_report:
                f.category = sf.category
                if sf.evidence:
                    f.evidence = sf.evidence
                if SEVERITY_RANK.get(sf.severity, 0) > SEVERITY_RANK.get(f.severity, 0):
                    f.severity = sf.severity
    if anchored:
        logger.info(f"Moved {anchored} LLM finding(s) onto the exact line reported by a tool")
    return anchored


def _covered(sf: StaticFinding, result: AgentResult, parsed: Optional[ParsedDiff]) -> bool:
    """Already reported = a finding on the tool's exact line about the same issue."""
    target = _resolve(parsed, sf.file)
    tag = f"{sf.tool}:{sf.rule_id}"
    for f in result.findings:
        if _resolve(parsed, f.file) != target or f.line != sf.line:
            continue
        if f.rule_id == tag or _same_issue(sf, f):
            return True
    return False


def merge_static_findings(
    results: list[AgentResult],
    static_findings: list[StaticFinding],
    parsed: Optional[ParsedDiff] = None,
) -> list[AgentResult]:
    """
    First anchor LLM findings onto exact tool lines, then add each auto-report
    static finding to its agent's result unless that agent already reported the
    same issue on that line. Creates the agent's result if the agent was not
    routed or crashed.
    """
    anchor_llm_findings(results, static_findings, parsed)
    by_agent = {r.agent_name: r for r in results}
    merged = list(results)
    added = 0
    for sf in static_findings:
        if not sf.auto_report:
            continue
        result = by_agent.get(sf.agent)
        if result is None:
            result = AgentResult(
                agent_name=sf.agent, findings=[],
                summary="Reported by static analysis.",
            )
            by_agent[sf.agent] = result
            merged.append(result)
        if _covered(sf, result, parsed):
            continue
        result.findings.append(sf.to_finding())
        added += 1
    if added:
        logger.info(f"Static analysis added {added} finding(s) the agents did not report")
    return merged

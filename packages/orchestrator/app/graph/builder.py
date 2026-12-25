"""
Pulse Orchestrator — LangGraph Review Graph

  START → prepare_context → architect → [security, performance, quality]
        → dedup (validate + deduplicate) → repair_gate → repair → END
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from langgraph.graph import StateGraph, START, END

from app.graph.state import ReviewState
from app.agents import architect_agent, security_agent, performance_agent, code_quality_agent
from app.agents.dedup import deduplicate_findings
from app.agents.repair_runner import run_repair
from app.agents.repair_planner import plan_repairs
from app.context.context_builder import build_review_context
from app.context.diff_parser import ParsedDiff, drop_files, is_noise
from app.config import get_project_root
from app.models.agent_models import RepairResult, RepairStatus, Severity
from app.settings_store import get_setting
from app.static_analysis import (
    StaticFinding, format_signals, merge_static_findings, run_static_analysis,
)
from app.utils.logger import setup_logger
from app.validation.finding_validator import validate_agent_results
from app.validation.suppression import (
    apply_suppressions, filter_ignored_files, load_pulseignore,
)
from app.ws.socket_server import emit_event

logger = setup_logger("pulse.graph")


async def prepare_context_node(state: ReviewState):
    """Build enriched context and parse diff before agents run."""
    diff = state.get("diff", "")
    changed_files = list(state.get("changed_files") or [])
    project_root = state.get("project_root") or get_project_root() or str(Path.cwd())

    # before anything is analysed or sent to an LLM: lock files can be many times longer than the code
    diff, changed_files, skipped = drop_files(diff, changed_files, is_noise)
    diff, changed_files, ignored = filter_ignored_files(diff, changed_files, load_pulseignore(project_root))
    for why, files in (("Lock files and the like", skipped), (".pulseignore", ignored)):
        if files:
            logger.info(f"{why}: skipped {len(files)} file(s): {', '.join(files[:10])}")

    # Pull requests are read from their own code. The static tools below still get
    # project_root: a pull request's code must never be able to run on this machine.
    file_context, parsed, normalized_files = await asyncio.to_thread(
        build_review_context, diff, changed_files, state.get("code_root") or project_root
    )

    static_findings: list[dict] = []
    static_report: dict = {}
    if get_setting("static_analysis", True):
        try:
            report = await asyncio.to_thread(
                run_static_analysis, normalized_files, project_root, parsed
            )
            static_findings = [f.to_dict() for f in report.findings]
            static_report = report.to_dict()
            await emit_event("static_analysis_completed", {
                "findings_count": len(report.findings),
                "auto_reported": sum(f.auto_report for f in report.findings),
                "tools_run": report.tools_run,
                "tools_unavailable": report.tools_unavailable,
                "files_scanned": len(report.files_scanned),
                "duration": report.duration_seconds,
            })
        except Exception as e:  # a tool problem must never break the review
            logger.error(f"Static analysis failed: {e}")

    return {
        "diff": diff,
        "project_root": project_root,
        "file_context": file_context,
        "parsed_hunks": parsed.to_dict(),
        "changed_files": normalized_files,
        "static_findings": static_findings,
        "static_report": static_report,
    }


def _context_for(state: ReviewState, agent: str) -> str:
    """Shared file context plus this agent's static-analysis hints."""
    static = [StaticFinding.from_dict(d) for d in state.get("static_findings") or []]
    signals = format_signals(static, agent)
    base = state.get("file_context", "")
    if signals and base:
        return signals + "\n\n" + base
    return signals or base


async def architect_node(state: ReviewState):
    routes = await architect_agent.plan_review(state["diff"], state.get("changed_files", []))
    return {"active_agents": routes}


async def security_node(state: ReviewState):
    res = await security_agent.run(
        state["diff"],
        state.get("changed_files", []),
        _context_for(state, "security"),
    )
    return {"results": [res]}


async def performance_node(state: ReviewState):
    res = await performance_agent.run(
        state["diff"],
        state.get("changed_files", []),
        _context_for(state, "performance"),
    )
    return {"results": [res]}


async def quality_node(state: ReviewState):
    res = await code_quality_agent.run(
        state["diff"],
        state.get("changed_files", []),
        _context_for(state, "code_quality"),
    )
    return {"results": [res]}


async def dedup_node(state: ReviewState):
    results = state.get("results", [])
    parsed = ParsedDiff.from_dict(state.get("parsed_hunks") or {})
    validated = validate_agent_results(
        results,
        state.get("diff", ""),
        parsed,
        state.get("changed_files", []),
    )
    static = [StaticFinding.from_dict(d) for d in state.get("static_findings") or []]
    if static:
        validated = merge_static_findings(validated, static, parsed)
    # a pull request is compared with its own code, never with the local copy, which can be another version
    code = None if state.get("repair_blocked") else state.get("code_root") or state.get("project_root") or get_project_root()
    deduped = deduplicate_findings(validated, code)
    deduped, suppressed = apply_suppressions(deduped, code, parsed)
    if suppressed:
        await emit_event("findings_suppressed", {"count": suppressed})
    # the repairs that follow can take minutes: nobody has to wait for them to read the findings
    await emit_event("findings_ready", {"results": [r.model_dump() for r in deduped]})
    if deduped:
        object.__setattr__(deduped[0], "_dedup_replace", True)
    return {"results": deduped}


async def repair_gate_node(state: ReviewState):
    return {}


async def repair_node(state: ReviewState):
    auto_repair = get_setting("auto_repair", True)
    if not auto_repair:
        logger.info("Auto-repair disabled in settings — skipping repair node")
        return {"repair_results": []}

    blocked = state.get("repair_blocked")
    if blocked:
        logger.warning(f"Repair skipped: {blocked}")
        await emit_event("agent_completed", {
            "agent": "repair", "status": "error", "duration": 0, "findings_count": 0, "error": blocked,
        })
        return {"repair_results": []}

    start_time = time.time()
    await emit_event("agent_started", {
        "agent": "repair",
        "status": "scanning",
        "message": "Repair Agent analyzing findings for Docker sandbox patches...",
    })

    results = state.get("results", [])
    diff = state.get("diff", "")
    changed_files = state.get("changed_files", [])
    project_root = state.get("code_root") or state.get("project_root") or get_project_root()

    finding_global_index = 0
    target_findings = []
    repair_min_confidence = get_setting("repair_min_confidence", 0.7)

    for agent_result in results:
        for finding in agent_result.findings:
            if (
                finding.severity in (Severity.CRITICAL, Severity.WARNING)
                and (finding.confidence or 0.0) >= repair_min_confidence
            ):
                target_findings.append((finding, finding_global_index))
            finding_global_index += 1

    if not target_findings:
        logger.info("No critical/warning findings above confidence threshold — skipping repair")
        await emit_event("agent_completed", {
            "agent": "repair",
            "status": "completed",
            "duration": 0,
            "findings_count": 0,
            "summary": "No findings eligible for repair",
        })
        return {"repair_results": []}

    # Findings whose fixes would touch the same code are repaired together with
    # one patch, so the patches never conflict when applied (repair_planner).
    groups = plan_repairs(target_findings, project_root)
    if len(groups) < len(target_findings):
        logger.info(f"Repair planner: {len(target_findings)} finding(s) → {len(groups)} patch(es)")

    # Each group uses its own sandbox container, so they can run side by side.
    concurrency = max(1, int(get_setting("repair_concurrency", 2)))
    sem = asyncio.Semaphore(concurrency)

    baselines: dict = {}  # the test run before the fixes, shared by all of them

    async def repair_group(group):
        async with sem:
            (idx, finding), *related = group.items
            logger.info(f"Attempting repair for: '{group.title}' in {group.file}")
            try:
                return await run_repair(
                    finding=finding,
                    finding_index=idx,
                    diff=diff,
                    changed_files=changed_files,
                    project_path=project_root,
                    related=related,
                    baselines=baselines,
                )
            except Exception as e:  # one broken repair must not lose the review and the other fixes
                logger.exception(f"Repair of '{group.title}' stopped unexpectedly")
                failed = {
                    "finding_index": idx, "finding_indices": group.indices if related else [],
                    "finding_title": group.title, "error": f"The repair stopped unexpectedly: {e}",
                }
                await emit_event("repair_failed", {**failed, "attempts": 0, "duration": 0})
                return RepairResult(**failed, finding_file=group.file, status=RepairStatus.FAILED)

    repair_results = list(await asyncio.gather(*(repair_group(g) for g in groups)))
    repair_results.sort(key=lambda r: r.finding_index)

    duration = time.time() - start_time
    await emit_event("agent_completed", {
        "agent": "repair",
        "status": "completed",
        "duration": round(duration, 2),
        "findings_count": len(repair_results),
        "summary": f"Generated {len(repair_results)} repair patch(es)",
    })

    return {"repair_results": repair_results}


def _should_repair(state: ReviewState) -> str:
    auto_repair = get_setting("auto_repair", True)
    if not auto_repair:
        return "end"

    repair_min_confidence = get_setting("repair_min_confidence", 0.7)
    for agent_result in state.get("results", []):
        for finding in agent_result.findings:
            if (
                finding.severity in (Severity.CRITICAL, Severity.WARNING)
                and (finding.confidence or 0.0) >= repair_min_confidence
            ):
                return "repair"
    return "end"


def build_review_graph():
    builder = StateGraph(ReviewState)

    builder.add_node("prepare_context", prepare_context_node)
    builder.add_node("architect", architect_node)
    builder.add_node("security", security_node)
    builder.add_node("performance", performance_node)
    builder.add_node("quality", quality_node)
    builder.add_node("dedup", dedup_node)
    builder.add_node("repair_gate", repair_gate_node)
    builder.add_node("repair", repair_node)

    builder.add_edge(START, "prepare_context")
    builder.add_edge("prepare_context", "architect")

    def route_from_architect(state: ReviewState) -> Any:
        agents = state.get("active_agents", [])
        if not agents:
            return ["dedup"]
        return agents

    builder.add_conditional_edges(
        "architect",
        route_from_architect,
        {
            "security": "security",
            "performance": "performance",
            "quality": "quality",
            "dedup": "dedup",
        },
    )

    builder.add_edge("security", "dedup")
    builder.add_edge("performance", "dedup")
    builder.add_edge("quality", "dedup")
    builder.add_edge("dedup", "repair_gate")

    builder.add_conditional_edges(
        "repair_gate",
        _should_repair,
        {"repair": "repair", "end": END},
    )

    builder.add_edge("repair", END)

    return builder.compile()


review_graph = build_review_graph()

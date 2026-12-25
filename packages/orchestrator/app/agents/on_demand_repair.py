"""
Pulse Orchestrator — Repair one finding on request

Auto-repair only runs for critical/warning findings above
repair_min_confidence. This lets the user repair any other finding of a
finished review from the dashboard. It uses the same repair agent and Docker
sandbox, and its result is added to the review (in memory and in
.pulse/history/) so the fix can be delivered like any other.
"""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from typing import AsyncIterator, Optional

from app import history_store
from app.agents.repair_planner import plan_repairs
from app.agents.repair_runner import run_repair
from app.agents.review_runner import get_review
from app.config import get_project_root
from app.integrations.pr_snapshot import pr_snapshot
from app.models.agent_models import Finding, ReviewRequest
from app.ws.socket_server import current_review, emit_event
from app.utils.logger import setup_logger

logger = setup_logger("pulse.repair.on_demand")

_running: dict[tuple[str, int], asyncio.Task] = {}


def _find(review: dict, finding_index: int) -> Optional[Finding]:
    """finding_index is global across all agents' findings (same as repair_node)."""
    index = 0
    for result in review.get("results", []):
        for finding in result.findings:
            if index == finding_index:
                return finding
            index += 1
    return None


def start_repair(review_id: str, finding_index: int) -> tuple[bool, str]:
    """Start a repair in the background. Returns (started, message)."""
    review = get_review(review_id)
    if review is None:
        return False, f"Review '{review_id}' not found."
    finding = _find(review, finding_index)
    if finding is None:
        return False, f"Finding {finding_index} not found in review '{review_id}'."
    key = (review_id, finding_index)
    if key in _running and not _running[key].done():
        return False, "A repair for this finding is already running."

    related = _related(review, finding_index, finding)
    task = asyncio.create_task(_repair(review_id, review, finding_index, finding, related))
    _running[key] = task
    task.add_done_callback(lambda _t: _running.pop(key, None))
    extra = f" together with {len(related)} finding(s) in the same code" if related else ""
    return True, f"Repairing '{finding.title}'{extra} in the sandbox."


def _related(review: dict, finding_index: int, finding: Finding) -> list[tuple[int, Finding]]:
    """
    Findings that must be fixed in the same patch: those that already have a
    repair (or shared a failed one) and whose code overlaps this finding's.
    A separate patch for them would conflict with the new one.
    """
    covered: set[int] = set()
    for r in review.get("repair_results", []):
        covered.update(r.finding_indices or [r.finding_index])
    covered.discard(finding_index)
    candidates = [(finding, finding_index)]
    for idx in sorted(covered):
        other = _find(review, idx)
        if other is not None and other.file == finding.file:
            candidates.append((other, idx))
    request = review["request"]
    # a pull request's code isn't on this machine: group by the reported lines
    root = None if request.repo and request.pr_number else request.project_root or get_project_root()
    for group in plan_repairs(candidates, root):
        if finding_index in group.indices:
            return [(i, f) for i, f in group.items if i != finding_index]
    return []


@asynccontextmanager
async def _code_of(request: ReviewRequest) -> AsyncIterator[Optional[str]]:
    """The folder with the reviewed code: the pull request's own, or the project."""
    if request.repo and request.pr_number:
        async with pr_snapshot(request.repo, request.pr_number, request.head_sha) as (code, _sha):
            yield code
    else:
        yield request.project_root or get_project_root()


async def _repair(
    review_id: str,
    review: dict,
    finding_index: int,
    finding: Finding,
    related: list[tuple[int, Finding]],
) -> None:
    request = review["request"]
    start = time.time()
    current_review.set(review_id)
    await emit_event("agent_started", {
        "agent": "repair",
        "status": "scanning",
        "message": f"Repairing '{finding.title}' on request",
    })
    try:
        async with _code_of(request) as code:
            result = await run_repair(
                finding=finding,
                finding_index=finding_index,
                diff=request.diff,
                changed_files=request.changed_files or [finding.file],
                project_path=code,
                related=related,
            )
    except Exception as e:
        logger.error(f"On-demand repair failed: {e}")
        await emit_event("agent_completed", {
            "agent": "repair", "status": "error",
            "duration": round(time.time() - start, 2), "error": str(e),
        })
        await emit_event("repair_completed", {
            "review_id": review_id, "finding_index": finding_index, "error": str(e),
        })
        return

    # A working patch replaces every repair it now covers. A failed one only
    # replaces this finding's own repair, so verified fixes are not lost.
    replaced = set(result.finding_indices or [finding_index]) if result.status.value not in ("failed", "skipped") else {finding_index}
    repairs = [r for r in review["repair_results"] if not any(r.covers(i) for i in replaced)]
    repairs.append(result)
    review["repair_results"] = sorted(repairs, key=lambda r: r.finding_index)
    await asyncio.to_thread(history_store.replace_repairs, review_id, review["repair_results"])

    await emit_event("agent_completed", {
        "agent": "repair",
        "status": "completed",
        "duration": round(time.time() - start, 2),
        "findings_count": 1,
        "summary": f"Repair {result.status.value}",
    })
    await emit_event("repair_completed", {
        "review_id": review_id,
        "finding_index": finding_index,
        "repair": result.model_dump(mode="json"),
    })

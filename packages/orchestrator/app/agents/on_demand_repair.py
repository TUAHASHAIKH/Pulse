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
from typing import Optional

from app import history_store
from app.agents.repair_runner import run_repair
from app.agents.review_runner import get_review
from app.config import get_project_root
from app.models.agent_models import Finding
from app.ws.socket_server import emit_event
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

    task = asyncio.create_task(_repair(review_id, review, finding_index, finding))
    _running[key] = task
    task.add_done_callback(lambda _t: _running.pop(key, None))
    return True, f"Repairing '{finding.title}' in the sandbox."


async def _repair(review_id: str, review: dict, finding_index: int, finding: Finding) -> None:
    request = review["request"]
    start = time.time()
    await emit_event("agent_started", {
        "agent": "repair",
        "status": "scanning",
        "message": f"Repairing '{finding.title}' on request",
    })
    try:
        result = await run_repair(
            finding=finding,
            finding_index=finding_index,
            diff=request.diff,
            changed_files=request.changed_files or [finding.file],
            project_path=request.project_root or get_project_root(),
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

    repairs = [r for r in review["repair_results"] if r.finding_index != finding_index]
    repairs.append(result)
    review["repair_results"] = sorted(repairs, key=lambda r: r.finding_index)
    history_store.update_repair(review_id, result)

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

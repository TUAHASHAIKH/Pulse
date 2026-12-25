"""
A full audit: review every source file of the project, in batches that fit an
AI's answer, and remember which files were reviewed as they are now.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from pathlib import Path

from app import state_tracker
from app.agents.review_runner import run_review
from app.config import get_project_root
from app.models.agent_models import AgentResult, RepairResult, ReviewAPIResponse, ReviewRequest, ReviewSource
from app.utils.logger import setup_logger

logger = setup_logger("pulse.audit")

GIVE_UP_AFTER = 2  # batches in a row in which nothing worked: a wrong API key fails for all of them


async def _review(batch: list[tuple[str, str]], review_id: str, root: str) -> ReviewAPIResponse:
    try:
        return await run_review(ReviewRequest(
            review_id=review_id,
            diff="\n\n".join(f"## File: {path}\n```\n{text}\n```" for path, text in batch),
            changed_files=[path for path, _ in batch],
            source=ReviewSource.FULL_AUDIT,
            project_root=root,
        ))
    except Exception as e:  # what the other batches found must not be lost
        logger.exception("A batch of the audit stopped unexpectedly")
        return ReviewAPIResponse(status="error", review_id=review_id, message=str(e))


def _problems(response: ReviewAPIResponse) -> list[str]:
    """Why the files of this batch can't be called reviewed, or an empty list."""
    if response.status != "completed":
        return [response.message]
    return [f"{r.agent_name}: {r.error}" for r in response.results if r.error]


async def run_full_audit(force: bool = False, review_id: str | None = None) -> ReviewAPIResponse:
    """Files that did not change since they were last reviewed are skipped, unless `force`."""
    root = get_project_root() or str(Path.cwd())
    files, stats = await asyncio.to_thread(state_tracker.get_files_needing_scan, root, force_full=force)
    if not files:
        return ReviewAPIResponse(
            status="completed",
            message=(
                f"All {stats['files_total']} source files are up to date — "
                f"no changes since last audit. Use force=true to re-scan everything."
            ),
            scan_stats=stats,
        )

    pairs, hashes = await asyncio.to_thread(state_tracker.read_files, files, root)
    batches = state_tracker.batch_files_by_size(pairs)
    logger.info(f"Full audit: {len(pairs)} files in {len(batches)} batch(es)")

    state = state_tracker.load_state()
    state_tracker.forget_missing_files(state, root)
    review_id = review_id or str(uuid.uuid4())[:8]
    results: list[AgentResult] = []
    repairs: list[RepairResult] = []
    problems: list[str] = []
    reviewed = nothing_worked = 0

    for number, batch in enumerate(batches, start=1):
        logger.info(f"Processing batch {number}/{len(batches)} ({len(batch)} files)")
        response = await _review(batch, review_id, root)
        if response.status == "cancelled":
            return response
        results += response.results
        repairs += response.repair_results

        found = _problems(response)
        if found:  # not remembered, so the next audit reads these files again
            problems += found
            nothing_worked = nothing_worked + 1 if all(r.error for r in response.results) else 0
            if nothing_worked == GIVE_UP_AFTER:
                logger.error(f"Full audit stopped after batch {number}: {found[0]}")
                break
            continue

        nothing_worked = 0
        reviewed += len(batch)
        for path, _ in batch:
            count = sum(f.file == path for r in response.results for f in r.findings)
            state_tracker.update_file_state(state, path, hashes[path], count)
        state["last_scan"] = datetime.now(timezone.utc).isoformat()
        state["scan_mode"] = "full" if force else "incremental"
        state_tracker.save_state(state)  # after every batch: a cancelled audit doesn't start all over

    left = len(pairs) - reviewed
    stats["files_unfinished"] = left
    findings = sum(len(r.findings) for r in results)
    fixes = sum(r.status.value == "succeeded" for r in repairs)
    message = (
        f"Full audit complete: scanned {reviewed} files "
        f"({stats['files_skipped']} unchanged skipped, "
        f"{stats['files_oversized']} oversized skipped). "
        f"{findings} issue(s) found across {len(results)} agent runs"
    )
    if fixes:
        message += f", {fixes} fix(es) available"
    if left:
        message += f". {left} file(s) could not be reviewed completely and will be scanned again next time. Reason: {problems[0]}"
    return ReviewAPIResponse(
        status="error" if left and all(r.error for r in results) else "completed",
        review_id=review_id,
        results=results,
        repair_results=repairs,
        message=message,
        scan_stats=stats,
    )

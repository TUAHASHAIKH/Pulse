"""
Pulse Orchestrator — Review Runner

Runs one review. Every trigger ends here: a GitHub webhook, `pulse review`,
the dashboard, and each batch of a full audit.

  1. Get the diff (from GitHub, if the request only names a pull request)
  2. Run the agents and the repairs (app.graph.builder)
  3. Deliver the fixes, as the fix_delivery setting says
  4. Post one comment, only for a review of a pull request
  5. Save the review, then tell the dashboard and the caller

Socket.io events are sent at each step.
"""

import asyncio
import time
import uuid
from contextlib import AsyncExitStack, asynccontextmanager
from typing import AsyncIterator, Optional

from app.models.agent_models import (
    ReviewRequest,
    ReviewSource,
    AgentResult,
    ReviewAPIResponse,
    RepairResult,
)
from app import history_store
from app.config import get_project_root
from app.graph.builder import review_graph
from app.agents.formatter import format_as_github_comment
from app.agents import fix_applicator
from app.integrations.github_client import github_client, in_plain_words
from app.integrations.pr_snapshot import pr_snapshot
from app.ws.socket_server import current_review, emit_event
from app.utils.logger import setup_logger

logger = setup_logger("pulse.review")

# The latest completed reviews, keyed by review_id. Used by the fix and repair
# endpoints. All are saved to .pulse/history/ (history_store) too, so they
# survive a restart; get_review() reloads them from there.
_review_store: dict[str, dict] = {}
KEEP_IN_MEMORY = 50  # each holds a complete diff

# Reviews currently running, so they can be cancelled.
_active: dict[str, asyncio.Task] = {}


def _remember(review_id: str, review: dict) -> None:
    _review_store.pop(review_id, None)  # to the end: the first ones are forgotten first
    _review_store[review_id] = review
    while len(_review_store) > KEEP_IN_MEMORY:
        del _review_store[next(iter(_review_store))]


def get_review(review_id: str) -> dict | None:
    """Look up a completed review by ID (memory first, then saved history)."""
    review = _review_store.get(review_id)
    if review is not None:
        return review
    record = history_store.load_review(review_id)
    if not record or record.get("status") != "completed":
        return None
    try:
        review = {
            "results": [AgentResult.model_validate(r) for r in record.get("results", [])],
            "repair_results": [RepairResult.model_validate(r) for r in record.get("repair_results", [])],
            "request": ReviewRequest(
                diff=record.get("diff", ""),
                changed_files=record.get("changed_files", []),
                review_id=review_id,
                source=ReviewSource(record.get("source") or "manual"),
                repo=record.get("repo"),
                pr_number=record.get("pr_number"),
                head_sha=record.get("head_sha"),
                project_root=record.get("project_root"),
            ),
        }
    except Exception as e:
        logger.warning(f"Saved review {review_id} could not be loaded: {e}")
        return None
    _remember(review_id, review)
    return review


def active_reviews() -> list[str]:
    return [rid for rid, task in _active.items() if not task.done()]


def cancel_review(review_id: str) -> bool:
    """Cancel a running review. Returns False if it isn't running."""
    task = _active.get(review_id)
    if task is None or task.done():
        return False
    logger.info(f"Review {review_id}: cancel requested")
    task.cancel()
    return True


async def run_review(request: ReviewRequest) -> ReviewAPIResponse:
    """
    Run a review as a cancellable task (see cancel_review).

    Cancelling stops the agents and repairs (repair sandboxes are cleaned up
    in run_repair's finally block), emits review_cancelled and returns a
    response with status "cancelled".
    """
    review_id = request.review_id or str(uuid.uuid4())[:8]
    request = request.model_copy(update={"review_id": review_id})
    started_at = time.time()

    current_review.set(review_id)
    task = asyncio.create_task(_run_review(request, review_id, started_at))
    _active[review_id] = task
    try:
        await asyncio.wait({task})
    except asyncio.CancelledError:
        task.cancel()  # the caller went away: stop the work too
        raise
    finally:
        if _active.get(review_id) is task:
            del _active[review_id]

    if not task.cancelled():
        # review_started was already sent, so a failure must be announced too;
        # otherwise the dashboard shows the review as running forever.
        error = task.exception()
        if error:
            logger.error(f"Review {review_id} stopped unexpectedly", exc_info=error)
            response = ReviewAPIResponse(status="error", review_id=review_id, message=str(error) or type(error).__name__)
        else:
            response = task.result()
        if response.status == "error":
            await emit_event("review_failed", {
                "review_id": review_id,
                "source": request.source.value,
                "error": response.message,
            })
        return response

    logger.info(f"Review {review_id} cancelled")
    await emit_event("review_cancelled", {
        "review_id": review_id,
        "source": request.source.value,
    })
    # a full audit cancelled in a later batch keeps what the earlier ones found
    done = _earlier_batches(request, review_id) or {}
    await asyncio.to_thread(
        history_store.save_review,
        review_id, status="cancelled", request=done.get("request", request),
        started_at=done.get("started_at", started_at),
        results=done.get("results", ()), repair_results=done.get("repair_results", ()),
        message="Cancelled before it was done",
    )
    return ReviewAPIResponse(
        status="cancelled",
        review_id=review_id,
        message="Review cancelled",
    )


def _earlier_batches(request: ReviewRequest, review_id: str) -> Optional[dict]:
    """A full audit runs in batches that share one id: what they have found so far."""
    return _review_store.get(review_id) if request.source == ReviewSource.FULL_AUDIT else None


def _shift(repair: RepairResult, by: int) -> RepairResult:
    """Finding numbers count through the whole review, not through one batch."""
    return repair.model_copy(update={
        "finding_index": repair.finding_index + by,
        "finding_indices": [i + by for i in repair.finding_indices],
    })


@asynccontextmanager
async def _reviewed_code(request: ReviewRequest) -> AsyncIterator[dict]:
    """
    Graph input saying where the reviewed code is. For a pull request that is a
    download of its commit. If it can't be downloaded the review still runs, but
    nothing is repaired: the local copy may be different code.
    """
    if not (request.source == ReviewSource.GITHUB_PR and request.repo and request.pr_number):
        yield {}
        return
    async with AsyncExitStack() as stack:
        try:
            code, sha = await stack.enter_async_context(
                pr_snapshot(request.repo, request.pr_number, request.head_sha)
            )
            found = {"code_root": code, "head_sha": sha}
        except Exception as e:
            logger.warning(f"Could not download the code of {request.repo}#{request.pr_number}: {e}")
            why = in_plain_words(e, f"PR #{request.pr_number} of {request.repo}")
            found = {"repair_blocked": f"The pull request's code could not be downloaded, so no fix was written: {why}"}
        yield found


async def _run_review(request: ReviewRequest, review_id: str, started_at: float) -> ReviewAPIResponse:
    """
    Run a full code review on the given request.

    This is the single entry point for ALL review triggers:
      - GitHub webhook calls this after extracting the PR details
      - POST /api/review calls this after building a ReviewRequest
      - CLI will call this after reading the local diff

    Args:
        request: Trigger-agnostic review input

    Returns:
        ReviewAPIResponse with all agent results
    """
    logger.info(f"Review {review_id} started — source: {request.source.value}")

    # ── Emit: review started ──
    await emit_event("review_started", {
        "review_id": review_id,
        "source": request.source.value,
        "repo": request.repo,
        "pr_number": request.pr_number,
    })

    # ── Step 1: Get the diff (if not already provided) ──
    diff = request.diff
    changed_files = request.changed_files

    if not diff and request.repo and request.pr_number:
        # Fetch diff from GitHub
        try:
            diff = await github_client.fetch_pr_diff(
                request.repo, request.pr_number
            )

            # Also fetch the list of changed files
            files_data = await github_client.fetch_pr_files(
                request.repo, request.pr_number
            )
            changed_files = [f["filename"] for f in files_data]

        except Exception as e:
            logger.error(f"Failed to fetch diff from GitHub: {e}")
            return ReviewAPIResponse(
                status="error",
                review_id=review_id,
                message=f"Failed to fetch diff: {in_plain_words(e, f'PR #{request.pr_number} of {request.repo}')}",
            )

    if not diff:
        return ReviewAPIResponse(
            status="error",
            review_id=review_id,
            message="No diff provided and no GitHub PR to fetch from. "
                    "Provide either a 'diff' string or 'repo' + 'pr_number'.",
        )

    # ── Step 2: Run all agents (+ repair) via LangGraph ──
    logger.info(f"Review {review_id}: launching LangGraph multi-agent orchestration...")
    
    project_root = request.project_root or get_project_root()

    async with _reviewed_code(request) as code:
        # kept with the review, so a later repair works on the same commit and diff
        request = request.model_copy(update={
            "diff": diff, "changed_files": changed_files,
            "head_sha": code.pop("head_sha", None) or request.head_sha,
        })
        final_state = await review_graph.ainvoke({
            "diff": diff,
            "changed_files": changed_files,
            "project_root": project_root or "",
            "results": [],
            "repair_results": [],
            **code,
        })
    
    results = final_state.get("results", [])
    repair_results = final_state.get("repair_results", [])

    earlier = _earlier_batches(request, review_id)
    if earlier:
        offset = sum(len(r.findings) for r in earlier["results"])
        repair_results = [_shift(r, offset) for r in repair_results]

    # ── Step 2b: Auto-deliver fixes per fix_delivery setting ──
    fix_deliveries = await fix_applicator.auto_deliver_repairs(
        repair_results=repair_results,
        review_id=review_id,
        project_root=project_root or "",
        repo=request.repo,
        pr_number=request.pr_number,
    )
    for delivery in fix_deliveries:
        await emit_event("fix_delivered", {
            "review_id": review_id,
            "method": delivery.method,
            "success": delivery.success,
            "message": delivery.message,
            "files_changed": delivery.files_changed,
            "branch_name": delivery.branch_name,
        })

    # ── Step 3: Post PR comment (only for GitHub PRs) ──
    posted_comment = False
    comment_problem = ""
    if (
        request.source == ReviewSource.GITHUB_PR
        and request.repo
        and request.pr_number
    ):
        try:
            comment_body = format_as_github_comment(results, repair_results)
            await github_client.post_pr_comment(
                request.repo, request.pr_number, comment_body
            )
            posted_comment = True
            logger.info(
                f"Review {review_id}: posted comment on "
                f"{request.repo}#{request.pr_number}"
            )
        except Exception as e:
            logger.error(f"Failed to post PR comment: {e}")
            comment_problem = in_plain_words(e, f"PR #{request.pr_number} of {request.repo}")

    # ── Step 4: Build the summary message ──
    total_findings = sum(len(r.findings) for r in results)
    total_repairs = sum(1 for r in repair_results if r.status.value == "succeeded")
    message = f"{total_findings} total issue(s) found across {len(results)} agents"
    if total_repairs:
        message += f", {total_repairs} fix(es) available"
    if posted_comment:
        message += ". Comment posted on PR."
    if comment_problem:
        message += f". The comment could not be posted on the pull request: {comment_problem}"

    # ── Step 5: Store the review for fixes later on ──
    # Before the event: the dashboard reads the saved reviews when it gets it.
    # A later audit batch is added to the same record, which a running
    # on-demand repair may also hold.
    if earlier:
        review = earlier
        review["results"] = review["results"] + results
        review["repair_results"] = review["repair_results"] + repair_results
        review["request"] = request.model_copy(update={
            "diff": f"{review['request'].diff}\n\n{diff}",
            "changed_files": review["request"].changed_files + changed_files,
        })
        found = sum(len(r.findings) for r in review["results"])
        saved_message = f"{found} total issue(s) found in {len(review['request'].changed_files)} files"
    else:
        review = {
            "results": results,
            "repair_results": repair_results,
            "request": request,
            "started_at": started_at,
        }
        saved_message = message
    _remember(review_id, review)
    # in a thread: removing secrets from a large diff takes seconds
    await asyncio.to_thread(
        history_store.save_review,
        review_id, status="completed", request=review["request"], started_at=review["started_at"],
        results=review["results"], repair_results=review["repair_results"], message=saved_message,
    )

    # ── Step 6: Emit completion event ──
    await emit_event("review_completed", {
        "review_id": review_id,
        "source": request.source.value,
        "total_findings": total_findings,
        "total_repairs": total_repairs,
        "posted_comment": posted_comment,
        "results": [r.model_dump() for r in results],
        "repair_results": [r.model_dump() for r in repair_results],
    })
    logger.info(f"Review {review_id} completed: {message}")

    return ReviewAPIResponse(
        status="completed",
        review_id=review_id,
        results=results,
        repair_results=repair_results,
        posted_comment=posted_comment,
        message=message,
    )

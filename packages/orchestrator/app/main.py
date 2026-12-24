"""
Pulse Orchestrator — Main Entrypoint

This is where everything comes together:
  - FastAPI app is created with CORS, health endpoint, and webhook routes
  - Socket.io ASGI app is mounted alongside FastAPI
  - Both share the same process and port

Run with:
  uvicorn app.main:app --reload --port 8000

Architecture:
  ┌──────────────────────────────────────────┐
  │              ASGI Application             │
  │                                          │
  │   /health              → FastAPI          │
  │   /webhook/github      → FastAPI          │
  │   /api/review          → FastAPI (Phase 2)│
  │   /docs                → FastAPI (Swagger)│
  │   /socket.io/*         → Socket.io        │
  └──────────────────────────────────────────┘
"""

import time
import subprocess
from pathlib import Path
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from typing import Optional
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings, get_project_root
from app.webhooks.github_handler import router as webhook_router
from app.ws.socket_server import socket_app
from app.models.webhook_events import HealthResponse
from app.models.agent_models import (
    ReviewRequest, ReviewSource, ReviewAPIRequest, ReviewAPIResponse,
    FullAuditAPIRequest,
    FixApplicationRequest, FixApplicationResponse, FixDeliveryMethod,
)
from app.agents.review_runner import run_review, get_review, cancel_review, active_reviews
from app.agents import on_demand_repair
from app.agents import batch_apply
from app.integrations import llm_cache
from app import history_store
from app.heal import incident_log
from app.agents import fix_applicator
from app import settings_store, state_tracker
from app.utils.logger import setup_logger

logger = setup_logger("pulse.main")

# Track server start time for uptime calculation
_start_time: float = 0.0


# ─── Lifespan (startup / shutdown) ───

@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Runs on server startup and shutdown.
    Startup: log config, set start time.
    Shutdown: clean up resources.
    """
    global _start_time
    _start_time = time.time()

    logger.info("=" * 60)
    logger.info("  🫀 PULSE ORCHESTRATOR starting up")
    logger.info("=" * 60)
    logger.info(f"  Config loaded:    {settings.config_source}")
    logger.info(f"  Port:             {settings.orchestrator_port}")
    logger.info(f"  Log level:        {settings.log_level}")
    logger.info(f"  Dashboard CORS:   {settings.dashboard_origin}")
    logger.info(f"  Webhook secret:   {'configured ✓' if settings.github_webhook_secret else 'NOT SET ⚠'}")
    logger.info(f"  GitHub token:     {'configured ✓' if settings.github_token else 'NOT SET (needed for PR comments)'}")
    logger.info(f"  LLM provider:     {settings.llm_provider}")
    logger.info(f"  LLM API key:      {'configured ✓' if settings.llm_api_key else 'NOT SET ⚠'}")
    logger.info("=" * 60)

    yield  # Server is running

    logger.info("🫀 Pulse Orchestrator shutting down...")


# ─── Create FastAPI App ───

app = FastAPI(
    title="Pulse Orchestrator",
    description=(
        "Autonomous multi-agent DevOps system. "
        "Receives GitHub webhooks, coordinates AI agents for code review, "
        "and manages automated repair and self-healing."
    ),
    version="0.1.0",
    lifespan=lifespan,
)

# ─── CORS Middleware ───
# Allow the Next.js dashboard to make requests to the API
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        settings.dashboard_origin,
        "http://localhost:3000",
        "http://localhost:4000",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ─── Register Routes ───
app.include_router(webhook_router)


# ─── Review API (trigger-agnostic) ───

def _filter_noise_from_diff(diff: str) -> str:
    """
    Remove diff hunks for non-code / noise files (such as .gitignore, lockfiles, .pulse/ config)
    so agents only review meaningful source code changes.
    """
    if not diff or not diff.strip():
        return ""

    noise_patterns = (
        ".gitignore",
        ".antigravityignore",
        ".gitattributes",
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "poetry.lock",
        "Cargo.lock",
        ".pulse/",
    )

    sections = []
    current_section = []
    ignore_current = False

    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            if current_section and not ignore_current:
                sections.append("\n".join(current_section))
            current_section = [line]
            ignore_current = any(p in line for p in noise_patterns)
        else:
            current_section.append(line)

    if current_section and not ignore_current:
        sections.append("\n".join(current_section))

    return "\n\n".join(sections).strip()


def _get_local_git_diff() -> str:
    """
    Get the git diff of the user's project directory.
    First tries staged changes (`git diff --cached`),
    then falls back to all unstaged changes (`git diff HEAD`).
    Filters out config/lockfile noise (.gitignore, package-lock.json, etc.).
    """
    project_root = get_project_root() or str(Path.cwd())
    try:
        res = subprocess.run(
            ["git", "diff", "--cached"],
            cwd=project_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        diff = _filter_noise_from_diff(res.stdout)
        if not diff or not diff.strip():
            res_head = subprocess.run(
                ["git", "diff", "HEAD"],
                cwd=project_root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            diff = _filter_noise_from_diff(res_head.stdout)
        return diff or ""
    except Exception as e:
        logger.warning(f"Could not read git diff from {project_root}: {e}")
        return ""


@app.post("/api/review", response_model=ReviewAPIResponse, tags=["Review"])
async def api_review(request: ReviewAPIRequest):
    """
    Trigger a code review manually.

    Accepts EITHER:
      - A raw diff string (for local/manual reviews)
      - A repo + pr_number (to fetch the diff from GitHub)
      - Empty body (automatically reviews local git changes in project directory)

    This is the same review pipeline that GitHub webhooks use,
    but triggered on-demand. Useful for:
      - Testing without setting up webhooks
      - CLI integration (pulse review)
      - Reviewing local changes before pushing
    """
    project_root = request.project_root or get_project_root()

    # Build a trigger-agnostic ReviewRequest
    if request.diff:
        review_request = ReviewRequest(
            diff=request.diff,
            source=ReviewSource.MANUAL,
            project_root=project_root,
        )
    elif request.repo and request.pr_number:
        review_request = ReviewRequest(
            diff="",
            repo=request.repo,
            pr_number=request.pr_number,
            source=ReviewSource.GITHUB_PR,
            project_root=project_root,
        )
    else:
        # No diff or PR provided -> Automatically grab the local git diff!
        local_diff = _get_local_git_diff()
        if not local_diff or not local_diff.strip():
            return ReviewAPIResponse(
                status="error",
                message="No changes detected in local git repository (git diff is empty). Make some edits or stage changes with `git add` first.",
            )
        review_request = ReviewRequest(
            diff=local_diff,
            source=ReviewSource.MANUAL,
            project_root=project_root,
        )

    return await run_review(review_request)


@app.post("/api/review/full", response_model=ReviewAPIResponse, tags=["Review"])
async def api_full_audit(request: FullAuditAPIRequest = FullAuditAPIRequest()):
    """
    Run a full repository audit.

    Scans all source code files in the project, comparing SHA-256 hashes
    against .pulse/state.json to skip unchanged files (unless force=True).

    Files are batched to fit within LLM context limits, and each batch
    runs through the full LangGraph multi-agent pipeline.
    """
    project_root = get_project_root() or str(Path.cwd())

    # Determine which files need scanning
    files_to_scan, stats = state_tracker.get_files_needing_scan(
        project_root, force_full=request.force
    )

    if not files_to_scan:
        return ReviewAPIResponse(
            status="completed",
            message=(
                f"All {stats['files_total']} source files are up to date — "
                f"no changes since last audit. Use force=true to re-scan everything."
            ),
            scan_stats=stats,
        )

    # Read file contents and build batches
    file_pairs = state_tracker.build_file_content_payload(files_to_scan, project_root)
    batches = state_tracker.batch_files_by_size(file_pairs)

    logger.info(
        f"Full audit: {len(file_pairs)} files in {len(batches)} batch(es)"
    )

    # Run each batch through the review pipeline
    all_results = []
    all_repairs = []
    review_id = ""
    root = Path(project_root).resolve()
    pulse_state = state_tracker.load_state()

    import uuid
    shared_review_id = str(uuid.uuid4())[:8]

    for batch_idx, batch in enumerate(batches):
        logger.info(f"Processing batch {batch_idx + 1}/{len(batches)} ({len(batch)} files)")

        # Build a synthetic diff-like payload from file contents
        content_parts = []
        changed_files = []
        for rel_path, content in batch:
            content_parts.append(f"## File: {rel_path}\n```\n{content}\n```")
            changed_files.append(rel_path)

        combined_content = "\n\n".join(content_parts)

        review_request = ReviewRequest(
            review_id=shared_review_id,
            diff=combined_content,
            changed_files=changed_files,
            source=ReviewSource.FULL_AUDIT,
        )

        response = await run_review(review_request)
        review_id = response.review_id
        if response.status == "cancelled":
            return response
        all_results.extend(response.results)
        all_repairs.extend(response.repair_results)

        # Update state for each file in this batch
        for rel_path, _content in batch:
            filepath = root / rel_path
            sha = state_tracker.file_sha256(filepath)
            # Count findings for this file
            file_findings = 0
            for result in response.results:
                for finding in result.findings:
                    if finding.file == rel_path:
                        file_findings += 1
            state_tracker.update_file_state(pulse_state, rel_path, sha, file_findings)

    # Save updated state
    from datetime import datetime, timezone
    pulse_state["last_scan"] = datetime.now(timezone.utc).isoformat()
    pulse_state["scan_mode"] = "full" if request.force else "incremental"
    state_tracker.save_state(pulse_state)

    # Build summary
    total_findings = sum(len(r.findings) for r in all_results)
    total_repairs = sum(1 for r in all_repairs if r.status.value == "succeeded")
    message = (
        f"Full audit complete: scanned {stats['files_to_scan']} files "
        f"({stats['files_skipped']} unchanged skipped, "
        f"{stats['files_oversized']} oversized skipped). "
        f"{total_findings} issue(s) found across {len(all_results)} agent runs"
    )
    if total_repairs:
        message += f", {total_repairs} fix(es) available"

    return ReviewAPIResponse(
        status="completed",
        review_id=review_id,
        results=all_results,
        repair_results=all_repairs,
        message=message,
        scan_stats=stats,
    )


@app.get("/health", response_model=HealthResponse, tags=["System"])
async def health_check():
    """
    Health check endpoint.
    Returns server status and uptime. Useful for monitoring
    and confirming the orchestrator is alive.
    """
    return HealthResponse(
        status="ok",
        version="0.1.0",
        uptime_seconds=round(time.time() - _start_time, 2),
    )


# ─── Fix Application API (Phase 4) ───


@app.post("/api/fix/apply-local", response_model=FixApplicationResponse, tags=["Fix"])
async def apply_fix_locally(request: FixApplicationRequest):
    """
    Apply a verified fix to the user's local filesystem.
    Uses `git apply` — changes files but does NOT commit.
    """
    review = get_review(request.review_id)
    if not review:
        return FixApplicationResponse(
            success=False, method="local",
            message=f"Review '{request.review_id}' not found.",
        )

    repair_results = review.get("repair_results", [])
    matching = [r for r in repair_results if r.covers(request.finding_index)]
    if not matching:
        return FixApplicationResponse(
            success=False, method="local",
            message=f"No repair found for finding index {request.finding_index}.",
        )

    repair = matching[0]
    from app.config import get_project_root
    project_root = get_project_root() or "."

    return await fix_applicator.apply_locally(repair.patch, project_root)


@app.post("/api/fix/pr-comment", response_model=FixApplicationResponse, tags=["Fix"])
async def post_fix_as_comment(request: FixApplicationRequest):
    """
    Post a verified fix as a comment on a GitHub PR.
    """
    review = get_review(request.review_id)
    if not review:
        return FixApplicationResponse(
            success=False, method="pr_comment",
            message=f"Review '{request.review_id}' not found.",
        )

    repair_results = review.get("repair_results", [])
    matching = [r for r in repair_results if r.covers(request.finding_index)]
    if not matching:
        return FixApplicationResponse(
            success=False, method="pr_comment",
            message=f"No repair found for finding index {request.finding_index}.",
        )

    repair = matching[0]
    repo = request.repo or review.get("request", {}).repo
    pr_number = request.pr_number or review.get("request", {}).pr_number

    if not repo or not pr_number:
        return FixApplicationResponse(
            success=False, method="pr_comment",
            message="Missing repo or pr_number for PR comment.",
        )

    return await fix_applicator.post_as_pr_comment(
        patch=repair.patch,
        explanation=repair.explanation,
        finding_title=repair.finding_title,
        repo=repo,
        pr_number=pr_number,
    )


@app.post("/api/fix/commit-branch", response_model=FixApplicationResponse, tags=["Fix"])
async def commit_fix_to_branch(request: FixApplicationRequest):
    """
    Commit a verified fix to a new branch on GitHub.
    Creates pulse/fix-{review_id} branch.
    """
    review = get_review(request.review_id)
    if not review:
        return FixApplicationResponse(
            success=False, method="branch",
            message=f"Review '{request.review_id}' not found.",
        )

    repair_results = review.get("repair_results", [])
    matching = [r for r in repair_results if r.covers(request.finding_index)]
    if not matching:
        return FixApplicationResponse(
            success=False, method="branch",
            message=f"No repair found for finding index {request.finding_index}.",
        )

    repair = matching[0]
    repo = request.repo or review.get("request", {}).repo
    pr_number = request.pr_number or review.get("request", {}).pr_number

    if not repo or not pr_number:
        return FixApplicationResponse(
            success=False, method="branch",
            message="Missing repo or pr_number for branch commit.",
        )

    return await fix_applicator.commit_to_branch(
        patch=repair.patch,
        explanation=repair.explanation,
        finding_title=repair.finding_title,
        review_id=request.review_id,
        repo=repo,
        pr_number=pr_number,
    )


# ─── Review history, cancel, on-demand repair, cache ───


@app.get("/api/reviews", tags=["History"])
async def list_reviews(limit: int = 50):
    """Saved reviews from .pulse/history, newest first (counts only)."""
    return {"reviews": history_store.list_reviews(limit), "active": active_reviews()}


@app.get("/api/reviews/{review_id}", tags=["History"])
async def get_saved_review(review_id: str):
    """One saved review with its findings and repairs (diff left out)."""
    record = history_store.load_review(review_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Review '{review_id}' not found")
    record.pop("diff", None)
    return record


@app.get("/api/incidents", tags=["Incidents"])
def list_incidents(limit: int = 100):
    """Problems in live apps that `pulse guard` saved, newest first."""
    return {"incidents": incident_log.list_incidents(limit)}


@app.get("/api/incidents/{incident_id}", tags=["Incidents"])
def get_incident(incident_id: str):
    """One incident: what broke, what Guard did, and the fix from `pulse heal`."""
    record = incident_log.load_incident(incident_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Incident '{incident_id}' not found")
    return record


@app.post("/api/review/{review_id}/cancel", tags=["Review"])
async def api_cancel_review(review_id: str):
    """Stop a running review (agents, repairs and their sandboxes)."""
    if cancel_review(review_id):
        return {"success": True, "message": "Cancelling review"}
    return {"success": False, "message": f"Review '{review_id}' is not running"}


class RepairRequest(BaseModel):
    review_id: str
    finding_index: int


@app.post("/api/repair", tags=["Fix"])
async def api_repair_finding(request: RepairRequest):
    """
    Repair one finding of a finished review in the Docker sandbox.
    Runs in the background; the result arrives as a repair_completed event.
    """
    started, message = on_demand_repair.start_repair(request.review_id, request.finding_index)
    return {"success": started, "message": message}


@app.get("/api/cache", tags=["Cache"])
async def cache_stats():
    """How many LLM replies are cached in .pulse/cache/llm and their size."""
    return llm_cache.stats()


@app.delete("/api/cache", tags=["Cache"])
async def clear_cache():
    """Delete all cached LLM replies; the next review calls the LLM again."""
    removed = llm_cache.clear()
    return {"success": True, **removed}


class ApplyAllRequest(BaseModel):
    review_id: str
    include_unverified: bool = False
    only: Optional[list[int]] = None
    dry_run: bool = True


@app.post("/api/fix/apply-all", tags=["Fix"])
async def apply_all_fixes(request: ApplyAllRequest):
    """
    Check (dry_run, the default) or apply every verified fix of a review in
    one step: either all of them land in your files or nothing changes.
    """
    review = get_review(request.review_id)
    if not review:
        return {"success": False, "dry_run": request.dry_run,
                "message": f"Review '{request.review_id}' not found.", "outcomes": [], "files_changed": []}
    result = await batch_apply.apply_all(
        review.get("repair_results", []),
        get_project_root() or ".",
        include_unverified=request.include_unverified,
        only=request.only,
        dry_run=request.dry_run,
    )
    return result.to_dict()


# ─── Settings API ───


@app.get("/api/settings", tags=["Settings"])
async def get_settings():
    """Get current user settings."""
    return settings_store.load_settings()


@app.post("/api/settings", tags=["Settings"])
async def update_settings(settings_data: dict):
    """Update user settings."""
    current = settings_store.load_settings()
    current.update(settings_data)
    success = settings_store.save_settings(current)
    return {"success": success, "settings": current}


@app.post("/api/feedback/false-positive", tags=["Feedback"])
async def report_false_positive(payload: dict):
    """
    Record a finding the user marked as a false positive.
    Stored locally in .pulse/agent_feedback.json; matching findings are
    suppressed in later reviews (app.validation.suppression).
    """
    from datetime import datetime, timezone
    import json

    feedback_path = settings_store._get_settings_path().parent / "agent_feedback.json"
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "review_id": payload.get("review_id"),
        "agent_name": payload.get("agent_name"),
        "file": payload.get("file"),
        "line": payload.get("line"),
        "title": payload.get("title"),
        "category": payload.get("category"),
        "evidence": payload.get("evidence", ""),
    }
    # Fingerprint lets the finding stay suppressed after the code moves lines
    if entry["evidence"]:
        from app.validation.suppression import fingerprint
        from app.validation.secret_scrub import scrub_evidence
        entry["fingerprint"] = fingerprint(entry["category"] or "", entry["file"] or "", entry["evidence"])
        entry["evidence"] = scrub_evidence(entry["category"] or "", entry["evidence"])

    records: list = []
    if feedback_path.exists():
        try:
            records = json.loads(feedback_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            records = []

    records.append(entry)
    try:
        feedback_path.parent.mkdir(parents=True, exist_ok=True)
        feedback_path.write_text(json.dumps(records, indent=2), encoding="utf-8")
        return {"success": True, "message": "False positive recorded"}
    except OSError as e:
        return {"success": False, "message": str(e)}


# ─── Mount Socket.io ───
# Socket.io is mounted as a sub-application at /socket.io/
# This means FastAPI handles /health, /webhook/*, /docs
# and Socket.io handles /socket.io/* — all on the same port
app.mount("/socket.io", socket_app)


# ─── Direct Run (alternative to uvicorn CLI) ───

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "app.main:app",
        host="127.0.0.1",  # no login: only this computer may connect
        port=settings.orchestrator_port,
        reload=True,
    )

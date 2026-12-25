"""
Pulse Orchestrator — Socket.io Server

Handles real-time communication between the orchestrator and the
Next.js dashboard. The dashboard connects via Socket.io and receives
live events as agents work.

Architecture:
  - The Socket.io server is mounted as an ASGI app alongside FastAPI
  - Both share the same process and port (no extra server to run)
  - Any module can call emit_event() to push data to all connected clients

Events emitted:
  - "webhook_received"            → a GitHub webhook was received and validated
  - "review_started", then one of "review_completed", "review_failed", "review_cancelled"
  - "static_analysis_completed"   → ruff, bandit and the other tools are done
  - "agent_started" / "agent_completed"
  - "findings_suppressed"         → findings marked as "not a bug" before
  - "findings_ready"              → the checked findings, before the repairs start
  - "repair_started", "repair_attempt", "repair_succeeded", "repair_failed", "repair_skipped", "repair_completed"
  - "fix_delivered"               → a fix was applied, committed or posted
  - "catch_up"                    → to a page that just connected: the events so far of every running review

Every event of a review names it in "review_id".

Guard and Heal run as their own programs. The dashboard reads their incidents
from /api/incidents instead.
"""

import time
from contextvars import ContextVar

import socketio
from app.origins import ALLOWED_ORIGINS
from app.utils.logger import setup_logger

logger = setup_logger("pulse.socket")

# Create the Socket.io async server
# cors_allowed_origins controls which frontends can connect
sio = socketio.AsyncServer(
    async_mode="asgi",
    cors_allowed_origins=ALLOWED_ORIGINS,
    logger=False,       # Socket.io's own logging is noisy; we use ours
    engineio_logger=False,
)

# Wrap as an ASGI app — this gets mounted in main.py
socket_app = socketio.ASGIApp(sio)


# The review that the current task works for. It ends up in every event, so
# that two reviews at the same time are not mixed up.
current_review: ContextVar[str | None] = ContextVar("current_review", default=None)

# The events so far of every review that runs now
_running: dict[str, list[dict]] = {}


# ─── Connection Handlers ───

@sio.event
async def connect(sid, environ):
    """Called when a dashboard client connects."""
    logger.info(f"🔌 Dashboard client connected: {sid}")
    # `git push` opens the page when the review has started already, and a page can be reloaded
    await sio.emit("catch_up", [event for events in _running.values() for event in events], room=sid)


@sio.event
async def disconnect(sid):
    """Called when a dashboard client disconnects."""
    logger.info(f"🔌 Dashboard client disconnected: {sid}")


# ─── Event Emitter (used by other modules) ───

async def emit_event(event_name: str, data: dict):
    """
    Broadcast an event to ALL connected dashboard clients.

    This is the main function other modules use to push real-time
    updates to the dashboard.

    Args:
        event_name: The Socket.io event name (e.g. "webhook_received")
        data: The event payload as a dict
    """
    if current_review.get():
        data = {"review_id": current_review.get(), **data}
    _remember(event_name, data)
    await sio.emit(event_name, data)
    logger.debug(f"📡 Emitted '{event_name}' to {len(sio.manager.rooms.get('/', {}))} client(s)")


def _remember(event_name: str, data: dict) -> None:
    """For pages that connect while the review runs. After that they find it in the history."""
    review_id = data.get("review_id")
    if event_name == "review_started":
        _running[review_id] = []
    if review_id in _running:
        _running[review_id].append({"type": event_name, "payload": data, "timestamp": time.time()})
    if event_name in ("review_completed", "review_failed", "review_cancelled"):
        _running.pop(review_id, None)

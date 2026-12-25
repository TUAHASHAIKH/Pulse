"""
Pulse Orchestrator — Event Models
"""

from datetime import datetime, timezone
from typing import Optional

from pydantic import BaseModel, Field


class WebhookReceivedEvent(BaseModel):
    """Emitted over Socket.io when a webhook is received and validated."""
    event_type: str                 # "pull_request", "push", etc.
    action: str                     # "opened", "synchronize", etc.
    repo: str                       # "tuaha/acme-shop"
    pr_number: Optional[int] = None
    pr_title: Optional[str] = None
    author: Optional[str] = None
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class HealthResponse(BaseModel):
    """Response from GET /health."""
    status: str = "ok"
    version: str = "0.1.0"
    uptime_seconds: Optional[float] = None

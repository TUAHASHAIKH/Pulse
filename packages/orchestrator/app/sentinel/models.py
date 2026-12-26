"""What Guard knows about an app, independent of where the app runs."""

from __future__ import annotations

from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


class Release(BaseModel):
    """One deployed version of an app."""
    image_id: str
    image: str = ""
    commit: Optional[str] = None  # from the image label org.opencontainers.image.revision
    created_at: float = 0
    restored: bool = False         # Guard put it back, so it is not a new release
    database_change: bool = False  # older code may not fit the changed database


class Snapshot(BaseModel):
    """The state of an app at one moment."""
    app: str
    instance: str                 # container id: a new one means a new deployment
    release: Release
    running: bool = True
    restarting: bool = False      # stopped, but the platform will start it again
    cannot_start: str = ""        # why the platform can't even start it
    health: str = "none"          # healthy | unhealthy | starting | none
    failing_since: Optional[float] = None  # when the health check first failed, if it still does
    memory: int = 0               # bytes in use, 0 when unknown
    memory_limit: int = 0         # 0 when the app has no limit of its own


class Exit(BaseModel):
    """The app stopped without being asked to."""
    at: float
    code: int = 0
    out_of_memory: bool = False
    source: str = ""              # which copy of the app, when there are several


class LogError(BaseModel):
    at: float
    type: str = "Error"
    message: str = ""
    file: str = ""
    line: int = 0
    stack: str = ""

    @property
    def signature(self) -> str:
        from app.sentinel.log_errors import normalise
        return f"{self.type}|{normalise(self.message)}|{self.file}:{self.line}"


class Kind(str, Enum):
    CRASH_LOOP = "crash_loop"
    CANNOT_START = "cannot_start"
    BAD_CONFIG = "bad_config"
    STOPPED = "stopped"
    OUT_OF_MEMORY = "out_of_memory"
    MEMORY_LEAK = "memory_leak"
    REPEATED_ERROR = "repeated_error"
    UNHEALTHY = "unhealthy"


class Problem(BaseModel):
    kind: Kind
    title: str
    since: float                  # when it started, as far as Guard can tell
    error: Optional[LogError] = None


class Action(str, Enum):
    ROLL_BACK = "roll_back"
    RESTART = "restart"
    WAIT = "wait"             # the platform already restarted it: see whether that helped
    REPORT = "report"


class Decision(BaseModel):
    action: Action
    reason: str
    target: Optional[Release] = None  # the release to go back to
    needs_code_fix: bool = False


class ActionFailed(Exception):
    """The action could not be carried out. The message says what state the app is in."""

    def __init__(self, message: str, rolled_back: bool = False) -> None:
        super().__init__(message)
        self.rolled_back = rolled_back  # the earlier release is in place, but it does not work either


class ActionTaken(BaseModel):
    at: float
    action: Action
    worked: bool                  # the platform did it; whether it helped shows in the status
    seconds: float = 0
    detail: str = ""


class TimelineEntry(BaseModel):
    at: float
    text: str


class Incident(BaseModel):
    id: str
    app: str
    kind: Kind
    title: str
    status: str = "open"          # open | healing | needs_person | recovered
    started_at: float
    detected_at: float
    recovered_at: Optional[float] = None
    release: Release
    error: Optional[LogError] = None
    logs: str = ""
    decision: Decision
    watch_only: bool = True
    actions: list[ActionTaken] = Field(default_factory=list)
    rolled_back_to: Optional[Release] = None
    timeline: list[TimelineEntry] = Field(default_factory=list)

    @property
    def fixable(self) -> bool:
        """There is a line of code to repair."""
        return bool(self.error and self.error.file and self.decision.needs_code_fix)

"""
Decide whether an app has a problem, from what was seen in the last minutes.

Nothing here talks to Docker or reads the clock, so every rule can be tested
with made-up data and works the same on any platform.
"""

from __future__ import annotations

from collections import Counter, deque
from typing import Optional

from app.sentinel.log_errors import is_missing_setting
from app.sentinel.models import Exit, Kind, LogError, Problem, Snapshot

CRASH_COUNT, CRASH_WINDOW = 3, 300       # crashes within 5 minutes
CRASH_QUIET = 90                         # up this long since the last crash: no longer looping
ERROR_COUNT, ERROR_WINDOW = 5, 60        # the same error within a minute
MEMORY_WINDOW = 60                       # how long memory has to keep climbing
MEMORY_GROWTH = 1.5                      # and by how much
MEMORY_SHARE = 0.5                       # and how close to the app's limit
MEMORY_NO_LIMIT = 300 * 1024 * 1024      # without a limit: only a large rise counts


class AppHistory:
    """The recent past of one app, and the problem it shows."""

    def __init__(self) -> None:
        self.instance = ""
        self.exits: list[Exit] = []
        self.errors: list[LogError] = []
        self.memory: deque[tuple[float, int]] = deque()

    def observe(self, now: float, snapshot: Snapshot, exits: list[Exit], errors: list[LogError]) -> Optional[Problem]:
        if snapshot.instance != self.instance:  # redeployed: the old version's past doesn't count
            self.__init__()
            self.instance = snapshot.instance
        self.exits = [e for e in [*self.exits, *exits] if now - e.at <= CRASH_WINDOW]
        self.errors = [e for e in errors if now - e.at <= ERROR_WINDOW]
        if exits or not snapshot.running:
            self.memory.clear()  # a new process starts from nothing
        elif snapshot.memory:
            self.memory.append((now, snapshot.memory))
        while self.memory and now - self.memory[0][0] > MEMORY_WINDOW * 1.25:
            self.memory.popleft()
        return (
            self._out_of_memory(now)
            or self._crash(now, snapshot)
            or self._cannot_start(now, snapshot)
            or self._repeated_error()
            or self._leak(now, snapshot)
            or self._unhealthy(now, snapshot)
        )

    def _out_of_memory(self, now: float) -> Optional[Problem]:
        killed = [e for e in self.exits if e.out_of_memory and now - e.at <= CRASH_QUIET]
        if not killed:
            return None
        return Problem(kind=Kind.OUT_OF_MEMORY, title="Stopped because it ran out of memory", since=killed[0].at)

    def _crash(self, now: float, snapshot: Snapshot) -> Optional[Problem]:
        if not self.exits:
            return None
        copies = Counter(e.source for e in self.exits)
        looping = max(copies.values()) >= CRASH_COUNT and now - self.exits[-1].at <= CRASH_QUIET
        if not looping and (snapshot.running or snapshot.restarting or now - self.exits[-1].at < 5):
            return None  # one crash and back up, or about to be restarted
        error = self.errors[-1] if self.errors else None
        since = self.exits[0].at
        if is_missing_setting(error):
            return Problem(kind=Kind.BAD_CONFIG, title=f"Can't start: {error.message}", since=since, error=error)
        what = f": {error.type}: {error.message}" if error else f" (exit code {self.exits[-1].code})"
        if looping:
            return Problem(kind=Kind.CRASH_LOOP, title=f"Keeps crashing{what}", since=since, error=error)
        return Problem(kind=Kind.STOPPED, title=f"Crashed and did not come back{what}", since=since, error=error)

    def _cannot_start(self, now: float, snapshot: Snapshot) -> Optional[Problem]:
        if not snapshot.cannot_start:
            return None
        return Problem(kind=Kind.CANNOT_START, title=f"Can't start: {snapshot.cannot_start}", since=min(now, snapshot.release.created_at))

    def _repeated_error(self) -> Optional[Problem]:
        if not self.errors:
            return None
        signature, count = Counter(e.signature for e in self.errors).most_common(1)[0]
        if count < ERROR_COUNT:
            return None
        same = [e for e in self.errors if e.signature == signature]
        error = same[-1]
        return Problem(
            kind=Kind.REPEATED_ERROR,
            title=f"The same error keeps happening: {error.type}: {error.message}",
            since=same[0].at,
            error=error,
        )

    def _leak(self, now: float, snapshot: Snapshot) -> Optional[Problem]:
        if len(self.memory) < 10 or now - self.memory[0][0] < MEMORY_WINDOW:
            return None
        used = [m for _, m in self.memory]
        fifth = len(used) // 5
        steps = [sum(used[i * fifth:(i + 1) * fifth]) / fifth for i in range(5)]
        if any(later <= earlier for earlier, later in zip(steps, steps[1:])):
            return None  # it went down or levelled off at some point
        if steps[-1] < steps[0] * MEMORY_GROWTH:
            return None
        if snapshot.memory_limit:
            if used[-1] < snapshot.memory_limit * MEMORY_SHARE:
                return None
        elif used[-1] - used[0] < MEMORY_NO_LIMIT:
            return None
        mb = 1024 * 1024
        return Problem(
            kind=Kind.MEMORY_LEAK,
            title=f"Memory keeps climbing: {used[0] // mb} MB to {used[-1] // mb} MB in {round(now - self.memory[0][0])} seconds",
            since=self.memory[0][0],
        )

    def _unhealthy(self, now: float, snapshot: Snapshot) -> Optional[Problem]:
        if not snapshot.running or snapshot.health != "unhealthy":
            return None
        return Problem(kind=Kind.UNHEALTHY, title="Running, but its health check fails", since=snapshot.failing_since or now)

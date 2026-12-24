"""The loop: look at each app, notice problems, keep one incident per app up to date."""

from __future__ import annotations

import time
import uuid
from datetime import datetime
from typing import Callable, Optional, Protocol

from app.sentinel.detector import CRASH_WINDOW, ERROR_WINDOW, AppHistory
from app.sentinel.docker_connector import PlatformUnavailable
from app.sentinel.log_errors import LogLine, find_errors
from app.sentinel.models import Action, Decision, Exit, Incident, Problem, Snapshot, TimelineEntry
from app.sentinel.rules import decide, is_recent
from app.sentinel.store import Store
from app.validation.secret_scrub import scrub_log

HEALTHY_FOR = 120       # no problem for this long: recovered, or a good release
LOG_TAIL = 60           # lines kept with an incident
MAX_WAIT = 60           # longest pause between attempts to reach the platform


class Connector(Protocol):
    """What Guard needs from a platform. Docker is the first one."""
    name: str

    def connect(self) -> None: ...
    def now(self) -> float: ...
    def labelled_apps(self) -> list[str]: ...
    def snapshot(self, app: str) -> Optional[Snapshot]: ...
    def exits(self, instance: str, since: float, until: float) -> list[Exit]: ...
    def logs(self, instance: str, since: float) -> list[LogLine]: ...


def describe(decision: Decision) -> str:
    if decision.action == Action.ROLL_BACK and decision.target:
        name = decision.target.image or decision.target.image_id[:19]
        return f"roll back to {name}"
    return {Action.RESTART: "restart the app", Action.REPORT: "alert a person"}.get(decision.action, decision.action.value)


class _Watched:
    def __init__(self, name: str) -> None:
        self.name = name
        self.history = AppHistory()
        self.events_until: Optional[float] = None
        self.instance = ""
        self.quiet_since: Optional[float] = None
        self.incident: Optional[Incident] = None
        self.last_kind = None
        self.missing = False


class Guard:
    def __init__(self, connector: Connector, store: Store, apps: list[str], say: Callable[[str], None] = print) -> None:
        self.connector = connector
        self.store = store
        self.names = apps
        self.apps: dict[str, _Watched] = {}
        self._say = say

    def say(self, app: str, text: str) -> None:
        self._say(f"{datetime.now():%H:%M:%S}  {app}: {scrub_log(text)}")

    def run(self, interval: float, sleep: Callable[[float], None] = time.sleep) -> None:
        wait = 1
        connected = False
        while True:
            try:
                if not connected:
                    self.connector.connect()
                    connected, wait = True, 1
                    self._say("Connected. Watching only: Guard will not change anything.")
                self.check_all()
                sleep(interval)
            except PlatformUnavailable as e:
                connected = False
                self._say(f"Can't reach {self.connector.name}, trying again in {wait} s ({str(e)[:150]})")
                sleep(wait)
                wait = min(wait * 2, MAX_WAIT)

    def check_all(self) -> None:
        for name in self.names or self.connector.labelled_apps():
            self.check(self.apps.setdefault(name, _Watched(name)))

    def check(self, app: _Watched) -> None:
        now = self.connector.now()
        snapshot = self.connector.snapshot(app.name)
        if snapshot is None:
            if not app.missing:
                self.say(app.name, "not found; waiting for it to appear")
            app.missing = True
            app.quiet_since = None
            return
        app.missing = False
        if snapshot.instance != app.instance:
            app.instance = snapshot.instance
            app.events_until = None
            app.quiet_since = None
            self.say(app.name, f"watching release {snapshot.release.image or snapshot.release.image_id[:19]}")

        since = app.events_until if app.events_until is not None else now - CRASH_WINDOW
        exits = self.connector.exits(snapshot.instance, since, now)
        app.events_until = now
        lines = self.connector.logs(snapshot.instance, now - ERROR_WINDOW)
        problem = app.history.observe(now, snapshot, exits, find_errors(lines))
        if problem:
            app.quiet_since = None
            self._on_problem(app, now, snapshot, problem, lines)
        else:
            self._on_quiet(app, now, snapshot)

    def _on_problem(self, app: _Watched, now: float, snapshot: Snapshot, problem: Problem, lines: list[LogLine]) -> None:
        incident = app.incident
        if incident and incident.release.image_id == snapshot.release.image_id:
            if problem.kind != app.last_kind:  # the same incident, showing itself in another way
                app.last_kind = problem.kind
                incident.timeline.append(TimelineEntry(at=now, text=problem.title))
                if incident.error is None and problem.error is not None:
                    incident.error = problem.error
                self.store.save(incident)
                self.say(app.name, f"also: {problem.title}")
            return
        if incident:
            self._close(app, now, "A new release was deployed")

        decision = decide(problem, snapshot.release, self.store.last_good(app.name, snapshot.release))
        if is_recent(problem, snapshot.release):
            self.store.blame(app.name, snapshot.release)
        would = f"Would {describe(decision)}. {decision.reason}"
        app.last_kind = problem.kind
        app.incident = Incident(
            id=f"inc-{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}",
            app=app.name,
            kind=problem.kind,
            title=problem.title,
            started_at=problem.since,
            detected_at=now,
            release=snapshot.release,
            error=problem.error,
            logs="\n".join(text for _, text in lines[-LOG_TAIL:]),
            decision=decision,
            timeline=[
                TimelineEntry(at=problem.since, text="The problem started"),
                TimelineEntry(at=now, text=problem.title),
                TimelineEntry(at=now, text=would),
            ],
        )
        path = self.store.save(app.incident)
        self.say(app.name, f"PROBLEM  {problem.title}")
        if problem.error and problem.error.file:
            self.say(app.name, f"  in {problem.error.file}:{problem.error.line}")
        self.say(app.name, f"  noticed after {max(0, now - problem.since):.0f} s")
        self.say(app.name, f"  {would}")
        self.say(app.name, f"  saved {path.name}")

    def _on_quiet(self, app: _Watched, now: float, snapshot: Snapshot) -> None:
        if not snapshot.running or snapshot.health == "starting":
            app.quiet_since = None
            return
        if app.quiet_since is None:
            app.quiet_since = now
        if now - app.quiet_since < HEALTHY_FOR:
            return
        if app.incident:
            self._close(app, now, f"No problem seen for {HEALTHY_FOR // 60} minutes")
        elif self.store.add_good_release(app.name, snapshot.release):
            self.say(app.name, f"recorded {snapshot.release.image or 'this release'} as good")

    def _close(self, app: _Watched, now: float, why: str) -> None:
        incident = app.incident
        incident.status = "recovered"
        incident.recovered_at = now
        incident.timeline.append(TimelineEntry(at=now, text=why))
        self.store.save(incident)
        self.say(app.name, f"closed {incident.id}: {why.lower()}")
        app.incident = app.last_kind = None

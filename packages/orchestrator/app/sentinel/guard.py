"""The loop: look at each app, notice problems, keep one incident per app up to date."""

from __future__ import annotations

import time
import uuid
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from datetime import datetime
from typing import Callable, Optional, Protocol

from app.sentinel.detector import CRASH_WINDOW, ERROR_WINDOW, AppHistory
from app.sentinel.docker_connector import PlatformUnavailable
from app.sentinel.log_errors import LogLine, find_errors
from app.sentinel.models import Action, ActionFailed, ActionTaken, Decision, Exit, Incident, Problem, Release, Snapshot, TimelineEntry
from app.sentinel.rules import after_failure, decide, is_recent
from app.sentinel.store import Store
from app.validation.secret_scrub import scrub_log

HEALTHY_FOR = 120       # no problem for this long: recovered, or a good release
LOG_TAIL = 60           # lines kept with an incident
MAX_ACTIONS, LIMIT_WINDOW = 3, 30 * 60  # per app
BACK_AGAIN = 30 * 60    # in trouble again this soon: the restart only helped for a while
MAX_WAIT = 60           # longest pause between attempts to reach the platform
_ONLY_AGAIN = (Action.WAIT, Action.RESTART)  # the same release, started again


class Connector(Protocol):
    """What Guard needs from a platform. Docker is the first one."""
    name: str

    def connect(self) -> None: ...
    def now(self) -> float: ...
    def labelled_apps(self) -> list[str]: ...
    def snapshot(self, app: str) -> Optional[Snapshot]: ...
    def exits(self, instance: str, since: float, until: float) -> list[Exit]: ...
    def logs(self, instance: str, since: float) -> list[LogLine]: ...


class Actions(Protocol):
    """What Guard may do on a platform, when the owner allows it. There is no delete."""

    def restart(self, instance: str) -> str: ...
    def roll_back(self, instance: str, target: Release) -> str: ...


def describe(decision: Decision) -> str:
    if decision.action == Action.ROLL_BACK and decision.target:
        name = decision.target.image or decision.target.image_id[:19]
        return f"roll back to {name}"
    return {Action.RESTART: "restart the app", Action.WAIT: "watch it", Action.REPORT: "alert a person"}.get(decision.action, decision.action.value)


class News(Protocol):
    """Who else hears about incidents."""

    def send(self, incident: Incident) -> None: ...
    def finish(self) -> None: ...


class _Watched:
    def __init__(self, name: str) -> None:
        self.name = name
        self.history = AppHistory()
        self.events_until: Optional[float] = None
        self.instance = ""
        self.quiet_since: Optional[float] = None
        self.incident: Optional[Incident] = None
        self.replaced = False  # another release went live during the incident
        self.last_kind = None
        self.acted_at = 0.0
        self.eased: Optional[tuple[str, float, float]] = None  # a restart helped: (release, trouble since, over at)
        self.action: Optional[Future] = None  # an action that is still being carried out
        self.action_began = 0.0
        self.missing = False
        self.trouble = ""  # what Guard last said about its own problems with this app


class Guard:
    def __init__(self, connector: Connector, store: Store, apps: list[str], say: Callable[[str], None] = print, actions: Optional[Actions] = None,
                 executor: Optional[Executor] = None, news: Optional[News] = None) -> None:
        self.connector = connector
        self.store = store
        self.names = apps
        self.apps: dict[str, _Watched] = {}
        self._say = say
        self.actions = actions  # None: watch only
        self.news = news
        # stopping an app can take a while; the others are still watched meanwhile
        self._executor = executor or ThreadPoolExecutor(max_workers=4)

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
                    if self.actions is None:
                        self._say("Connected. Watching only: Guard will not change anything.")
                    else:
                        self._say(f"Connected. Guard may restart or roll back, at most {MAX_ACTIONS} times in {LIMIT_WINDOW // 60} minutes per app.")
                self.check_all()
                sleep(interval)
            except PlatformUnavailable as e:
                connected = False
                self._say(f"Can't reach {self.connector.name}, trying again in {wait} s ({str(e)[:150]})")
                sleep(wait)
                wait = min(wait * 2, MAX_WAIT)

    def check_all(self) -> None:
        # an app can lose its name in the middle of an action, which must still be written down
        busy = [name for name, app in self.apps.items() if app.action]
        for name in self.names or sorted({*self.connector.labelled_apps(), *busy}):
            app = self.apps.setdefault(name, _Watched(name))
            try:
                self.check(app)
            except PlatformUnavailable:
                raise
            except Exception as e:  # something odd about one app must not leave the others unwatched
                self._complain(app, f"could not be checked this time: {type(e).__name__}: {e}")

    def _complain(self, app: _Watched, trouble: str) -> None:
        """Guard's own trouble with an app, once: the next look is a few seconds away."""
        if trouble != app.trouble:
            app.trouble = trouble
            self.say(app.name, trouble)

    def _save(self, app: _Watched) -> None:
        """A full disk must not stop Guard from protecting the app."""
        try:
            self.store.save(app.incident)
        except OSError as e:
            self._complain(app, f"  the incident could not be saved: {e}")

    def finish(self) -> None:
        """Wait for actions that have begun, so that no app is left halfway."""
        for app in self.apps.values():
            if app.action:
                self.say(app.name, "finishing the action that has begun")
                self._collect(app)
            if app.incident and app.incident.status == "healing":
                self.say(app.name, "  not confirmed yet that it helped. Guard goes on with it when you start it again")
        if self.news:
            self.news.finish()

    def _tell(self, incident: Incident) -> None:
        if self.news:
            self.news.send(incident)

    def check(self, app: _Watched) -> None:
        if app.action:
            if app.action.done():
                self._collect(app)
            return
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
            first_look, app.instance = not app.instance, snapshot.instance
            app.events_until = None
            app.quiet_since = None
            known = {
                "good": "already recorded as good",
                "blamed": "it broke before, so Guard will never go back to it",
                "": f"new to Guard: good after {HEALTHY_FOR // 60} minutes without problems",
            }[self.store.standing(app.name, snapshot.release)]
            self.say(app.name, f"watching release {snapshot.release.image or snapshot.release.image_id[:19]} ({known})")
            if first_look and self.actions:
                self._pick_up(app, now)
            if app.incident:
                expected = app.incident.rolled_back_to or app.incident.release
                app.replaced = app.replaced or snapshot.release.image_id != expected.image_id

        since = app.events_until if app.events_until is not None else now - CRASH_WINDOW
        exits = self.connector.exits(snapshot.instance, since, now)
        app.events_until = now
        lines = self.connector.logs(snapshot.instance, max(now - ERROR_WINDOW, app.acted_at))
        problem = app.history.observe(now, snapshot, exits, find_errors(lines))
        if problem:
            app.quiet_since = None
            self._on_problem(app, now, snapshot, problem, lines)
        else:
            self._on_quiet(app, now, snapshot)

    def _pick_up(self, app: _Watched, now: float) -> None:
        """Guard was stopped before it could check that its last action helped."""
        incident = self.store.unfinished(app.name)
        if incident:
            app.incident = incident
            # as after the action itself: what happened before it doesn't count
            app.events_until = app.acted_at = max(incident.timeline[-1].at, now - CRASH_WINDOW)
            self.say(app.name, f"  going on with {incident.id}. Checking that it helped")

    def _on_problem(self, app: _Watched, now: float, snapshot: Snapshot, problem: Problem, lines: list[LogLine]) -> None:
        incident = app.incident
        if incident and app.replaced:  # also when somebody brought the broken one back
            self._close(app, now, "A new release was deployed")
            incident = None
        if incident is None:
            self._open(app, now, snapshot, problem, lines)
        elif incident.status == "healing":
            self._note(app, now, f"Still failing: {problem.title}")
            began = problem.model_copy(update={"since": incident.started_at})
            last_good = self.store.last_good(app.name, snapshot.release)
            # by the release as it was then: on Kubernetes a restart makes it look newer
            self._respond(app, after_failure(incident.decision.action, began, incident.release, last_good), snapshot)
        elif problem.kind != app.last_kind:  # the same incident, showing itself in another way
            if incident.error is None:
                incident.error = problem.error
            self._note(app, now, f"Also: {problem.title}")
        app.last_kind = problem.kind

    def _first_decision(self, app: _Watched, snapshot: Snapshot, problem: Problem) -> Decision:
        release, last_good = snapshot.release, self.store.last_good(app.name, snapshot.release)
        decision = decide(problem, release, last_good, snapshot.running or snapshot.restarting)
        if decision.action in _ONLY_AGAIN and app.eased:
            # a slow leak looks recovered after every restart, and would go on like that for ever
            release_id, began, over = app.eased
            same_deployment = release_id == release.image_id and release.created_at <= began
            if same_deployment and problem.since - over <= BACK_AGAIN:
                return after_failure(decision.action, problem.model_copy(update={"since": began}), release, last_good)
        return decision

    def _open(self, app: _Watched, now: float, snapshot: Snapshot, problem: Problem, lines: list[LogLine]) -> None:
        decision = self._first_decision(app, snapshot, problem)
        if is_recent(problem, snapshot.release):
            try:
                self.store.blame(app.name, snapshot.release)
            except OSError as e:
                self._complain(app, f"  the broken release could not be noted: {e}")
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
            watch_only=self.actions is None,
            timeline=[
                TimelineEntry(at=problem.since, text="The problem started"),
                TimelineEntry(at=now, text=problem.title),
            ],
        )
        self._save(app)
        self.say(app.name, f"PROBLEM  {problem.title}")
        if problem.error and problem.error.file:
            self.say(app.name, f"  in {problem.error.file}:{problem.error.line}")
        self.say(app.name, f"  noticed after {max(0, now - problem.since):.0f} s, saved as {app.incident.id}.json")
        self._respond(app, decision, snapshot)
        self._tell(app.incident)

    def _note(self, app: _Watched, at: float, text: str) -> None:
        app.incident.timeline.append(TimelineEntry(at=at, text=text))
        self._save(app)
        self.say(app.name, f"  {text}")

    def _respond(self, app: _Watched, decision: Decision, snapshot: Snapshot) -> None:
        incident, now = app.incident, self.connector.now()
        incident.decision = decision
        if self.actions is None:
            self._note(app, now, f"Would {describe(decision)}. {decision.reason}")
            return
        if decision.action == Action.REPORT:
            self._ask_for_help(app, now, decision.reason)
            return
        if decision.action == Action.WAIT:
            self._start_checking(app, now, decision.reason)
            return
        try:
            recent = self.store.actions_since(app.name, now - LIMIT_WINDOW)
            if recent < MAX_ACTIONS:
                self.store.add_action(app.name, now)  # before acting: an attempt counts too
        except (OSError, ValueError, AttributeError, TypeError) as e:
            self._ask_for_help(app, now, f"Guard can't read or save its own action count, so it will not act ({e})")
            return
        if recent >= MAX_ACTIONS:
            self._ask_for_help(app, now, f"Guard already acted {recent} times in {LIMIT_WINDOW // 60} minutes, so it stops here.")
            return

        self._note(app, now, f"Going to {describe(decision)}. {decision.reason}")
        app.action_began = now
        if decision.action == Action.ROLL_BACK:
            app.action = self._executor.submit(self.actions.roll_back, snapshot.instance, decision.target)
        else:
            app.action = self._executor.submit(self.actions.restart, snapshot.instance)

    def _collect(self, app: _Watched) -> None:
        """Write down how the action went."""
        incident, decision = app.incident, app.incident.decision
        rolled_back = decision.action == Action.ROLL_BACK
        try:
            detail, worked = app.action.result(), True
        except ActionFailed as e:
            detail, worked, rolled_back = str(e), False, e.rolled_back
        except Exception as e:
            detail, worked, rolled_back = f"The action stopped unexpectedly, so please look at the app ({type(e).__name__}: {e})", False, False
        app.action = None
        done = self.connector.now()
        incident.actions.append(ActionTaken(
            at=app.action_began, action=decision.action, worked=worked, seconds=round(done - app.action_began, 1), detail=detail,
        ))
        if rolled_back:
            incident.rolled_back_to = decision.target
        if not worked:
            self._ask_for_help(app, done, detail)
            return
        self._start_checking(app, done, detail)

    def _start_checking(self, app: _Watched, at: float, what: str) -> None:
        app.incident.status = "healing"
        # what happened before says nothing about whether it helped
        app.history = AppHistory()
        app.events_until = app.acted_at = at
        app.quiet_since = app.last_kind = None
        self._note(app, at, f"{what.rstrip('.')}. Checking that it helped")

    def _ask_for_help(self, app: _Watched, at: float, why: str) -> None:
        app.incident.status = "needs_person"
        self._note(app, at, f"NEEDS A PERSON  {why}")
        self._tell(app.incident)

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
        if incident.status == "healing" and incident.decision.action in _ONLY_AGAIN:
            app.eased = (incident.release.image_id, incident.started_at, now)
        incident.status = "recovered"
        incident.recovered_at = now
        incident.timeline.append(TimelineEntry(at=now, text=why))
        self._save(app)
        self.say(app.name, f"RECOVERED  {why} ({incident.id})")
        self._tell(incident)
        app.incident = app.last_kind = None
        app.replaced = False

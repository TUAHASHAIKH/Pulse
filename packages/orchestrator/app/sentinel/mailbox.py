"""Tells GitHub about incidents, in the background: a slow GitHub must not stop Guard from watching."""

from __future__ import annotations

import queue
import threading
import time
from typing import Callable, Optional

from app.integrations.github_issues import FIX_LABEL, GitHub, GitHubError, body, labels, plain, title
from app.sentinel.models import Incident
from app.sentinel.store import Store

FIRST_PAUSE, LONGEST_PAUSE = 5, 300
AFTER_CTRL_C = 15  # seconds to send what is still waiting

_NEWS = {
    "recovered": "✅ The app works again.",
    "needs_person": "⚠️ Guard could not solve this. The app needs a person.",
}


class Mailbox:
    def __init__(self, github: GitHub, store: Store, say: Callable[[str, str], None], sleep: Optional[Callable[[float], object]] = None) -> None:
        self._github = github
        self._store = store
        self._say = say
        self._stopping = threading.Event()
        self._sleep = sleep or self._stopping.wait
        self._waiting: queue.Queue[Incident] = queue.Queue()
        self._issues: dict[str, int] = {}   # incident id -> issue number
        self._told: dict[str, str] = {}     # incident id -> last status in the issue
        self._thread = threading.Thread(target=self._work, daemon=True)
        self._thread.start()

    def send(self, incident: Incident) -> None:
        self._waiting.put(incident.model_copy(deep=True))

    def finish(self) -> None:
        self._stopping.set()
        end = time.monotonic() + AFTER_CTRL_C
        while self._waiting.unfinished_tasks and time.monotonic() < end:
            time.sleep(0.05)
        if self._waiting.unfinished_tasks:
            self._say("GitHub", "not everything could be sent; the incidents are saved in .pulse/incidents")

    def _work(self) -> None:
        while True:
            incident = self._waiting.get()
            try:
                self._deliver(incident)
            except Exception as e:  # never let one incident stop the others
                self._say(incident.app, f"GitHub was not told about {incident.id}: {e}")
            finally:
                self._waiting.task_done()

    def _deliver(self, incident: Incident) -> None:
        pause = FIRST_PAUSE
        while True:
            try:
                return self._tell(incident)
            except GitHubError as e:
                if not e.temporary or self._stopping.is_set():
                    raise
                self._say(incident.app, f"{e}. Trying again in {pause} s")
            self._sleep(pause)
            pause = min(pause * 2, LONGEST_PAUSE)

    def _from_before(self, incident_id: str) -> Optional[int]:
        """Its issue, if it was opened in this repository before Guard was started again."""
        _, here, number = self._store.issues().get(incident_id, "").partition(f"/{self._github.repo}/issues/")
        if here and number.isdigit():
            self._issues[incident_id] = int(number)
        return self._issues.get(incident_id)

    def _tell(self, incident: Incident) -> None:
        number = self._issues.get(incident.id) or self._from_before(incident.id)
        if number is None:
            known = self._github.same_problem(incident)
            if known:
                number, url = known["number"], known["html_url"]
                self._github.comment(number, f"This happened again.\n\n{_history(incident)}")
                self._say(incident.app, f"  GitHub already has an issue for this: {url}")
            else:
                created = self._github.open_issue(title(incident), body(incident), labels(incident))
                number, url = created["number"], created["html_url"]
                self._say(incident.app, f"  opened a GitHub issue: {url}")
                if incident.fixable and FIX_LABEL not in {label["name"] for label in created.get("labels", [])}:
                    self._say(incident.app, "  GitHub dropped its label, so no fix will start. The token's owner needs write access")
            self._issues[incident.id] = number
            self._told[incident.id] = incident.status
            self._store.link_issue(incident.id, url)
        elif incident.status in _NEWS and incident.status != self._told.get(incident.id):
            self._github.comment(number, f"{_NEWS[incident.status]}\n\n{_history(incident)}")
            self._told[incident.id] = incident.status


def _history(incident: Incident) -> str:
    return "\n".join(f"- {plain(t.text)}" for t in incident.timeline)

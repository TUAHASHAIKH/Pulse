"""
What Guard saves, in the project it runs for:

    .pulse/incidents/<id>.json    one file per incident
    .pulse/guard/releases.json    releases that stayed healthy (newest last), and ones that broke
    .pulse/guard/issues.json      the GitHub issue of each incident
    .pulse/guard/actions.json     when Guard last acted, so the limit survives a restart of Guard

Secrets and email addresses are removed from logs before anything is written.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from app.sentinel.models import Incident, Release
from app.utils.files import write_atomic
from app.validation.secret_scrub import scrub_log

KEEP_RELEASES = 5
KEEP_BLAMED = 50


def _write(path: Path, data: Any) -> None:
    write_atomic(path, json.dumps(data, ensure_ascii=False, indent=2))


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        return scrub_log(value)
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    return value


class Store:
    def __init__(self, project: Path) -> None:
        self.incidents = project / ".pulse" / "incidents"
        self._releases = project / ".pulse" / "guard" / "releases.json"
        self._issues = project / ".pulse" / "guard" / "issues.json"
        self._actions = project / ".pulse" / "guard" / "actions.json"

    def save(self, incident: Incident) -> Path:
        record = incident.model_dump(mode="json")
        for key in ("title", "error", "logs", "timeline"):
            record[key] = _clean(record[key])
        path = self.incidents / f"{incident.id}.json"
        _write(path, record)
        return path

    def unfinished(self, app: str) -> Optional[Incident]:
        """The app's last incident, if Guard was stopped before it could check that its action helped."""
        for path in sorted(self.incidents.glob("inc-*.json"), reverse=True):  # the names begin with the time
            try:
                incident = Incident(**json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError, TypeError):
                continue
            if incident.app == app:
                return incident if incident.status == "healing" else None
        return None

    def issues(self) -> dict[str, str]:
        """Incident id -> address of its GitHub issue."""
        try:
            data = json.loads(self._issues.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def link_issue(self, incident_id: str, url: str) -> None:
        _write(self._issues, {**self.issues(), incident_id: url})

    def _load(self) -> dict[str, dict]:
        try:
            data = json.loads(self._releases.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def actions_since(self, app: str, since: float) -> int:
        """How often Guard acted on the app. An unreadable file raises: no limit, no action."""
        if not self._actions.exists():
            return 0
        times = json.loads(self._actions.read_text(encoding="utf-8")).get(app, [])
        return sum(1 for at in times if at >= since)

    def add_action(self, app: str, at: float) -> None:
        data = json.loads(self._actions.read_text(encoding="utf-8")) if self._actions.exists() else {}
        data[app] = [*data.get(app, []), at][-20:]
        _write(self._actions, data)

    def _app(self, data: dict[str, dict], app: str) -> dict:
        return data.setdefault(app, {"good": [], "blamed": []})

    def add_good_release(self, app: str, release: Release) -> bool:
        """Returns False when it is already the newest good release, or broke before."""
        data = self._load()
        known = self._app(data, app)
        if release.image_id in known["blamed"]:
            return False
        if known["good"] and known["good"][-1]["image_id"] == release.image_id:
            return False
        others = [r for r in known["good"] if r["image_id"] != release.image_id]
        known["good"] = [*others, release.model_dump()][-KEEP_RELEASES:]
        _write(self._releases, data)
        return True

    def standing(self, app: str, release: Release) -> str:
        """What Guard already knows about a release: "good", "blamed" or ""."""
        known = self._app(self._load(), app)
        if release.image_id in known["blamed"]:
            return "blamed"
        return "good" if any(r["image_id"] == release.image_id for r in known["good"]) else ""

    def blame(self, app: str, release: Release) -> None:
        """The release broke soon after it went live: never roll back to it."""
        data = self._load()
        known = self._app(data, app)
        known["good"] = [r for r in known["good"] if r["image_id"] != release.image_id]
        if release.image_id not in known["blamed"]:
            known["blamed"] = [*known["blamed"], release.image_id][-KEEP_BLAMED:]
        _write(self._releases, data)

    def last_good(self, app: str, current: Release) -> Optional[Release]:
        """The newest good release that isn't the one running now."""
        good = self._app(self._load(), app)["good"]
        return next((Release(**r) for r in reversed(good) if r["image_id"] != current.image_id), None)

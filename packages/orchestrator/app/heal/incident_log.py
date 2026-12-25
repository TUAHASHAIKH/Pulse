"""The saved incidents, each with its code fix, for the dashboard."""

from __future__ import annotations

import os
from itertools import islice
from pathlib import Path
from typing import Optional

from app.config import get_project_root
from app.heal.healer import Repair, _repair_file, find_incident, incident_files, read_incident, why_not
from app.sentinel.models import Incident
from app.sentinel.store import Store
from app.utils.files import load_json


def project_folder() -> Path:
    """Where `pulse guard` and `pulse heal` save: the folder that Pulse was started in."""
    return Path(os.environ.get("PULSE_PROJECT_ROOT") or get_project_root() or Path.cwd())


def _repair(project: Path, incident_id: str) -> Optional[Repair]:
    data = load_json(_repair_file(project, incident_id))
    try:
        return Repair(**data) if data else None
    except (TypeError, ValueError):
        return None


def _summary(incident: Incident, repair: Optional[Repair]) -> dict:
    return {
        **incident.model_dump(mode="json", include={"id", "app", "kind", "title", "status", "started_at", "detected_at", "watch_only"}),
        "needs_code_fix": not why_not(incident),
        "fix": {"status": repair.status, "proven": repair.crash_reproduced} if repair else None,
    }


def list_incidents(limit: int = 100) -> list[dict]:
    """Newest first."""
    project = project_folder()
    readable = (i for i in map(read_incident, incident_files(project)) if i)
    return [_summary(i, _repair(project, i.id)) for i in islice(readable, max(0, limit))]  # reads no more than it shows


def load_incident(incident_id: str) -> Optional[dict]:
    project = project_folder()
    incident = find_incident(project, incident_id)
    if incident is None:
        return None
    repair = _repair(project, incident_id)
    return {
        **incident.model_dump(mode="json"),
        **_summary(incident, repair),
        "issue_url": Store(project).issues().get(incident_id, ""),
        "no_fix_reason": why_not(incident),
        "repair": repair.model_dump() if repair else None,
    }

"""The saved incidents, each with its code fix, for the dashboard."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

from app.config import get_project_root
from app.heal.healer import Repair, _incidents, _repair_file, why_not
from app.sentinel.models import Incident
from app.sentinel.store import Store


def project_folder() -> Path:
    """Where `pulse guard` and `pulse heal` save: the folder that Pulse was started in."""
    return Path(os.environ.get("PULSE_PROJECT_ROOT") or get_project_root() or Path.cwd())


def _repair(project: Path, incident_id: str) -> Optional[Repair]:
    try:
        return Repair(**json.loads(_repair_file(project, incident_id).read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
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
    newest = list(reversed(_incidents(project).values()))[:max(0, limit)]
    return [_summary(i, _repair(project, i.id)) for i in newest]


def load_incident(incident_id: str) -> Optional[dict]:
    project = project_folder()
    incident = _incidents(project).get(incident_id)  # by known id only, so never a path from the request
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

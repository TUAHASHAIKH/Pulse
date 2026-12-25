"""
Pulse Orchestrator — Review history

Every finished (or cancelled) review is saved as one JSON file so the
dashboard can list past reviews and fixes can still be applied after a
restart:

    .pulse/history/<review_id>.json

Everything stays on this machine. `.pulse/` is git-ignored by `pulse init`,
and secrets are removed from the diff, findings and patches first
(app.validation.secret_scrub). Only the newest HISTORY_LIMIT reviews are kept.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Iterable, Optional

from app.utils.files import load_json, write_atomic
from app.utils.logger import setup_logger

logger = setup_logger("pulse.history")

HISTORY_VERSION = 1
HISTORY_LIMIT = 200
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _history_dir() -> Optional[Path]:
    try:
        from app.settings_store import _get_settings_path
        return _get_settings_path().parent / "history"
    except Exception:
        return None


def _path(review_id: str) -> Optional[Path]:
    if not _ID_RE.match(review_id or ""):
        return None  # never let an id become a path outside the folder
    root = _history_dir()
    return root / f"{review_id}.json" if root else None


def _dump(items: Iterable[Any]) -> list[dict]:
    return [i.model_dump(mode="json") if hasattr(i, "model_dump") else i for i in items]


def _write(path: Path, record: dict) -> bool:
    try:
        from app.validation.secret_scrub import scrub_record
        record = scrub_record(record)
    except Exception as e:  # save nothing rather than something with a secret in it
        logger.warning(f"Could not clean review history, not saving it: {type(e).__name__}")
        return False
    try:
        write_atomic(path, json.dumps(record, ensure_ascii=False))
        return True
    except OSError as e:
        logger.warning(f"Could not save review history: {e}")
        return False


def _prune(root: Path) -> None:
    files = sorted(root.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[HISTORY_LIMIT:]:
        old.unlink(missing_ok=True)


def save_review(
    review_id: str,
    *,
    status: str,
    request: Any,
    started_at: float,
    results: Iterable[Any] = (),
    repair_results: Iterable[Any] = (),
    message: str = "",
) -> bool:
    """Save (or overwrite) one review. Returns False if it could not be written."""
    path = _path(review_id)
    if not path:
        return False
    source = getattr(request, "source", "")
    record = {
        "version": HISTORY_VERSION,
        "review_id": review_id,
        "status": status,
        "source": getattr(source, "value", source) or "",
        "repo": getattr(request, "repo", None),
        "pr_number": getattr(request, "pr_number", None),
        "head_sha": getattr(request, "head_sha", None),
        "project_root": getattr(request, "project_root", None),
        "changed_files": list(getattr(request, "changed_files", None) or []),
        "diff": getattr(request, "diff", "") or "",
        "started_at": started_at,
        "completed_at": time.time(),
        "message": message,
        "results": _dump(results),
        "repair_results": _dump(repair_results),
    }
    ok = _write(path, record)
    if ok:
        _prune(path.parent)
    return ok


def load_review(review_id: str) -> Optional[dict]:
    path = _path(review_id)
    return load_json(path) if path else None


def replace_repairs(review_id: str, repairs: Iterable[Any]) -> bool:
    """Overwrite all repair results of a saved review."""
    record = load_review(review_id)
    path = _path(review_id)
    if record is None or path is None:
        return False
    record["repair_results"] = sorted(_dump(repairs), key=lambda r: r.get("finding_index", 0))
    return _write(path, record)


def update_repair(review_id: str, repair: Any) -> bool:
    """Add or replace one repair result in a saved review."""
    record = load_review(review_id)
    path = _path(review_id)
    if record is None or path is None:
        return False
    data = _dump([repair])[0]
    repairs = [r for r in record.get("repair_results", []) if r.get("finding_index") != data.get("finding_index")]
    repairs.append(data)
    record["repair_results"] = sorted(repairs, key=lambda r: r.get("finding_index", 0))
    return _write(path, record)


def summarize(record: dict) -> dict:
    """The small shape the dashboard lists: counts, not findings."""
    results = record.get("results", [])
    findings = [f for r in results for f in r.get("findings", [])]
    repairs = record.get("repair_results", [])
    started = record.get("started_at") or 0
    completed = record.get("completed_at") or started
    return {
        "review_id": record.get("review_id", ""),
        "status": record.get("status", "completed"),
        "source": record.get("source", ""),
        "repo": record.get("repo"),
        "pr_number": record.get("pr_number"),
        "started_at": started,
        "completed_at": completed,
        "duration_seconds": round(max(0.0, completed - started), 2),
        "critical": sum(1 for f in findings if f.get("severity") == "critical"),
        "warning": sum(1 for f in findings if f.get("severity") == "warning"),
        "info": sum(1 for f in findings if f.get("severity") == "info"),
        "agent_errors": sum(1 for r in results if r.get("error")),
        "repairs_verified": sum(1 for r in repairs if r.get("status") == "succeeded"),
        "repairs_total": len(repairs),
    }


# What list_reviews has read already: {file: (when it was written, summary)}. The files can be large.
_summaries: dict[Path, tuple[int, Optional[dict]]] = {}


def _summary(path: Path) -> tuple[int, Optional[dict]]:
    written = path.stat().st_mtime_ns
    known = _summaries.get(path)
    if known and known[0] == written:
        return known
    record = load_json(path)
    try:
        return written, summarize(record) if record and record.get("review_id") else None
    except (TypeError, AttributeError):  # an odd file: it must not hide the others
        return written, None


def list_reviews(limit: int = 50) -> list[dict]:
    """Newest first."""
    global _summaries
    root = _history_dir()
    found = {}
    for path in root.glob("*.json") if root and root.is_dir() else ():
        try:
            found[path] = _summary(path)
        except OSError:  # removed or in use
            continue
    _summaries = found
    reviews = [summary for _, summary in found.values() if summary]
    return sorted(reviews, key=lambda s: s["completed_at"], reverse=True)[: max(1, limit)]

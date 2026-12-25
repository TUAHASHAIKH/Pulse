"""
Pulse Orchestrator — Settings Store

Simple JSON-file-based persistence for user preferences.
Reads/writes from .pulse/settings.json in the project root.

Settings include:
  - fix_delivery: default fix delivery method (ask/local/pr_comment/branch)
  - auto_repair: whether to auto-repair critical findings
  - repair_max_attempts: max repair attempts per finding

This is NOT a database — just a single JSON file for user preferences.
For a production system, this would be a proper database.
"""

import json
from pathlib import Path
from typing import Any, Optional

from app.config import get_project_root
from app.utils.files import load_json, write_atomic
from app.utils.logger import setup_logger

logger = setup_logger("pulse.settings")

# Default settings
DEFAULTS = {
    "fix_delivery": "ask",        # ask | local | pr_comment | branch
    "auto_repair": True,          # auto-run repair on critical findings
    "repair_max_attempts": 3,     # max repair attempts per finding
    "auto_review_push": False,    # auto-review code before every git push
    "block_push": True,           # ask "Continue pushing? Y/n" after review
    "min_confidence_threshold": 0.6,
    "repair_min_confidence": 0.6,
    "max_findings_per_agent": 15,   # non-critical cap; criticals always kept
    "max_findings_per_file": 8,     # non-critical cap per file; criticals don't count toward it
    "strict_evidence_validation": True,
    "agent_timeout_seconds": 120,   # per reviewer agent; on timeout it reports an error
    "repair_concurrency": 2,        # repairs run in parallel sandboxes
    "llm_cache": True,              # reuse LLM replies for unchanged code (.pulse/cache/llm)
    "llm_cache_days": 7,
    "redact_secrets": True,         # replace credentials with placeholders before LLM calls
    "static_analysis": True,        # run ruff / bandit / secrets / parsers / eslint
}

CHOICES = {"fix_delivery": ("ask", "local", "pr_comment", "branch")}


def _get_settings_path() -> Path:
    """Get the path to the settings file."""
    project_root = get_project_root()
    if project_root:
        return Path(project_root) / ".pulse" / "settings.json"
    # Fallback to cwd
    return Path.cwd() / ".pulse" / "settings.json"


def is_valid(key: str, value: Any) -> bool:
    """Can the code behind this setting use the value? Settings Pulse doesn't know are kept."""
    if key not in DEFAULTS:
        return True
    if key in CHOICES:
        return value in CHOICES[key]
    if isinstance(DEFAULTS[key], bool):
        return isinstance(value, bool)
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def load_settings() -> dict:
    """
    Load settings from .pulse/settings.json.

    Returns defaults merged with the saved values. A value nobody can use
    (edited by hand, for example "two") must not break a review: the default stays.
    """
    path = _get_settings_path()
    saved = load_json(path)
    if saved is None:
        if path.exists():
            logger.warning(f"{path} can't be read, so the default settings are used")
        saved = {}
    return {**DEFAULTS, **{key: value for key, value in saved.items() if is_valid(key, value)}}


def save_settings(settings: dict) -> bool:
    """
    Save settings to .pulse/settings.json.

    Creates the .pulse directory if it doesn't exist.

    Returns:
        True if saved successfully, False otherwise.
    """
    settings_path = _get_settings_path()

    try:
        write_atomic(settings_path, json.dumps(settings, indent=2))
        logger.info(f"Settings saved to {settings_path}")
        return True

    except OSError as e:
        logger.error(f"Failed to save settings to {settings_path}: {e}")
        return False


def get_setting(key: str, default: Any = None) -> Any:
    """Get a single setting value."""
    settings = load_settings()
    return settings.get(key, default)


def update_setting(key: str, value: Any) -> bool:
    """Update a single setting and save."""
    settings = load_settings()
    settings[key] = value
    return save_settings(settings)

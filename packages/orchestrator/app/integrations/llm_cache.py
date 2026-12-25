"""
Pulse Orchestrator — LLM response cache

Re-reviewing an unchanged diff (a re-tried push, `pulse review` twice) should be
instant and free. Responses are cached on disk per project:

    .pulse/cache/llm/<aa>/<sha256>.json

Key = sha256(provider, model, temperature, max_tokens, system prompt, user message).
The user message is already secret-redacted when it reaches the cache, so no
credentials are written to disk. Any change to the code, prompt or model is a
cache miss. Truncated or unparseable replies are never cached.

Controls:
  settings.json  "llm_cache": true, "llm_cache_days": 7
  env            PULSE_LLM_CACHE=0 disables it (the eval harness does this)
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Optional

from app.utils.files import load_json, write_atomic
from app.utils.logger import setup_logger

logger = setup_logger("pulse.llm.cache")

CACHE_VERSION = 1
CLEAN_EVERY = 3600  # seconds
_cleaned = 0.0  # when expired replies were last removed


def cache_enabled() -> bool:
    if os.environ.get("PULSE_LLM_CACHE", "").strip().lower() in {"0", "false", "no", "off"}:
        return False
    from app.settings_store import get_setting
    return bool(get_setting("llm_cache", True))


def _cache_dir() -> Optional[Path]:
    try:
        from app.settings_store import _get_settings_path
        return _get_settings_path().parent / "cache" / "llm"
    except Exception:
        return None


def make_key(**parts: Any) -> str:
    blob = json.dumps({"v": CACHE_VERSION, **parts}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _path(key: str) -> Optional[Path]:
    root = _cache_dir()
    return root / key[:2] / f"{key}.json" if root else None


def _oldest() -> float:
    """Replies written before this moment are not used any more."""
    from app.settings_store import get_setting
    return time.time() - float(get_setting("llm_cache_days", 7)) * 86400


def _remove_expired(root: Path) -> None:
    """Code changes, so most old replies are never asked for again: `get` alone would leave them forever."""
    global _cleaned
    if time.time() - _cleaned < CLEAN_EVERY:
        return
    _cleaned = time.time()
    oldest = _oldest()
    for file in root.rglob("*.*"):
        try:
            if file.suffix in {".json", ".tmp"} and file.stat().st_mtime < oldest:
                file.unlink()
        except OSError:
            continue


def get(key: str) -> Optional[dict[str, Any]]:
    path = _path(key)
    if not path or not path.is_file():
        return None
    try:
        if path.stat().st_mtime < _oldest():
            path.unlink(missing_ok=True)
            return None
    except OSError:
        return None
    return load_json(path)


def put(key: str, data: dict[str, Any]) -> None:
    path = _path(key)
    if not path:
        return
    try:
        write_atomic(path, json.dumps(data, ensure_ascii=False))
        _remove_expired(path.parent.parent)
    except OSError as e:
        logger.debug(f"Could not write LLM cache entry: {e}")


def stats() -> dict[str, int]:
    """Number of cached replies and their total size on disk."""
    root = _cache_dir()
    files = list(root.rglob("*.json")) if root and root.is_dir() else []
    size = 0
    for f in files:
        try:
            size += f.stat().st_size
        except OSError:
            pass
    return {"entries": len(files), "bytes": size}


def clear() -> dict[str, int]:
    """Delete every cached reply. Returns what was removed."""
    root = _cache_dir()
    removed = {"entries": 0, "bytes": 0}
    if not root or not root.is_dir():
        return removed
    for f in root.rglob("*"):
        if f.is_file() and f.suffix in {".json", ".tmp"}:
            try:
                size = f.stat().st_size
                f.unlink()
                if f.suffix == ".json":
                    removed["entries"] += 1
                removed["bytes"] += size
            except OSError:
                pass
    for d in sorted((d for d in root.rglob("*") if d.is_dir()), reverse=True):
        try:
            d.rmdir()  # only removes folders that are now empty
        except OSError:
            pass
    logger.info(f"LLM cache cleared: {removed['entries']} entries")
    return removed

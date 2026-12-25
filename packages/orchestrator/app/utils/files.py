"""Read and write the small text files Pulse keeps, or gets from the user."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Optional

WAIT = 1.0  # seconds to wait for another program to let go of a file


def decode(data: bytes) -> str:
    """Windows editors add a BOM, and `echo x > file` in Windows PowerShell writes UTF-16."""
    encoding = "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    return data.decode(encoding, errors="replace")


def read_text(path: Path) -> str:
    return decode(path.read_bytes())


def inside(root: Path, path: str) -> Optional[Path]:
    """The file in the project, or None if the path leads out of it or into .git or .pulse."""
    target = (root / path).resolve()
    try:
        parts = target.relative_to(root.resolve()).parts
    except ValueError:
        return None
    return None if not parts or parts[0] in (".git", ".pulse") else target


def load_json(path: Path, shape: type = dict) -> Any:
    """What a JSON file holds, or None if it is missing, broken or not a `shape`."""
    try:
        data = json.loads(read_text(path))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, shape) else None


def write_atomic(path: Path, text: str) -> None:
    """
    Readers get the old file or the new one, never half of it. Windows refuses to
    replace a file that another program is reading, so that is tried for a moment.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    # one name per writer: two of them must not share a temporary file
    tmp = path.with_name(f".{path.name}.{os.getpid()}-{threading.get_ident()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8", newline="\n")
        give_up = time.monotonic() + WAIT
        while True:
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if time.monotonic() > give_up:
                    raise
                time.sleep(0.02)
    finally:
        tmp.unlink(missing_ok=True)

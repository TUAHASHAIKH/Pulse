"""Find the file in the repository that a live app calls /app/src/cart.js."""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath

from app.heal.git_code import HealError

_SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__"}


def _shared_end(a: tuple[str, ...], b: tuple[str, ...]) -> int:
    count = 0
    for x, y in zip(reversed(a), reversed(b)):
        if x != y:
            break
        count += 1
    return count


def locate(folder: Path, live_path: str, line: int) -> tuple[str, str]:
    """(path in the repository, text of the line). Refuses to guess."""
    live = PurePosixPath(live_path.replace("\\", "/")).parts
    found: list[tuple[bool, int, str]] = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in _SKIP]
        if live[-1] in files:
            path = (Path(root) / live[-1]).relative_to(folder).as_posix()
            parts = PurePosixPath(path).parts
            shared = _shared_end(live, parts)
            found.append((shared == len(parts), shared, path))  # the whole path matching is best
    if not found:
        raise HealError(
            f"{live_path} is not in the repository. It may be generated from other files, or belong to another repository."
        )
    found.sort(reverse=True)
    if len(found) > 1 and found[0][:2] == found[1][:2]:
        same = ", ".join(p for whole, n, p in found if (whole, n) == found[0][:2])
        raise HealError(f"{live_path} could be any of these files: {same}. Point --code at the app's own repository.")
    file = found[0][2]
    lines = (folder / file).read_text(encoding="utf-8", errors="replace").splitlines()
    if not 1 <= line <= len(lines):
        raise HealError(f"The crash was on line {line}, but {file} has only {len(lines)} lines: this is not the code that crashed.")
    return file, lines[line - 1].strip()

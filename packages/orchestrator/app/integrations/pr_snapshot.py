"""
Pulse Orchestrator — The code of a pull request

A pull request is usually not what is checked out on this machine, so its fixes
must not be written and tested against the local copy. This downloads the
repository at the reviewed commit into a temporary folder, removed afterwards.

The snapshot is untrusted: it is only read, patched and copied into the Docker
sandbox. Never run a tool inside it on the host (ESLint, for example, executes
the project's own config file).
"""

from __future__ import annotations

import asyncio
import shutil
import tarfile
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from typing import AsyncIterator, Optional

from app.integrations.github_client import github_client
from app.utils.logger import setup_logger

logger = setup_logger("pulse.pr_snapshot")

MAX_ARCHIVE_BYTES = 200 * 1024 * 1024
MAX_TOTAL_BYTES = 500 * 1024 * 1024
MAX_FILES = 50_000


def extract_archive(archive: Path, dest: Path) -> int:
    """
    Unpack GitHub's tar.gz without its top folder. Returns the number of files.

    Only regular files inside `dest` are written: links and paths that would
    leave the folder are skipped, and an oversized archive is refused.
    """
    root = dest.resolve()
    count = total = 0
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            parts = PurePosixPath(member.name).parts[1:]
            if not member.isfile() or not parts:
                continue
            target = root.joinpath(*parts).resolve()
            if not target.is_relative_to(root) or ".git" in parts:
                continue
            count += 1
            total += member.size
            if count > MAX_FILES or total > MAX_TOTAL_BYTES:
                raise RuntimeError("the repository is too large to unpack")
            source = tar.extractfile(member)
            if source is None:
                continue
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                with source, open(target, "wb") as out:
                    shutil.copyfileobj(source, out)
            except OSError as e:  # e.g. a name Windows does not allow
                logger.debug(f"Skipped {member.name}: {e}")
    return count


@asynccontextmanager
async def pr_snapshot(repo: str, pr_number: int, sha: Optional[str] = None) -> AsyncIterator[tuple[str, str]]:
    """Yields (folder, commit) with the pull request's code. Raises if it can't be fetched."""
    folder = Path(tempfile.mkdtemp(prefix="pulse-pr-"))
    try:
        sha = sha or await github_client.fetch_pr_head_sha(repo, pr_number)
        archive = folder / "repo.tar.gz"
        await github_client.download_archive(repo, sha, archive, MAX_ARCHIVE_BYTES)
        code = folder / "code"
        code.mkdir()
        count = await asyncio.to_thread(extract_archive, archive, code)
        archive.unlink(missing_ok=True)
        logger.info(f"Downloaded {count} file(s) of {repo}#{pr_number} at {sha[:7]}")
        yield str(code), sha
    finally:
        shutil.rmtree(folder, ignore_errors=True)

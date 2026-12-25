"""The code of one release, from the project's git history, and a branch with its fix."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional

from app.integrations.pr_snapshot import extract_archive
from app.validation.patches import DoesNotFit, fit

_COMMIT = re.compile(r"[0-9a-fA-F]{7,64}")
DIFF_LIMIT = 12_000


class HealError(Exception):
    """Why this incident can't be repaired, in words for the owner."""


@dataclass
class ReleaseCode:
    folder: Path        # a copy of the code
    repo: Path
    commit: str
    subject: str        # first line of the commit message
    assumed: bool       # the release didn't say its commit, so this is the current one


def _git(repo: Path, *args: str, text: Optional[str] = None, env: Optional[dict] = None) -> str:
    result = subprocess.run(
        ["git", "-c", "core.autocrlf=false", *args],
        cwd=repo, input=text.encode("utf-8") if text is not None else None, capture_output=True,
        env={**os.environ, **(env or {})}, timeout=120,
    )
    if result.returncode:
        raise HealError(result.stderr.decode("utf-8", errors="replace").strip()[:400] or f"git {args[0]} failed")
    return result.stdout.decode("utf-8", errors="replace").strip()


def _find(repo: Path, commit: Optional[str]) -> tuple[str, bool]:
    if not commit:
        return _git(repo, "rev-parse", "HEAD"), True
    if not _COMMIT.fullmatch(commit):  # it comes from an image label: never pass anything else to git
        raise HealError("The release's commit label is not a commit id.")
    try:
        return _git(repo, "rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}"), False
    except HealError:
        raise HealError(f"Commit {commit[:12]} is not in {repo}. Fetch it first, or name the right folder with --code.") from None


@contextmanager
def release_code(project: Path, commit: Optional[str]) -> Iterator[ReleaseCode]:
    if not project.is_dir():
        raise HealError(f"There is no folder {project}.")
    try:
        repo = Path(_git(project, "rev-parse", "--show-toplevel"))
    except (HealError, FileNotFoundError):
        raise HealError(f"{project} is not a git repository, so Pulse can't find the code that crashed.") from None
    sha, assumed = _find(repo, commit)
    temp = Path(tempfile.mkdtemp(prefix="pulse-heal-"))
    try:
        archive, folder = temp / "code.tar.gz", temp / "code"
        folder.mkdir()
        _git(repo, "archive", "--format=tar.gz", "--prefix=code/", f"--output={archive}", sha)
        extract_archive(archive, folder)
        yield ReleaseCode(folder, repo, sha, _git(repo, "log", "-1", "--format=%s", sha), assumed)
    finally:
        shutil.rmtree(temp, ignore_errors=True)


def what_changed(code: ReleaseCode, before: Optional[str]) -> str:
    """The changes that came with the release: since the last good one, or in its own commit."""
    try:
        if before and _COMMIT.fullmatch(before):
            return _git(code.repo, "diff", before, code.commit)[:DIFF_LIMIT]
        return _git(code.repo, "show", "--format=", code.commit)[:DIFF_LIMIT]
    except HealError:
        return ""  # only a hint for the repair agent


def create_branch(code: ReleaseCode, name: str, patch: str, message: str, new_files: Optional[dict[str, str]] = None) -> str:
    """
    Commit the patch, and any new files, on top of the crashed release, on a new local branch.
    Uses a separate index, so the owner's branch, files and staged changes stay as they are.
    """
    with tempfile.TemporaryDirectory(prefix="pulse-index-") as temp:
        env = {"GIT_INDEX_FILE": str(Path(temp) / "index")}
        _git(code.repo, "read-tree", code.commit, env=env)
        try:
            _git(code.repo, "apply", "--cached", "-", text=patch.rstrip("\n") + "\n", env=env)
        except HealError:
            _apply_loosely(code, patch, env)
        for path, content in (new_files or {}).items():
            blob = _git(code.repo, "hash-object", "-w", "--stdin", text=content)
            _git(code.repo, "update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", env=env)
        tree = _git(code.repo, "write-tree", env=env)
    commit = _git(code.repo, "commit-tree", tree, "-p", code.commit, text=message)
    for suffix in ("", *(f"-{n}" for n in range(2, 100))):
        if not _git(code.repo, "for-each-ref", f"refs/heads/{name}{suffix}", f"refs/remotes/origin/{name}{suffix}"):
            _git(code.repo, "branch", name + suffix, commit)
            return name + suffix
    raise HealError(f"There are too many branches named {name}.")


def _apply_loosely(code: ReleaseCode, patch: str, env: dict) -> None:
    """For a patch whose line numbers are off, which the sandbox accepts as well."""
    try:
        contents = fit(patch, code.folder).contents
    except DoesNotFit as e:
        raise HealError(f"The fix does not fit the code that crashed: {e}") from e
    for file, content in contents.items():
        (code.folder / file).parent.mkdir(parents=True, exist_ok=True)
        (code.folder / file).write_bytes(content)
        entry = _git(code.repo, "ls-files", "--stage", "--", file, env=env)
        mode = entry.split()[0] if entry else "100644"
        blob = _git(code.repo, "hash-object", "-w", str(code.folder / file))
        _git(code.repo, "update-index", "--add", "--cacheinfo", f"{mode},{blob},{file}", env=env)

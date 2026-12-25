"""What changed in a project on this computer, as a diff."""

import subprocess
from pathlib import Path

from app.context.diff_parser import drop_files, is_noise
from app.utils.files import read_text

# Colours, other prefixes or an external program from the user's git settings would make the diff unreadable.
GIT_DIFF = [
    "git", "-c", "core.quotepath=off", "diff", "--relative",
    "--no-color", "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/",
]


def local_changes(folder: str) -> str:
    """
    The staged changes, or else everything that is not committed yet. Lock files
    and Pulse's own files are left out. Raises ValueError when git can't tell.
    """
    for what in ("--cached", "HEAD"):
        try:
            done = subprocess.run([*GIT_DIFF, what], cwd=folder, capture_output=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise ValueError(f"git could not be started in {folder}: {e}")
        if done.returncode != 0 and what == "--cached":  # HEAD also fails before the first commit
            raise ValueError(f"{folder} is not a git repository.")
        diff, _, _ = drop_files(done.stdout.decode("utf-8", errors="replace"), [], is_noise)
        if diff.strip():
            return diff
    return ""


def push_hook_installed(root: str) -> bool:
    """Whether `git push` in this project starts Pulse: from the hook of Pulse, or a line in another one."""
    try:
        where = subprocess.run(["git", "rev-parse", "--git-path", "hooks/pre-push"], cwd=root, capture_output=True, text=True, timeout=10)
        return where.returncode == 0 and "pulse review --push" in read_text(Path(root) / where.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        return False

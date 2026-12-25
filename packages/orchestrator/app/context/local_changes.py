"""What changed in a project on this computer, as a diff."""

import subprocess

from app.context.diff_parser import drop_files, is_noise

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

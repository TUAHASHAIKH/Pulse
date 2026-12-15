import re
import subprocess

BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,100}$")


def last_commits(branch: str, count: int = 5) -> list[str]:
    if not BRANCH_RE.fullmatch(branch) or branch.startswith("-"):
        raise ValueError(f"invalid branch name: {branch!r}")
    result = subprocess.run(
        ["git", "log", f"-{int(count)}", "--format=%h %s", branch, "--"],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    return result.stdout.splitlines()

"""
Repair the crash in a GitHub issue and answer there.

This is what the GitHub workflow runs. The fix is pushed to its own branch with
a draft pull request; merging is left to a person.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from app.heal.git_code import HealError, _git
from app.heal.healer import Repair, heal
from app.integrations.github_issues import GitHub, GitHubError, plain, read_incident

PROOF = {
    "test": "✅ **Verified.** Pulse wrote a test that failed with this crash. It passes with the fix, and no other test broke.",
    "own": "✅ **Verified.** The app's own tests failed with this crash. They pass with the fix.",
    "weak": "⚠️ **Not proven.** All tests pass with the fix, but none of them shows this crash. Check it yourself.",
    "none": "⚠️ **Not verified.** The fix fits the code, but no test could confirm it. Check it yourself.",
}


def _proof(repair: Repair) -> str:
    if repair.status != "succeeded":
        return PROOF["none"]
    if not repair.crash_reproduced:
        return PROOF["weak"]
    return PROOF["test" if repair.crash_test else "own"]


def _base(folder: Path, commit: str, default: str) -> str:
    """The branch that the broken release came from: the default one if it has the commit."""
    found = _git(folder, "for-each-ref", f"--contains={commit}", "--format=%(refname:lstrip=3)", "refs/remotes/origin").splitlines()
    branches = [b for b in found if b != "HEAD" and not b.startswith("pulse/")]
    return default if default in branches else (branches or [""])[0]


def _deliver(github: GitHub, folder: Path, number: int, repair: Repair, default: str) -> str:
    """Push the branch, open the pull request, and return the answer for the issue."""
    try:
        _git(folder, "push", "origin", f"refs/heads/{repair.branch}")
    except HealError as e:
        return f"{_proof(repair)}\n\nBut the fix could not be pushed: {plain(str(e))}\n\n```diff\n{plain(repair.patch.strip())}\n```"
    base = _base(folder, repair.commit, default)
    about = f"{_proof(repair)}\n\n{plain(repair.explanation)}"
    if not base:
        return f"{about}\n\nThe fix is on the branch `{repair.branch}`."
    text = (
        f"{about}\n\n"
        + (f"New test: `{repair.crash_test}`\n\n" if repair.crash_test else "")
        + f"Fixes #{number}. Pulse never merges: please review this before you do."
    )
    subject = f"Fix the live crash in {repair.file}:{repair.line}"
    try:
        url = github.open_pull_request(subject, text, repair.branch, base)["html_url"]
        return f"{about}\n\nReview it here: {url}"
    except GitHubError as e:
        compare = f"https://github.com/{github.repo}/compare/{base}...{repair.branch}?expand=1"
        return f"{about}\n\nThe pull request could not be opened ({plain(str(e))}). Open it yourself: {compare}"


async def heal_issue(github: GitHub, number: int, project: Path, folder: Path, say: Callable[[str], None], report: Callable[[Repair], object], check_key: Callable[[], str]) -> int:
    """0 when the issue got an answer, also when that answer is "no fix"."""
    default = github.require_private().get("default_branch", "main")
    incident = read_incident(github.issue(number))
    say(f"Incident    {incident.id}  ({incident.app}), from issue {number}")
    say(f"Problem     {incident.title}")
    try:
        say(f"AI          {check_key()}, with your key")
        repair = await heal(project, folder, incident, say)
    except HealError as e:
        github.comment(number, f"Pulse can't repair this: {plain(str(e))}")
        raise
    report(repair)
    if repair.branch:
        answer = _deliver(github, folder, number, repair, default)
    else:
        why = repair.test_output.splitlines()[0] if repair.test_output else repair.explanation
        answer = f"❌ **No fix.** Pulse tried {repair.attempts} time{'' if repair.attempts == 1 else 's'}. This one needs a person.\n\n{plain(why)}"
    github.comment(number, answer)
    say(f"Answered in issue {number}.")
    return 0

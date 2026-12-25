"""`pulse heal` runs this: python -m app.heal [incident] [--code folder]"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from app.heal.from_issue import heal_issue
from app.heal.git_code import HealError
from app.heal.healer import Repair, choose, heal
from app.integrations.github_issues import GitHub, GitHubError, own_token


def _say(text: str = "") -> None:
    print(text, flush=True)


def require_own_key() -> str:
    """
    Only a key the owner set for this project: from `pulse init` or the environment.
    Pulse can also read one from a .env file, but a repair must not spend a key
    that happens to be lying around.
    """
    from app.config import settings  # also copies .pulse/config.json into the environment
    if not os.environ.get("LLM_API_KEY", "").strip():
        if os.environ.get("GITHUB_ACTIONS"):
            raise HealError("No AI key. Add your own as the secret PULSE_AI_KEY in this repository's settings, then reopen this issue.")
        raise HealError(settings.config_problem or "No AI key is set for this project. Run `pulse init` here and enter your own key.")
    # The provider and model belong to the key: don't mix it with those of a .env file
    settings.llm_api_key = os.environ["LLM_API_KEY"].strip()
    settings.llm_provider = os.environ.get("LLM_PROVIDER") or "anthropic"
    settings.llm_model = os.environ.get("LLM_MODEL") or ""
    return settings.llm_provider


def report(repair: Repair, code_folder: Path, stays_here: bool = True) -> int:
    _say()
    if repair.status == "succeeded" and repair.crash_test:
        _say("VERIFIED    Pulse's new test failed with this crash before the fix and passes with it. No other test broke.")
    elif repair.status == "succeeded" and repair.crash_reproduced:
        _say("VERIFIED    The tests failed with this crash before the fix, and all pass with it.")
    elif repair.status == "succeeded":
        _say("NOT PROVEN  All tests pass with the fix, but none of them shows this crash.")
    elif repair.status == "unverified":
        _say("UNVERIFIED  The fix fits the code, but no test could confirm it.")
    else:
        _say(f"NO FIX      {repair.test_output.splitlines()[0] if repair.test_output else repair.explanation}")
        return 1
    _say(f"What        {repair.explanation}")
    _say()
    _say(repair.patch.strip())
    _say()
    if repair.crash_test:
        _say(f"New test    {repair.crash_test}")
        _say(repair.crash_test_code.strip())
        _say()
    if repair.branch and stays_here:
        _say(f"Branch      {repair.branch}  (on this computer only; nothing was pushed or merged)")
        _say(f"Look at it  git -C \"{code_folder}\" show {repair.branch}")
    return 0


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(prog="pulse heal", description="Write and test a fix for a crash that Guard saved")
    parser.add_argument("incident", nargs="?", help="incident id (default: the newest one that needs a code fix)")
    parser.add_argument("--code", help="the app's git repository (default: this folder)")
    parser.add_argument("--issue", type=int, help="repair the crash in this GitHub issue, and open a pull request")
    parser.add_argument("--github", metavar="OWNER/NAME", help="the private repository with that issue")
    args = parser.parse_args()
    if bool(args.issue) != bool(args.github) or (args.issue and args.incident):
        parser.error("--issue and --github go together, without an incident id")

    project = Path(os.environ.get("PULSE_PROJECT_ROOT") or Path.cwd())
    code_folder = (project / args.code).resolve() if args.code else project
    try:
        if args.issue:
            github = GitHub(args.github, own_token())
            return asyncio.run(heal_issue(
                github, args.issue, project, code_folder, _say, lambda r: report(r, code_folder, stays_here=False), require_own_key,
            ))
        incident = choose(project, args.incident)
        _say(f"Incident    {incident.id}  ({incident.app})")
        _say(f"Problem     {incident.title}")
        _say(f"AI          {require_own_key()}, with your key")
        return report(asyncio.run(heal(project, code_folder, incident, _say)), code_folder)
    except (HealError, GitHubError) as e:
        _say(f"Can't repair this: {e}")
        return 2
    except KeyboardInterrupt:
        _say("Stopped.")
        return 130


if __name__ == "__main__":
    sys.exit(main())

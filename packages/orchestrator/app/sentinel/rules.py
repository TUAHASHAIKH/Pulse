"""The fixed rules: which action fits a problem. The same problem always gets the same answer."""

from __future__ import annotations

from typing import Optional

from app.sentinel.models import Action, Decision, Kind, Problem, Release

RECENT_RELEASE = 15 * 60  # a problem this soon after a release is blamed on it
_CODE_FAULTS = {Kind.CRASH_LOOP, Kind.STOPPED, Kind.REPEATED_ERROR}


def is_recent(problem: Problem, release: Release) -> bool:
    return not release.restored and 0 <= problem.since - release.created_at <= RECENT_RELEASE


def needs_code_fix(problem: Problem) -> bool:
    return problem.kind == Kind.MEMORY_LEAK or (problem.kind in _CODE_FAULTS and problem.error is not None)


def _go_back(why: str, problem: Problem, release: Release, last_good: Optional[Release]) -> Decision:
    fix = needs_code_fix(problem)
    if release.database_change:
        return Decision(action=Action.REPORT, reason=f"{why} It also changed the database, so older code may not fit.", needs_code_fix=fix)
    if last_good is None:
        return Decision(action=Action.REPORT, reason=f"{why} Guard has not seen a good release to go back to.", needs_code_fix=fix)
    return Decision(action=Action.ROLL_BACK, reason=why, target=last_good, needs_code_fix=fix)


def decide(problem: Problem, release: Release, last_good: Optional[Release], running: bool = False) -> Decision:
    fix = needs_code_fix(problem)
    if problem.kind == Kind.OUT_OF_MEMORY and running:
        return Decision(action=Action.WAIT, reason="It has already been started again.")
    if problem.kind in (Kind.OUT_OF_MEMORY, Kind.MEMORY_LEAK):
        return Decision(action=Action.RESTART, reason="A restart frees the memory.", needs_code_fix=fix)
    if problem.kind == Kind.UNHEALTHY:
        return Decision(action=Action.RESTART, reason="The app is running but not answering.")
    if release.restored:
        return Decision(action=Action.REPORT, reason="Guard already went back to this release, so the cause may be elsewhere.", needs_code_fix=fix)
    if problem.kind == Kind.BAD_CONFIG:
        return _go_back("The release is missing a setting.", problem, release, last_good)
    if is_recent(problem, release):
        return _go_back("It began soon after a new release.", problem, release, last_good)
    return Decision(
        action=Action.REPORT,
        reason="There is no recent release to blame, so an older one may fail too.",
        needs_code_fix=fix,
    )


def after_failure(tried: Action, problem: Problem, release: Release, last_good: Optional[Release]) -> Decision:
    """The app still has a problem after an action. One more step at most, then a person."""
    restarted = tried in (Action.RESTART, Action.WAIT)
    if restarted and is_recent(problem, release):
        return _go_back("The restart did not help, and the release is new.", problem, release, last_good)
    done = "restart" if restarted else "rollback"
    return Decision(action=Action.REPORT, reason=f"The {done} did not help.", needs_code_fix=needs_code_fix(problem))

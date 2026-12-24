"""The fixed rules: which action fits a problem. The same problem always gets the same answer."""

from __future__ import annotations

from typing import Optional

from app.sentinel.models import Action, Decision, Kind, Problem, Release

RECENT_RELEASE = 15 * 60  # a problem this soon after a release is blamed on it
_CODE_FAULTS = {Kind.CRASH_LOOP, Kind.STOPPED, Kind.REPEATED_ERROR}


def is_recent(problem: Problem, release: Release) -> bool:
    return 0 <= problem.since - release.created_at <= RECENT_RELEASE


def decide(problem: Problem, release: Release, last_good: Optional[Release]) -> Decision:
    recent = is_recent(problem, release)
    code_fix = problem.kind == Kind.MEMORY_LEAK or (problem.kind in _CODE_FAULTS and problem.error is not None)

    if problem.kind in (Kind.OUT_OF_MEMORY, Kind.MEMORY_LEAK):
        return Decision(action=Action.RESTART, reason="A restart frees the memory.", needs_code_fix=code_fix)
    if problem.kind == Kind.UNHEALTHY:
        return Decision(action=Action.RESTART, reason="The app is running but not answering.")
    if problem.kind == Kind.BAD_CONFIG or recent:
        why = "The release is missing a setting." if problem.kind == Kind.BAD_CONFIG else "It began soon after a new release."
        if last_good is None:
            return Decision(action=Action.REPORT, reason=f"{why} Guard has not seen a good release to go back to.", needs_code_fix=code_fix)
        return Decision(action=Action.ROLL_BACK, reason=why, target=last_good, needs_code_fix=code_fix)
    return Decision(
        action=Action.REPORT,
        reason="There is no recent release to blame, so an older one may fail too.",
        needs_code_fix=code_fix,
    )

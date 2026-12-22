from typing import TypedDict, List, Any
import operator
from typing_extensions import Annotated
from app.models.agent_models import AgentResult, RepairResult


def _results_reducer(existing: List[AgentResult], new: List[AgentResult]) -> List[AgentResult]:
    """
    Custom reducer for the results list.

    - If any item in `new` has `_dedup_replace` attribute set to True,
      treat the entire `new` list as a full replacement (from dedup node).
    - Otherwise, append (normal agent fan-in behavior).
    """
    if new and getattr(new[0], "_dedup_replace", False):
        for r in new:
            try:
                delattr(r, "_dedup_replace")
            except Exception:
                pass
        return list(new)
    return list(existing) + list(new)


class ReviewState(TypedDict, total=False):
    """
    State shared across all nodes in the LangGraph execution.
    """
    diff: str
    changed_files: List[str]
    project_root: str
    code_root: str        # where the reviewed code is, when it isn't project_root (pull requests)
    repair_blocked: str   # why nothing may be repaired (the pull request's code is unavailable)
    file_context: str
    parsed_hunks: dict
    static_findings: List[dict]   # StaticFinding.to_dict() results
    static_report: dict
    results: Annotated[List[AgentResult], _results_reducer]
    active_agents: List[str]
    repair_results: Annotated[List[RepairResult], operator.add]

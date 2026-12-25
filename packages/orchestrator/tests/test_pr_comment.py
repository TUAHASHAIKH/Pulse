"""The comment Pulse writes on a pull request: honest, complete, and safe to post."""

from app.agents.formatter import format_as_github_comment
from app.models.agent_models import AgentResult, Finding, RepairResult, RepairStatus


def finding(**changes):
    return Finding(**{"file": "app.py", "line": 3, "severity": "critical", "category": "bug", "title": "A bug", "explanation": "It fails", **changes})


def repair(status, **changes):
    return RepairResult(**{"finding_index": 0, "finding_title": "A bug", "finding_file": "app.py", "status": status, **changes})


FAILED = AgentResult(agent_name="security", error="Security Agent failed: 401 invalid key\nlong trace")


def test_a_review_that_failed_is_not_called_clean():
    body = format_as_github_comment([FAILED])
    assert "looks good" not in body and "No issues found" not in body
    assert "did not finish" in body and "401 invalid key" in body and "long trace" not in body
    assert "Reviewed by Pulse Security Agent" not in body


def test_a_missing_agent_is_mentioned_next_to_the_findings():
    body = format_as_github_comment([FAILED, AgentResult(agent_name="code_quality", findings=[finding()])])
    assert "A bug" in body and "did not finish" in body
    assert "Reviewed by Pulse Code Quality Agent" in body


def test_nothing_to_review_is_said():
    assert "Nothing to review" in format_as_github_comment([])

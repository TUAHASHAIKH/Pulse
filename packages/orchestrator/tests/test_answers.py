"""Odd values in an AI's answer must not lose a finding or a repair."""

import asyncio

import pytest

from app.agents import repair_agent
from app.agents.base_reviewer import BaseReviewer
from app.graph import builder
from app.models.agent_models import AgentResult, Finding, RepairResult, RepairStatus
from app.utils.answers import as_confidence, as_line, as_text

RAW = {"file": "a.py", "line": 3, "severity": "critical", "category": "bug", "title": "T", "explanation": "E"}


@pytest.mark.parametrize("odd, field, value", [
    ({"suggested_fix": None}, "suggested_fix", ""), ({"evidence": ["a", "b"]}, "evidence", "a\nb"), ({"explanation": None}, "explanation", ""),
    ({"line": "42-45"}, "line", 42), ({"line": None}, "line", 0), ({"line": "L7"}, "line", 7), ({"line": 12.0}, "line", 12),
    ({"confidence": "high"}, "confidence", 0.9), ({"confidence": 85}, "confidence", 0.85), ({"confidence": None}, "confidence", 0.8),
    ({"severity": None}, "severity", "warning"), ({"severity": "Critical "}, "severity", "critical"), ({"title": None}, "title", "Untitled finding"),
    ({"file": None}, "file", "unknown"), ({"category": 7}, "category", "7"),
])
def test_an_odd_value_keeps_the_finding(odd, field, value):
    [found], _ = BaseReviewer("security", "x")._parse_findings({"findings": [{**RAW, **odd}], "summary": None})
    assert getattr(found, field) == value


def test_what_can_not_be_read_is_counted():
    filtered = {}
    found, _ = BaseReviewer("security", "x")._parse_findings({"findings": ["just text", RAW]}, filtered)
    assert len(found) == 1 and filtered == {"unreadable": 1}


def test_values():
    assert as_text({"a": "é"}) == '{"a": "é"}' and as_text(None, "x") == "x"
    assert as_line(-3) == 0 and as_line(True) == 0
    assert as_confidence("90%", 0.5) == 0.9 and as_confidence("?", 0.5) == 0.5 and as_confidence(float("nan"), 0.5) == 0.5 and as_confidence(-1, 0.5) == 0


@pytest.mark.parametrize("odd", [{"patch": None}, {"explanation": None}, {"files_modified": None}, {"patch": ["--- a/a", "+++ b/a"]}, {"confidence": "low"}])
def test_an_odd_repair_answer_has_the_right_types(odd):
    patch, explanation, confidence, files = repair_agent._parse_repair_response({"patch": "p", "explanation": "e", "confidence": 1, "files_modified": ["a", 1], **odd})
    assert isinstance(patch, str) and isinstance(explanation, str) and 0 <= confidence <= 1 and all(isinstance(f, str) for f in files)


def test_one_broken_repair_keeps_the_review_and_the_other_fixes(monkeypatch, tmp_path):
    async def repair(finding, finding_index, **_):
        if finding.file == "bad.py":
            raise TypeError("odd answer")
        return RepairResult(finding_index=finding_index, finding_file=finding.file, status=RepairStatus.SUCCEEDED)

    async def quiet(*_):
        pass

    monkeypatch.setattr(builder, "run_repair", repair)
    monkeypatch.setattr(builder, "emit_event", quiet)
    monkeypatch.setattr(builder, "get_setting", lambda key, default=None: default)
    findings = [Finding(**{**RAW, "file": f, "confidence": 0.9}) for f in ("bad.py", "good.py")]
    state = {"results": [AgentResult(agent_name="security", findings=findings)], "diff": "", "changed_files": [], "project_root": str(tmp_path)}
    bad, good = asyncio.run(builder.repair_node(state))["repair_results"]
    assert bad.status == RepairStatus.FAILED and "odd answer" in bad.error and bad.finding_index == 0
    assert good.status == RepairStatus.SUCCEEDED and good.finding_index == 1

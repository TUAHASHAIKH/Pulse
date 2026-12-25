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

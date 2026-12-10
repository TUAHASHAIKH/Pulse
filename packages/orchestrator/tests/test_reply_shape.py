"""A wrapped or odd-shaped reply must never turn into a silent 'no findings'."""

import pytest

from app.agents import code_quality_agent
from app.integrations.llm_client import unwrap_reply
from app.models.agent_models import Finding, Severity
from app.validation.finding_filters import apply_post_parse_filters

ONE = {"file": "a.js", "line": 1, "severity": "warning", "category": "bug",
       "title": "t", "explanation": "", "confidence": 0.9}


def test_unwrap_reply_removes_wrapper_layers():
    assert unwrap_reply({"input": {"findings": [ONE]}}) == {"findings": [ONE]}
    assert unwrap_reply({"parameters": {"result": {"findings": []}}}) == {"findings": []}
    assert unwrap_reply({"input": '{"findings": []}'}) == {"findings": []}


def test_unwrap_reply_leaves_real_answers_alone():
    real = {"findings": [ONE], "summary": "x"}
    assert unwrap_reply(real) is real
    assert unwrap_reply({"patch": "diff"}) == {"patch": "diff"}
    assert unwrap_reply([ONE]) == [ONE]


def test_wrapped_reply_is_parsed():
    findings, _ = code_quality_agent._reviewer._parse_findings({"input": {"findings": [ONE], "summary": "s"}})
    assert len(findings) == 1


def test_reply_without_findings_is_an_error_not_clean():
    with pytest.raises(ValueError):
        code_quality_agent._reviewer._parse_findings({"file": "a.js", "issues": [ONE]})


def test_criticals_do_not_use_up_the_per_agent_budget():
    def f(sev, i):
        return Finding(file=f"f{i}.js", line=1, severity=sev, category="bug",
                       title=f"{sev.value}{i}", explanation="", confidence=0.9)
    findings = [f(Severity.CRITICAL, i) for i in range(10)] + [f(Severity.WARNING, i) for i in range(15)]
    stats = {}
    assert len(apply_post_parse_filters(findings, "security", stats)) == 25
    assert stats == {}

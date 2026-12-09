"""
An unusable LLM reply must never look like a clean review.

Before: unparseable / truncated JSON → zero findings, no error → user sees ✅.
After:  retry once; if still unusable → AgentResult.error is set.
"""

import asyncio

from app.agents.base_reviewer import BaseReviewer
from app.integrations import llm_client as llm_module
from app.integrations.llm_client import LLMResponse
from app.models.agent_models import TokenUsage

DIFF = (
    "diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n"
    "@@ -0,0 +1,1 @@\n+eval(input())\n"
)


def _response(parsed, truncated=False) -> LLMResponse:
    return LLMResponse(
        content="", parsed_json=parsed, token_usage=TokenUsage(),
        model="fake", duration_seconds=0.0, truncated=truncated,
    )


def _run_with_replies(monkeypatch, replies):
    calls = []

    async def fake_call(**kwargs):
        calls.append(kwargs)
        return replies[len(calls) - 1]

    monkeypatch.setattr(llm_module.llm_client, "call", fake_call)
    result = asyncio.run(BaseReviewer("security", "security").run(DIFF, ["app.py"]))
    return result, calls


def test_unparseable_twice_is_reported_as_error(monkeypatch):
    result, calls = _run_with_replies(monkeypatch, [_response(None), _response(None)])
    assert len(calls) == 2
    assert result.error and "not the same as a clean result" in result.error
    assert result.findings == []


def test_retry_recovers(monkeypatch):
    good = {"findings": [], "summary": "No security issues found."}
    result, calls = _run_with_replies(monkeypatch, [_response(None, truncated=True), _response(good)])
    assert len(calls) == 2
    assert "cut off" in calls[1]["user_message"]
    assert result.error is None


def test_good_reply_needs_no_retry(monkeypatch):
    good = {"findings": [], "summary": "No security issues found."}
    result, calls = _run_with_replies(monkeypatch, [_response(good)])
    assert len(calls) == 1
    assert result.error is None

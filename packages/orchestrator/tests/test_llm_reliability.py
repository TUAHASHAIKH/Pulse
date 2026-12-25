"""
An unusable LLM reply must never look like a clean review.

Before: unparseable / truncated JSON → zero findings, no error → user sees ✅.
After:  retry once; if still unusable → AgentResult.error is set.
"""

import asyncio

import pytest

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


def _costing(parsed, tokens):
    response = _response(parsed)
    response.token_usage = TokenUsage(input_tokens=tokens, output_tokens=1, model="m")
    return response


@pytest.mark.parametrize("second, error", [({"findings": []}, False), (None, True)])
def test_both_calls_are_counted(monkeypatch, second, error):
    """The user pays for the unusable answer too, also when the agent fails in the end."""
    result, _ = _run_with_replies(monkeypatch, [_costing(None, 100), _costing(second, 200)])
    assert bool(result.error) == error
    assert result.token_usage == TokenUsage(input_tokens=300, output_tokens=2, model="m")


def test_good_reply_needs_no_retry(monkeypatch):
    good = {"findings": [], "summary": "No security issues found."}
    result, calls = _run_with_replies(monkeypatch, [_response(good)])
    assert len(calls) == 1
    assert result.error is None


def test_daily_quota_is_not_retried(monkeypatch):
    """A tokens-per-day 429 must fail immediately with a clear message, not back off and retry."""
    from app.config import settings
    from app.integrations.llm_client import LLMClient

    monkeypatch.setattr(settings, "llm_api_key", "test")
    monkeypatch.setattr(settings, "llm_provider", "groq")
    client = LLMClient()
    attempts = []

    async def fake_groq(*args, **kwargs):
        attempts.append(1)
        raise Exception("Error code: 429 - Rate limit reached on tokens per day (TPD): Limit 200000")

    monkeypatch.setattr(client, "_call_groq", fake_groq)
    with pytest.raises(RuntimeError, match="quota exhausted"):
        asyncio.run(client.call("sys", "user"))
    assert len(attempts) == 1


def test_secrets_never_reach_the_provider(monkeypatch):
    """The provider sees placeholders; the caller gets the real values back."""
    from app.config import settings
    from app.integrations.llm_client import LLMClient

    key = "AKIA" + "Z7Q4" * 4
    monkeypatch.setattr(settings, "llm_api_key", "test")
    monkeypatch.setattr(settings, "llm_provider", "groq")
    client = LLMClient()
    sent = []

    async def fake_groq(system_prompt, user_message, *args, **kwargs):
        sent.append(user_message)
        # the model quotes the line it saw — placeholder included
        evidence = next(l for l in user_message.splitlines() if "AWS_KEY" in l)
        return _response({"findings": [{"evidence": evidence}]})

    monkeypatch.setattr(client, "_call_groq", fake_groq)
    resp = asyncio.run(client.call("sys", f'+AWS_KEY = "{key}"\n'))
    assert key not in sent[0] and "<REDACTED_SECRET_1>" in sent[0]
    assert key in resp.parsed_json["findings"][0]["evidence"]


def test_cache_serves_repeat_calls_and_stores_no_secrets(monkeypatch, tmp_path):
    from app.config import settings
    from app.integrations import llm_cache
    from app.integrations.llm_client import LLMClient

    monkeypatch.setenv("PULSE_LLM_CACHE", "1")
    monkeypatch.setattr(llm_cache, "_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(settings, "llm_api_key", "test")
    monkeypatch.setattr(settings, "llm_provider", "groq")
    client = LLMClient()
    calls = []
    key = "AKIA" + "Z7Q4" * 4

    async def fake_groq(system_prompt, user_message, *args, **kwargs):
        calls.append(user_message)
        return _response({"findings": [{"evidence": user_message.strip()}]})

    monkeypatch.setattr(client, "_call_groq", fake_groq)
    msg = f'+AWS_KEY = "{key}"\n'
    first = asyncio.run(client.call("sys", msg))
    second = asyncio.run(client.call("sys", msg))
    third = asyncio.run(client.call("sys", msg + "+changed = 1\n"))

    assert len(calls) == 2                       # 2nd served from cache, 3rd is new code
    assert second.cached and not first.cached
    assert key in second.parsed_json["findings"][0]["evidence"]   # restored for the caller
    on_disk = "".join(p.read_text(encoding="utf-8") for p in tmp_path.rglob("*.json"))
    assert key not in on_disk and "<REDACTED_SECRET_1>" in on_disk


def test_unusable_replies_are_not_cached(monkeypatch, tmp_path):
    from app.config import settings
    from app.integrations import llm_cache
    from app.integrations.llm_client import LLMClient

    monkeypatch.setenv("PULSE_LLM_CACHE", "1")
    monkeypatch.setattr(llm_cache, "_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(settings, "llm_api_key", "test")
    monkeypatch.setattr(settings, "llm_provider", "groq")
    client = LLMClient()

    async def fake_groq(*args, **kwargs):
        return _response(None)

    monkeypatch.setattr(client, "_call_groq", fake_groq)
    asyncio.run(client.call("sys", "+x = 1\n"))
    assert not list(tmp_path.rglob("*.json"))


def test_agent_timeout_reports_error_instead_of_hanging(monkeypatch):
    from app.agents import base_reviewer

    async def slow_call(**kwargs):
        await asyncio.sleep(5)

    monkeypatch.setattr(llm_module.llm_client, "call", slow_call)
    monkeypatch.setattr(
        base_reviewer, "get_setting",
        lambda k, d=None: 0.2 if k == "agent_timeout_seconds" else d,
    )
    import time
    t0 = time.monotonic()
    result = asyncio.run(BaseReviewer("security", "security").run(DIFF, ["app.py"]))
    assert time.monotonic() - t0 < 2
    assert result.error and "timed out" in result.error


# ---- reply shapes seen from Claude Sonnet 5.5 in the report-split pilot ----

def test_unwrap_drops_a_label_next_to_the_wrapper():
    from app.integrations.llm_client import unwrap_reply
    findings = {"findings": [{"file": "a.py", "line": 3}], "summary": "s"}
    assert unwrap_reply({"file": "a.py", "input": findings}) == findings
    assert unwrap_reply({"json": findings}) == findings
    assert unwrap_reply({"inputs": findings}) == findings
    assert unwrap_reply({"file": "a.py", "json": '{"findings": []}'}) == {"findings": []}


def test_unwrap_never_changes_a_real_answer():
    from app.integrations.llm_client import unwrap_reply
    real = {"findings": [], "summary": "clean"}
    assert unwrap_reply(real) == real
    # a label plus two other keys is not a wrapper
    odd = {"file": "a.py", "input": {}, "findings": []}
    assert unwrap_reply(odd) == odd


def test_labelled_wrapper_reply_is_parsed_not_failed():
    reviewer = BaseReviewer.__new__(BaseReviewer)
    findings, _ = reviewer._parse_findings({
        "file": "app.py",
        "input": {"findings": [{"file": "app.py", "line": 1, "severity": "critical",
                                "category": "code-injection", "title": "eval on input"}]},
    })
    assert len(findings) == 1 and findings[0].line == 1


def test_reviewers_send_a_findings_schema_to_anthropic(monkeypatch):
    from app.agents.base_reviewer import FINDINGS_SCHEMA
    from app.config import settings

    sent = {}

    class FakeMessages:
        async def create(self, **kwargs):
            sent.update(kwargs)
            from types import SimpleNamespace as NS
            return NS(
                content=[NS(type="tool_use", name="submit_result", input={"findings": []})],
                usage=NS(input_tokens=1, output_tokens=1), stop_reason="end_turn",
            )

    monkeypatch.setattr(settings, "llm_provider", "anthropic")
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    client = llm_module.llm_client
    monkeypatch.setattr(client, "_get_anthropic_client", lambda: type("C", (), {"messages": FakeMessages()})())
    monkeypatch.setattr(llm_module.llm_cache, "cache_enabled", lambda: False)
    resp = asyncio.run(client.call("sys", "user", result_schema=FINDINGS_SCHEMA))
    tool = sent["tools"][0]
    assert tool["input_schema"]["required"] == ["findings"]
    assert resp.parsed_json == {"findings": []}

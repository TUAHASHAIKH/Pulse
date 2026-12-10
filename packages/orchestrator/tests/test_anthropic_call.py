"""The Anthropic call must work on models that reject a forced tool_choice."""

import asyncio
from types import SimpleNamespace

from app.integrations import llm_client
from app.integrations.llm_client import (
    ANTHROPIC_MIN_MAX_TOKENS,
    LLMClient,
    _rejects_sampling,
)


class FakeMessages:
    def __init__(self):
        self.kwargs = None

    async def create(self, **kwargs):
        self.kwargs = kwargs
        block = SimpleNamespace(type="tool_use", name="submit_result", input={"findings": [], "summary": "ok"})
        return SimpleNamespace(content=[block], stop_reason="tool_use",
                               usage=SimpleNamespace(input_tokens=10, output_tokens=5))


def call(model):
    client = LLMClient()
    fake = FakeMessages()
    client._anthropic_client = SimpleNamespace(messages=fake)
    res = asyncio.run(client._call_anthropic("sys", "user", model, 0.1, 8192))
    return fake.kwargs, res


def test_tool_choice_is_never_forced():
    for model in ["claude-sonnet-5-5", "claude-opus-5-5", "claude-sonnet-4-6"]:
        kwargs, res = call(model)
        assert kwargs["tool_choice"] == {"type": "auto"}
        assert kwargs["tools"][0]["name"] == "submit_result"
        assert res.parsed_json == {"findings": [], "summary": "ok"}


def test_room_for_thinking():
    kwargs, _ = call("claude-sonnet-5-5")
    assert kwargs["max_tokens"] >= ANTHROPIC_MIN_MAX_TOKENS


def test_sampling_only_sent_to_models_that_accept_it():
    assert _rejects_sampling("claude-sonnet-5-5") and _rejects_sampling("claude-opus-5-5")
    assert _rejects_sampling("claude-haiku-5-5") and _rejects_sampling("claude-fable-5-2")
    assert not _rejects_sampling("claude-sonnet-4-6") and not _rejects_sampling("claude-haiku-4-5")
    assert "temperature" not in call("claude-opus-5-5")[0]
    assert call("claude-sonnet-4-6")[0]["temperature"] == 0.1


def test_default_anthropic_model_unchanged():
    assert llm_client.DEFAULT_MODELS["anthropic"] == "claude-sonnet-5-5"

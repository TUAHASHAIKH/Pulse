"""What the AI client does with refusals and odd answers. All providers here are fakes."""

import asyncio
import json
import types

import pytest

from app.agents import repair_agent
from app.config import settings
from app.integrations import llm_client as module
from app.integrations.llm_client import LLMClient
from app.models.agent_models import Finding, Severity


class Refused(Exception):
    def __init__(self, status, text):
        super().__init__(f"Error code: {status} - {text}")
        self.status_code = status


class APIConnectionError(Exception):
    pass


def ask(monkeypatch, *answers, provider="openai", model="gpt-x"):
    """Sends one question. `answers` are what the provider does each time. Gives (answer, requests)."""
    requests, queue = [], list(answers)

    async def create(**kwargs):
        requests.append(kwargs)
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, Exception):
            raise answer
        choice = types.SimpleNamespace(message=types.SimpleNamespace(content=json.dumps(answer)), finish_reason="stop")
        return types.SimpleNamespace(choices=[choice], usage=None)

    client = LLMClient()
    fake = types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))
    monkeypatch.setattr(client, "_get_openai_client", lambda: fake)
    monkeypatch.setattr(client, "_get_groq_client", lambda: fake)
    for name, value in {"llm_api_key": "test", "llm_provider": provider, "llm_model": model}.items():
        monkeypatch.setattr(settings, name, value)
    return lambda: (asyncio.run(client.call("Answer in JSON", "x")), requests)


@pytest.mark.parametrize("error, words", [
    (Refused(401, "Incorrect API key provided: sk-ab***wxyz"), "key was refused"),
    (Refused(400, "Your credit balance is too low to access the API"), "no credit left"),
    (Refused(404, "The model `gpt-x` does not exist or you do not have access to it"), "gpt-x"),
    (APIConnectionError("Connection error."), "internet connection"),
])
def test_the_error_says_what_to_do(monkeypatch, error, words):
    with pytest.raises(RuntimeError, match=words) as raised:
        ask(monkeypatch, error)()
    assert "sk-ab" not in str(raised.value)


def test_newer_openai_models_are_asked_in_their_way(monkeypatch):
    """They refuse max_tokens and temperature, so every review with them failed."""
    answer, requests = ask(
        monkeypatch,
        Refused(400, "Unsupported parameter: 'max_tokens' is not supported with this model. Use 'max_completion_tokens' instead."),
        Refused(400, "Unsupported value: 'temperature' does not support 0.0 with this model."),
        {"findings": []},
    )()
    assert answer.parsed_json == {"findings": []} and len(requests) == 3
    assert "max_tokens" not in requests[-1] and "temperature" not in requests[-1] and requests[-1]["max_completion_tokens"] > 0


def test_a_wrapped_answer_is_unwrapped_for_every_provider(monkeypatch):
    for provider in ("openai", "groq"):
        answer, _ = ask(monkeypatch, {"response": {"patch": "p", "confidence": 1}}, provider=provider)()
        assert answer.parsed_json == {"patch": "p", "confidence": 1}


def test_a_repair_does_not_wait_forever(monkeypatch):
    """A stuck request held up the whole review for half an hour."""
    async def silent(**kwargs):
        await asyncio.sleep(5)

    monkeypatch.setattr(module.llm_client, "call", silent)
    monkeypatch.setattr(module, "get_setting", lambda key, default=None: 0.02 if key == "agent_timeout_seconds" else default)
    finding = Finding(file="a.py", line=1, severity=Severity.WARNING, category="bug", title="t", explanation="", confidence=0.9)

    async def limited():
        return await asyncio.wait_for(repair_agent.generate_fix(finding, "+x"), 2)

    assert "took longer than" in asyncio.run(limited())["error"]

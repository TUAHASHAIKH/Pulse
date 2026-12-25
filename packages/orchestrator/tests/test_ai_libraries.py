"""The real AI libraries against a stand-in on this computer, so a version that breaks Pulse is noticed. No key is used."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.integrations import llm_client as module

ANSWER = {"findings": [{"title": "T"}], "summary": "S"}


def _reply(path, model):
    if path.endswith("/messages"):
        content = [{"type": "text", "text": "ok"}, {"type": "tool_use", "id": "t1", "name": "submit_result", "input": ANSWER}]
        return {"id": "m1", "type": "message", "role": "assistant", "model": model, "content": content,
                "stop_reason": "tool_use", "stop_sequence": None, "usage": {"input_tokens": 11, "output_tokens": 7}}
    message = {"role": "assistant", "content": json.dumps(ANSWER), "refusal": None}
    return {"id": "c1", "object": "chat.completion", "created": 1, "model": model,
            "choices": [{"index": 0, "finish_reason": "stop", "logprobs": None, "message": message}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}}


@pytest.fixture
def ask(monkeypatch):
    """Calls Pulse's client. The stand-in first gives the refusals, then it answers. Returns also what was asked last."""
    asked, refusals = [], []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            asked.append(request)
            status, body = refusals.pop(0) if refusals else (200, _reply(self.path, request["model"]))
            raw = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("ANTHROPIC_BASE_URL", address)
    monkeypatch.setenv("OPENAI_BASE_URL", f"{address}/v1")
    monkeypatch.setattr(module.settings, "llm_api_key", "not-a-real-key")
    monkeypatch.setattr(module.settings, "llm_model", "")
    monkeypatch.setattr(module.llm_cache, "cache_enabled", lambda: False)

    def call(provider, model=None, *refused):
        monkeypatch.setattr(module.settings, "llm_provider", provider)
        refusals[:] = [(status, {"type": "error", "error": {"type": "error", "message": message}}) for status, message in refused]

        async def go():
            client = module.LLMClient()
            try:
                return await client.call("system", "user", model=model)
            finally:
                for library in (client._anthropic_client, client._openai_client):
                    if library:
                        await library.close()

        return asyncio.run(go()), asked[-1]

    yield call
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("provider, model, refused, options", [
    ("anthropic", None, [], {"system", "tools", "tool_choice", "max_tokens"}),
    ("openai", None, [], {"response_format", "temperature", "max_tokens"}),
    ("openai", "a-newer-model", [(400, "Use 'max_completion_tokens' instead."), (400, "Unsupported value: 'temperature'")],
     {"response_format", "max_completion_tokens"}),
])
def test_an_answer_arrives(ask, provider, model, refused, options):
    answer, request = ask(provider, model, *refused)
    assert answer.parsed_json == ANSWER
    assert (answer.token_usage.input_tokens, answer.token_usage.output_tokens) == (11, 7)
    assert set(request) - {"model", "messages"} == options


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
@pytest.mark.parametrize("status, helps", [(401, "key was refused"), (404, "does not offer the model")])
def test_a_refusal_is_explained(ask, provider, status, helps):
    with pytest.raises(RuntimeError, match=helps):
        ask(provider, None, (status, "no"))


def test_every_package_has_an_upper_limit():
    """A new installation takes the newest version that is allowed, also one that Pulse was never tried with."""
    lines = (Path(__file__).parents[1] / "requirements.txt").read_text(encoding="utf-8").splitlines()
    wanted = [line.split("#")[0].strip() for line in lines]
    assert [w for w in wanted if w and "==" not in w and "<" not in w] == []

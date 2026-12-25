"""A review that a webhook started must not disappear halfway."""

import asyncio

from app.webhooks import github_handler


def test_the_background_review_is_held_until_it_is_done(monkeypatch):
    finish = asyncio.Event()

    async def review(*_):
        await finish.wait()

    async def quiet(*_):
        pass

    async def scenario():
        monkeypatch.setattr(github_handler, "_run_review_safe", review)
        monkeypatch.setattr(github_handler, "emit_event", quiet)
        payload = {"action": "opened", "pull_request": {"number": 7}, "repository": {"full_name": "o/r"}}
        assert (await github_handler._handle_pull_request(payload))["status"] == "review_started"
        assert len(github_handler._background) == 1
        finish.set()
        await asyncio.sleep(0.01)
        assert not github_handler._background

    asyncio.run(scenario())

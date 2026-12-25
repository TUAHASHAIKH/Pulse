"""What a dashboard learns that is opened, reloaded or reconnected while a review runs."""

import asyncio

import pytest

from app.agents import on_demand_repair, review_runner
from app.models.agent_models import Finding, RepairResult, RepairStatus, ReviewAPIResponse, ReviewRequest, ReviewSource, Severity
from app.ws import socket_server


@pytest.fixture
def sent(monkeypatch):
    """Everything the server sends: (event, data, to whom)."""
    out = []

    async def emit(event, data=None, room=None):
        out.append((event, data, room))
    monkeypatch.setattr(socket_server.sio, "emit", emit)
    return out


async def _opens_page(sent) -> list[tuple[str, dict]]:
    """The events that a page gets when it connects."""
    before = len(sent)
    await socket_server.connect("page", {})
    return [(e["type"], e["payload"]) for event, data, room in sent[before:] if event == "catch_up" and room == "page" for e in data]


def test_a_page_that_opens_late_sees_the_running_review(sent, monkeypatch):
    seen = {}

    async def agents(request, review_id, started_at):
        await socket_server.emit_event("review_started", {"review_id": review_id, "source": "manual"})
        # an agent only knows its own name, also in a task of its own
        await asyncio.gather(*(socket_server.emit_event("agent_started", {"agent": name}) for name in ("security", "performance")))
        seen["during"] = await _opens_page(sent)
        await socket_server.emit_event("review_completed", {"review_id": review_id})
        return ReviewAPIResponse(review_id=review_id)
    monkeypatch.setattr(review_runner, "_run_review", agents)

    async def run():
        assert await _opens_page(sent) == []
        await review_runner.run_review(ReviewRequest(diff="x", source=ReviewSource.MANUAL, review_id="0a1b2c3d"))
        assert await _opens_page(sent) == []  # it is over: the page finds it in the history
    asyncio.run(run())
    assert seen["during"] == [
        ("review_started", {"review_id": "0a1b2c3d", "source": "manual"}),
        ("agent_started", {"review_id": "0a1b2c3d", "agent": "security"}),
        ("agent_started", {"review_id": "0a1b2c3d", "agent": "performance"}),
    ]


@pytest.mark.parametrize("end", ["failed", "cancelled"])
def test_a_review_that_stopped_is_not_shown_as_running(sent, monkeypatch, tmp_path, end):
    monkeypatch.setattr(review_runner.history_store, "save_review", lambda *a, **k: None)

    async def stops(request, review_id, started_at):
        await socket_server.emit_event("review_started", {"review_id": review_id})
        if end == "failed":
            raise RuntimeError("no such pull request")
        review_runner.cancel_review(review_id)
        await asyncio.sleep(5)
    monkeypatch.setattr(review_runner, "_run_review", stops)

    async def run():
        await review_runner.run_review(ReviewRequest(diff="x", source=ReviewSource.MANUAL))
        return await _opens_page(sent)
    assert asyncio.run(run()) == []


def test_every_event_of_a_real_review_names_the_review(sent, monkeypatch, tmp_path):
    """Two reviews can run at the same time: a pull request and your own changes."""
    from app.graph import builder

    async def graph(state):
        await builder.emit_event("static_analysis_completed", {"findings_count": 0})
        return {"results": [], "repair_results": []}
    monkeypatch.setattr(review_runner, "review_graph", type("Graph", (), {"ainvoke": staticmethod(graph)}))
    monkeypatch.setattr(review_runner.history_store, "save_review", lambda *a, **k: None)
    asyncio.run(review_runner.run_review(ReviewRequest(diff="+x", source=ReviewSource.MANUAL, review_id="0a1b2c3d", project_root=str(tmp_path))))
    assert [event for event, *_ in sent] == ["review_started", "static_analysis_completed", "review_completed"]
    assert {data["review_id"] for _, data, _ in sent} == {"0a1b2c3d"}


def test_a_repair_on_request_names_its_review(sent, monkeypatch, tmp_path):
    finding = Finding(file="a.py", line=1, severity=Severity.WARNING, category="bug", title="T", explanation="x", confidence=0.9)
    result = RepairResult(finding_index=0, finding_title="T", finding_file="a.py", patch="", explanation="", status=RepairStatus.FAILED)

    async def repair(**kwargs):
        await socket_server.emit_event("repair_started", {"finding_index": 0})
        return result
    monkeypatch.setattr(on_demand_repair, "run_repair", repair)
    monkeypatch.setattr(on_demand_repair.history_store, "replace_repairs", lambda *a: None)
    review = {"request": ReviewRequest(diff="", source=ReviewSource.MANUAL, project_root=str(tmp_path)), "repair_results": []}
    asyncio.run(on_demand_repair._repair("0a1b2c3d", review, 0, finding, []))
    assert {data.get("review_id") for _, data, _ in sent} == {"0a1b2c3d"}

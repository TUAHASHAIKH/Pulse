"""Review history, cancelling a review, on-demand repair lookup and the LLM cache clear."""

import asyncio
import json
import os
import time

import pytest
from fastapi.testclient import TestClient

from app import history_store, main, settings_store
from app.agents import on_demand_repair, review_runner
from app.integrations import llm_cache
from app.models.agent_models import (
    AgentResult, Finding, RepairResult, RepairStatus, ReviewAPIResponse, ReviewRequest, ReviewSource, Severity,
)


@pytest.fixture
def pulse_dir(tmp_path, monkeypatch):
    """Point .pulse/ at a temp folder and start with an empty in-memory store."""
    monkeypatch.setattr(settings_store, "_get_settings_path", lambda: tmp_path / ".pulse" / "settings.json")
    monkeypatch.setattr(review_runner, "_review_store", {})
    return tmp_path / ".pulse"


def _finding(title, severity=Severity.WARNING, file="app.py"):
    return Finding(file=file, line=3, severity=severity, category="bug", title=title,
                   explanation="x", suggested_fix="", confidence=0.9)


def _results():
    return [
        AgentResult(agent_name="security", findings=[_finding("A", Severity.CRITICAL), _finding("B")]),
        AgentResult(agent_name="performance", findings=[_finding("C", Severity.INFO)], error="timed out"),
    ]


def _repair(index, status=RepairStatus.SUCCEEDED):
    return RepairResult(finding_index=index, finding_title="A", finding_file="app.py", patch="--- a\n+++ b\n",
                        explanation="", status=status, tests_passed=status == RepairStatus.SUCCEEDED)


def test_history_round_trip_and_summary(pulse_dir):
    req = ReviewRequest(diff="+x = 1\n", source=ReviewSource.CLI, changed_files=["app.py"])
    assert history_store.save_review("abc123", status="completed", request=req, started_at=100.0,
                                     results=_results(), repair_results=[_repair(0)])

    record = history_store.load_review("abc123")
    assert record["source"] == "cli" and record["results"][0]["findings"][0]["severity"] == "critical"

    [summary] = history_store.list_reviews()
    assert (summary["critical"], summary["warning"], summary["info"]) == (1, 1, 1)
    assert summary["agent_errors"] == 1 and summary["repairs_verified"] == 1


def test_history_redacts_secrets_in_stored_diff(pulse_dir):
    key = "AKIA" + "Z7Q4" * 4
    req = ReviewRequest(diff=f'+AWS_KEY = "{key}"\n', source=ReviewSource.CLI)
    history_store.save_review("sec1", status="completed", request=req, started_at=0.0)
    stored = (pulse_dir / "history" / "sec1.json").read_text(encoding="utf-8")
    assert key not in stored


def _save(review_id):
    assert history_store.save_review(review_id, status="completed", request=ReviewRequest(diff="", source=ReviewSource.CLI), started_at=0.0)


@pytest.mark.parametrize("content", ["[]", "null", "not json", "{}", '{"review_id": "x", "results": null}', '{"review_id": "x", "results": [null]}', '{"review_id": "x", "completed_at": "now"}'])
def test_one_odd_file_does_not_hide_all_reviews(pulse_dir, content):
    _save("good")
    (pulse_dir / "history" / "odd.json").write_text(content)
    assert [r["review_id"] for r in history_store.list_reviews() if r["review_id"] != "x"] == ["good"]
    assert history_store.load_review("odd") is None or content.startswith("{")


def test_a_saved_review_is_read_only_once_for_the_list(pulse_dir, monkeypatch):
    """With 200 saved reviews, every look at the list read 33 MB."""
    _save("a")
    _save("b")
    read = []
    real = history_store.summarize
    monkeypatch.setattr(history_store, "summarize", lambda record: read.append(record["review_id"]) or real(record))
    for _ in range(3):
        assert {r["review_id"] for r in history_store.list_reviews()} == {"a", "b"}
    assert sorted(read) == ["a", "b"]
    history_store.replace_repairs("a", [_repair(0)])
    assert {r["review_id"]: r["repairs_total"] for r in history_store.list_reviews()} == {"a": 1, "b": 0}
    (pulse_dir / "history" / "b.json").unlink()
    assert [r["review_id"] for r in history_store.list_reviews()] == ["a"]


def test_history_rejects_path_like_ids(pulse_dir):
    req = ReviewRequest(diff="", source=ReviewSource.CLI)
    assert not history_store.save_review("../evil", status="completed", request=req, started_at=0.0)
    assert history_store.load_review("../../settings") is None


def test_the_repairs_of_a_saved_review_can_be_replaced(pulse_dir):
    _save("r1")
    assert history_store.replace_repairs("r1", [_repair(2), _repair(0)]) and not history_store.replace_repairs("gone", [])
    repairs = history_store.load_review("r1")["repair_results"]
    assert [(r["finding_index"], r["status"]) for r in repairs] == [(0, "succeeded"), (2, "succeeded")]


def test_get_review_reloads_from_history_after_restart(pulse_dir):
    req = ReviewRequest(diff="+x\n", source=ReviewSource.GITHUB_PR, repo="o/r", pr_number=4)
    history_store.save_review("old1", status="completed", request=req, started_at=0.0,
                              results=_results(), repair_results=[_repair(0)])
    review = review_runner.get_review("old1")  # _review_store is empty, like after a restart
    assert review["request"].repo == "o/r" and review["repair_results"][0].finding_index == 0
    assert review["results"][0].findings[0].title == "A"


def test_a_server_that_runs_for_weeks_does_not_keep_every_review_in_memory(pulse_dir):
    limit = review_runner.KEEP_IN_MEMORY
    for n in range(limit + 5):
        _save(f"r{n}")
        assert review_runner.get_review(f"r{n}")
    assert len(review_runner._review_store) == limit and f"r{limit + 4}" in review_runner._review_store
    assert review_runner.get_review("r0")  # read again from the disk


def test_find_uses_global_finding_index(pulse_dir):
    review = {"results": _results()}
    assert on_demand_repair._find(review, 0).title == "A"
    assert on_demand_repair._find(review, 2).title == "C"
    assert on_demand_repair._find(review, 3) is None


def test_start_repair_unknown_review(pulse_dir):
    started, message = on_demand_repair.start_repair("nope", 0)
    assert not started and "not found" in message


@pytest.mark.parametrize("path", ["/api/review", "/api/review/full"])
def test_who_asks_for_a_review_can_name_it(monkeypatch, path):
    """With the name, `pulse review` can cancel it on Ctrl+C."""
    async def answer(*args):
        review_id = args[1] if path.endswith("full") else args[0].review_id
        return ReviewAPIResponse(review_id=review_id)
    monkeypatch.setattr(main, "run_review", answer)
    monkeypatch.setattr(main.full_audit, "run_full_audit", answer)
    ask = lambda name: TestClient(main.app).post(path, json={"diff": "x", "review_id": name})
    assert ask("0a1b2c3d").json()["review_id"] == "0a1b2c3d"
    assert ask("../../../x").status_code == 422


def test_cancel_review_stops_the_run_and_saves_it(pulse_dir, monkeypatch):
    events = []

    async def fake_emit(name, data):
        events.append(name)

    async def slow_graph(_state):
        await asyncio.sleep(30)

    monkeypatch.setattr(review_runner, "emit_event", fake_emit)
    monkeypatch.setattr(review_runner.review_graph, "ainvoke", slow_graph)

    async def scenario():
        req = ReviewRequest(diff="+x = 1\n", source=ReviewSource.CLI, review_id="cx1")
        run = asyncio.create_task(review_runner.run_review(req))
        for _ in range(50):
            await asyncio.sleep(0.01)
            if "cx1" in review_runner.active_reviews():
                break
        assert review_runner.cancel_review("cx1")
        return await asyncio.wait_for(run, 5)

    response = asyncio.run(scenario())
    assert response.status == "cancelled"
    assert "review_cancelled" in events
    assert review_runner.active_reviews() == []
    assert history_store.load_review("cx1")["status"] == "cancelled"
    assert review_runner.cancel_review("cx1") is False  # not running anymore


def test_old_answers_do_not_pile_up(pulse_dir, monkeypatch):
    """Code changes, so an old answer is never asked for again, and was never removed either."""
    monkeypatch.setattr(llm_cache, "_cleaned", 0.0)
    folder = pulse_dir / "cache" / "llm" / "ab"
    folder.mkdir(parents=True)
    for name, days in {"old.json": 8, "half-written.tmp": 8, "recent.json": 6}.items():
        (folder / name).write_text("{}")
        os.utime(folder / name, times=(time.time() - days * 86400,) * 2)
    llm_cache.put("cd" * 32, {"content": "new"})
    assert [f.name for f in folder.iterdir()] == ["recent.json"] and llm_cache.get("cd" * 32) == {"content": "new"}


def test_cache_stats_and_clear(pulse_dir):
    root = pulse_dir / "cache" / "llm" / "ab"
    root.mkdir(parents=True)
    for i in range(3):
        (root / f"ab{i}.json").write_text(json.dumps({"i": i}), encoding="utf-8")
    assert llm_cache.stats()["entries"] == 3
    removed = llm_cache.clear()
    assert removed["entries"] == 3 and removed["bytes"] > 0
    assert llm_cache.stats() == {"entries": 0, "bytes": 0}

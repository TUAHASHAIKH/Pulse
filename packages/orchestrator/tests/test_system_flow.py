"""
System-level tests: HTTP request in, review pipeline, report out.

The real FastAPI app and the real LangGraph pipeline run; only the LLM, GitHub
and Docker are replaced with fakes, so the tests need no keys and cost nothing.
"""

import asyncio
import contextlib
import hashlib
import hmac
import itertools
import json
import time

import httpx
import pytest

from app import history_store, settings_store
from app.agents import architect_agent, on_demand_repair, repair_runner, review_runner
from app.agents.formatter import format_as_github_comment
from app.graph import builder as graph_builder
from app.integrations import llm_client as llm_module
from app.integrations.llm_client import LLMResponse
from app.main import app, settings
from app.models.agent_models import (
    AgentResult, Finding, RepairResult, RepairStatus, ReviewAPIResponse, ReviewRequest, ReviewSource, Severity, TokenUsage,
)
from app.utils.prompts import get_prompt_path
from app.webhooks import github_handler
from app.ws import socket_server

SECRET = "test-webhook-secret"
DIFF = (
    "diff --git a/src/users.js b/src/users.js\n--- a/src/users.js\n+++ b/src/users.js\n"
    "@@ -1,1 +1,4 @@\n const app = express();\n"
    "+app.get('/calc', (req, res) => res.send(eval(req.query.x)));\n"
    "+for (const t of todos) await Todo.findById(t.id);\n"
    "+function a(b, c, d, e, f, g) { return 1; }\n"
)
FINDINGS = {
    # each agent suggests its own fix: identical fixes on nearby lines count as duplicates
    "security": ("code-injection", 2, "eval of user input", "Parse the number and drop eval", "app.get('/calc', (req, res) => res.send(eval(req.query.x)));"),
    "performance": ("n-plus-one", 3, "Query inside a loop", "Fetch all rows with one $in query", "for (const t of todos) await Todo.findById(t.id);"),
    "code_quality": ("complexity", 4, "Too many parameters", "Pass an options object instead", "function a(b, c, d, e, f, g) { return 1; }"),
}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Own .pulse/ folder and webhook secret; auto-repair off unless a test needs it."""
    path = tmp_path / ".pulse" / "settings.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"auto_repair": False}), encoding="utf-8")
    monkeypatch.setattr(settings_store, "_get_settings_path", lambda: path)
    monkeypatch.setattr(review_runner, "_review_store", {})
    monkeypatch.setattr(review_runner, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(settings, "github_webhook_secret", SECRET)
    _pr_code(monkeypatch, None)


def _pr_code(monkeypatch, folder):
    """Stand in for downloading a pull request's code; None = the download fails."""
    @contextlib.asynccontextmanager
    async def snapshot(repo, number, sha=None):
        if folder is None:
            raise RuntimeError("no network in tests")
        yield str(folder), sha or "abc"

    for module in (review_runner, on_demand_repair):
        monkeypatch.setattr(module, "pr_snapshot", snapshot)


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _signed(payload: dict, event="pull_request", secret=SECRET):
    body = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return {"content": body, "headers": {
        "X-Hub-Signature-256": sig, "X-GitHub-Event": event, "Content-Type": "application/json"}}


def _pr(action="opened", number=7):
    return {"action": action, "repository": {"full_name": "acme/shop"}, "pull_request": {
        "number": number, "title": "Add search", "user": {"login": "dev"},
        "head": {"sha": "abc", "ref": "feature"}, "base": {"ref": "main"}}}


def _agent_of(system_prompt: str) -> str:
    for agent in FINDINGS:
        if get_prompt_path(agent).read_text(encoding="utf-8").strip()[:60] in system_prompt:
            return agent
    raise AssertionError("unknown agent prompt")


def _fake_llm(monkeypatch, delay=0.0):
    """Every agent 'finds' its own issue. Returns the list of agents called."""
    called = []

    async def fake_call(**kwargs):
        agent = _agent_of(kwargs["system_prompt"])
        called.append(agent)
        await asyncio.sleep(delay)
        category, line, title, fix, evidence = FINDINGS[agent]
        reply = {"summary": "s", "findings": [{
            "file": "src/users.js", "line": line, "severity": "critical", "category": category, "title": title,
            "explanation": "because", "suggested_fix": fix, "confidence": 0.95, "evidence": evidence}]}
        return LLMResponse(content="", parsed_json=reply, token_usage=TokenUsage(input_tokens=10, output_tokens=5),
                           model="fake", duration_seconds=delay)

    monkeypatch.setattr(llm_module.llm_client, "call", fake_call)
    return called


# ─── Webhook ───

def test_forged_webhook_is_rejected_and_starts_nothing(monkeypatch):
    started = []

    async def fake_review(request):
        started.append(request)

    monkeypatch.setattr(github_handler, "run_review", fake_review)

    async def go():
        async with _client() as c:
            forged = await c.post("/webhook/github", **_signed(_pr(), secret="wrong"))
            unsigned = await c.post("/webhook/github", json=_pr())
        return forged.status_code, unsigned.status_code

    assert asyncio.run(go()) == (401, 401)
    assert started == []


@pytest.mark.parametrize("action,status", [
    ("opened", "review_started"), ("synchronize", "review_started"), ("closed", "ignored"), ("labeled", "ignored")])
def test_webhook_reviews_only_opened_and_updated_prs(monkeypatch, action, status):
    started = []

    async def fake_review(request):
        started.append(request)
        return ReviewAPIResponse(status="completed", message="ok")

    monkeypatch.setattr(github_handler, "run_review", fake_review)

    async def go():
        async with _client() as c:
            r = await c.post("/webhook/github", **_signed(_pr(action)))
        await asyncio.sleep(0)
        return r

    r = asyncio.run(go())
    assert r.status_code == 200 and r.json()["status"] == status
    assert len(started) == (status == "review_started")
    if started:
        assert (started[0].repo, started[0].pr_number) == ("acme/shop", 7)


def test_webhook_answers_fast_and_takes_10_at_once(monkeypatch):
    """A slow review must not hold up the answer to GitHub (limit: 2 seconds)."""
    started = []

    async def slow_review(request):
        started.append(request.pr_number)
        await asyncio.sleep(30)

    monkeypatch.setattr(github_handler, "run_review", slow_review)

    async def go():
        async with _client() as c:
            t = time.perf_counter()
            replies = await asyncio.gather(*[
                c.post("/webhook/github", **_signed(_pr(number=n))) for n in range(10)])
            took = time.perf_counter() - t
        await asyncio.sleep(0)
        return replies, took

    replies, took = asyncio.run(go())
    assert [r.status_code for r in replies] == [200] * 10
    assert sorted(started) == list(range(10))
    assert took < 2


def test_cors_allows_only_the_dashboard():
    async def go():
        async with _client() as c:
            ok = await c.get("/health", headers={"Origin": "http://localhost:3000"})
            bad = await c.get("/health", headers={"Origin": "http://evil.example"})
        return ok, bad

    ok, bad = asyncio.run(go())
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:3000"
    assert "access-control-allow-origin" not in bad.headers


# ─── Review pipeline ───

def test_review_api_runs_all_agents_and_saves_the_review(monkeypatch):
    called = _fake_llm(monkeypatch)

    async def go():
        async with _client() as c:
            r = (await c.post("/api/review", json={"diff": DIFF})).json()
            saved = (await c.get(f"/api/reviews/{r['review_id']}")).json()
        return r, saved

    r, saved = asyncio.run(go())
    assert sorted(called) == ["code_quality", "performance", "security"]
    assert r["status"] == "completed" and r["review_id"]
    found = {(x["agent_name"], f["category"]) for x in r["results"] for f in x["findings"]}
    assert found == {("security", "code-injection"), ("performance", "n-plus-one"), ("code_quality", "complexity")}
    for x in r["results"]:
        for f in x["findings"]:
            assert all(f[k] for k in ("file", "line", "severity", "category", "title", "explanation",
                                      "suggested_fix", "confidence", "evidence"))
        assert x["token_usage"]["input_tokens"] == 10
    assert saved["status"] == "completed"


def test_agents_run_in_parallel(monkeypatch):
    _fake_llm(monkeypatch, delay=0.5)
    t = time.perf_counter()
    r = asyncio.run(review_runner.run_review(ReviewRequest(diff=DIFF, source=ReviewSource.MANUAL)))
    took = time.perf_counter() - t
    assert len(r.results) == 3
    assert max(x.duration_seconds for x in r.results) >= 0.5
    assert took < 1.4  # one after another would need at least 1.5 s


def test_pull_request_review_fetches_the_diff_and_posts_one_comment(monkeypatch):
    _fake_llm(monkeypatch)
    posted = []

    async def diff(repo, number):
        return DIFF

    async def files(repo, number):
        return [{"filename": "src/users.js"}]

    async def comment(repo, number, body):
        posted.append((repo, number, body))

    monkeypatch.setattr(review_runner.github_client, "fetch_pr_diff", diff)
    monkeypatch.setattr(review_runner.github_client, "fetch_pr_files", files)
    monkeypatch.setattr(review_runner.github_client, "post_pr_comment", comment)
    asyncio.run(review_runner.run_review(
        ReviewRequest(diff="", repo="acme/shop", pr_number=7, source=ReviewSource.GITHUB_PR)))

    [(repo, number, body)] = posted
    assert (repo, number) == ("acme/shop", 7)
    for text in ("3 critical", "eval of user input", "Query inside a loop", "Too many parameters", "src/users.js"):
        assert text in body


def test_a_comment_that_github_refuses_is_mentioned(monkeypatch):
    """Only the log said so: the review looked complete, and nothing was on the pull request."""
    _fake_llm(monkeypatch)

    async def diff(repo, number):
        return DIFF

    async def files(repo, number):
        return [{"filename": "src/users.js"}]

    async def refused(repo, number, body):
        raise RuntimeError("403 Forbidden")

    for name, fake in {"fetch_pr_diff": diff, "fetch_pr_files": files, "post_pr_comment": refused}.items():
        monkeypatch.setattr(review_runner.github_client, name, fake)
    r = asyncio.run(review_runner.run_review(
        ReviewRequest(diff="", repo="acme/shop", pr_number=7, source=ReviewSource.GITHUB_PR)))
    assert r.status == "completed" and not r.posted_comment
    assert "could not be posted" in r.message and "403 Forbidden" in r.message


def _record_events(monkeypatch):
    events = []

    async def emit(name, data):
        events.append((name, data))

    monkeypatch.setattr(review_runner, "emit_event", emit)
    return events


def test_a_review_is_saved_before_the_dashboard_hears_about_it(monkeypatch):
    """The dashboard then reads the list of reviews, and the new one could be missing."""
    _fake_llm(monkeypatch)
    listed = []

    async def emit(name, data):
        if name == "review_completed":
            listed.extend(r["review_id"] for r in history_store.list_reviews())

    monkeypatch.setattr(review_runner, "emit_event", emit)
    r = asyncio.run(review_runner.run_review(ReviewRequest(diff=DIFF, source=ReviewSource.MANUAL)))
    assert r.review_id in listed


def test_the_server_goes_on_while_a_large_review_is_prepared(monkeypatch):
    _fake_llm(monkeypatch)
    prepare = graph_builder.build_review_context
    monkeypatch.setattr(graph_builder, "build_review_context", lambda *a: time.sleep(0.5) or prepare(*a))

    async def longest_wait():
        review = asyncio.create_task(review_runner.run_review(ReviewRequest(diff=DIFF, source=ReviewSource.MANUAL)))
        longest = 0.0
        while not review.done():
            start = time.perf_counter()
            await asyncio.sleep(0.01)
            longest = max(longest, time.perf_counter() - start)
        assert review.result().status == "completed"
        return longest

    assert asyncio.run(longest_wait()) < 0.4


def test_unreachable_pull_request_is_announced_as_failed(monkeypatch):
    """Found in system testing: the dashboard kept showing the review as running forever."""
    events = _record_events(monkeypatch)

    async def not_found(repo, number):
        raise RuntimeError("PR #7 not found in acme/shop")

    monkeypatch.setattr(review_runner.github_client, "fetch_pr_diff", not_found)
    r = asyncio.run(review_runner.run_review(
        ReviewRequest(diff="", repo="acme/shop", pr_number=7, source=ReviewSource.GITHUB_PR)))
    assert r.status == "error"
    assert [name for name, _ in events] == ["review_started", "review_failed"]
    assert events[1][1]["review_id"] == r.review_id and "not found" in events[1][1]["error"]


def test_crashed_review_is_announced_as_failed(monkeypatch):
    events = _record_events(monkeypatch)

    class BrokenGraph:
        async def ainvoke(self, state):
            raise RuntimeError("boom")

    monkeypatch.setattr(review_runner, "review_graph", BrokenGraph())
    r = asyncio.run(review_runner.run_review(ReviewRequest(diff=DIFF, source=ReviewSource.MANUAL)))
    assert events[-1][0] == "review_failed" and events[-1][1]["error"] == "boom"
    assert (r.status, r.message, r.review_id) == ("error", "boom", events[-1][1]["review_id"])  # not just "Internal Server Error"


@pytest.mark.parametrize("files,routes", [
    (["src/app.js"], ["security", "performance", "quality"]),
    (["README.md", "package-lock.json"], []),
    (["tests/test_app.py"], ["security", "quality"]),
    (["logo.png"], []),
])
def test_architect_picks_agents_by_file_type(files, routes):
    assert asyncio.run(architect_agent.plan_review("+x", files)) == routes


def test_clean_review_comment_says_so():
    body = format_as_github_comment([AgentResult(agent_name="security", findings=[])])
    assert "No issues found" in body


# ─── Repair loop (simulated sandbox) ───

def _repair(monkeypatch, tmp_path, passes_on, file="app.py", output=None, exit_code=None, broken=(), ai_error=""):
    """
    Run the real retry loop against a fake sandbox whose tests pass on attempt `passes_on`.
    `broken`: which calls to Docker fail (1 = the first).
    """
    (tmp_path / file).write_text("x = eval(y)\n", encoding="utf-8")
    log = {"created": 0, "cleaned": 0, "attempts": 0, "errors_seen": []}
    patched, calls = set(), itertools.count(1)

    def docker_works():
        if next(calls) in broken:
            raise RuntimeError("Read timed out")

    class Result:
        def __init__(self, ok):
            self.passed, self.exit_code, self.stderr = ok, 0 if ok else 1, ""
            self.stdout = "1 passed" if ok else f"FAILED test_app.py::t{log['attempts']} - attempt {log['attempts']}"
            if output is not None:
                self.stdout, self.exit_code, self.passed = output, exit_code, exit_code == 0

    class FakeDocker:
        async def is_available(self):
            return True

        async def prepare(self, plan):
            return "image", ""

        async def create_sandbox(self, path, image):
            docker_works()
            log["created"] += 1
            return f"box{log['created']}"

        async def apply_patch(self, box, patch):
            docker_works()
            patched.add(box)
            return True

        async def run_tests(self, box, command):
            docker_works()
            return Result(box in patched and log["attempts"] == passes_on)

        async def cleanup(self, box):
            log["cleaned"] += 1

    async def fake_fix(previous_errors=None, **kwargs):
        log["errors_seen"].append(list(previous_errors or []))
        log["attempts"] += 1
        return {"patch": "patch", "explanation": "e", "confidence": 0.9, "error": ai_error, "token_usage": TokenUsage(input_tokens=10, output_tokens=1)}

    monkeypatch.setattr(repair_runner, "docker_runner", FakeDocker())
    monkeypatch.setattr(repair_runner.repair_agent, "generate_fix", fake_fix)
    monkeypatch.setattr(repair_runner, "_validate_patch_or_error", lambda p, *a: (True, "", p))
    finding = Finding(file=file, line=1, severity=Severity.CRITICAL, category="code-injection", title="eval",
                      explanation="x", suggested_fix="", confidence=0.9, evidence="x = eval(y)")
    result = asyncio.run(repair_runner.run_repair(
        finding=finding, diff="", finding_index=0, project_path=str(tmp_path), changed_files=[file, "other.py"]))
    return result, log


def test_repair_retries_with_the_test_output_until_tests_pass(monkeypatch, tmp_path):
    result, log = _repair(monkeypatch, tmp_path, passes_on=2)
    assert result.status == RepairStatus.SUCCEEDED and result.attempts_taken == 2
    assert "attempt 1" in log["errors_seen"][1][0]
    assert log["created"] == log["cleaned"] == 3  # one run before the fix, then two attempts
    assert result.token_usage.total_tokens == 22
    assert "Before the fix: 1 test(s) failed" in result.test_output


CALLS = {1: "create", 2: "tests before the fix", 3: "create", 4: "patch", 5: "tests with the fix"}


@pytest.mark.parametrize("call", CALLS, ids=CALLS.values())
def test_when_docker_fails_once_the_same_fix_is_tested_again(monkeypatch, tmp_path, call):
    result, log = _repair(monkeypatch, tmp_path, passes_on=1, broken={call})
    assert result.status == RepairStatus.SUCCEEDED and log["attempts"] == 1
    assert log["created"] == log["cleaned"]


@pytest.mark.parametrize("call", CALLS, ids=CALLS.values())
def test_when_docker_hangs_the_fix_is_kept_and_not_paid_for_again(monkeypatch, tmp_path, call):
    """It asked the AI for three fixes and then threw them away, although none was ever tested."""
    result, log = _repair(monkeypatch, tmp_path, passes_on=1, broken=range(call, 99))
    assert result.status == RepairStatus.UNVERIFIED and result.patch == "patch" and log["attempts"] == 1
    assert "Restarting Docker usually helps" in result.test_output and "Read timed out" in result.test_output
    assert log["created"] == log["cleaned"]


def test_a_refused_key_ends_the_repair_at_once(monkeypatch, tmp_path):
    """It asked three times, and the reason was hidden behind "no viable patch"."""
    result, log = _repair(monkeypatch, tmp_path, passes_on=1, ai_error="Your anthropic key was refused.")
    assert result.status == RepairStatus.FAILED and result.attempts_taken == log["attempts"] == 1
    assert result.error == "The AI gave no fix: Your anthropic key was refused."


def test_repair_stops_after_three_attempts_and_cleans_up(monkeypatch, tmp_path):
    result, log = _repair(monkeypatch, tmp_path, passes_on=99)
    assert result.status == RepairStatus.FAILED and result.attempts_taken == 3
    assert log["created"] == log["cleaned"] == 4


@pytest.mark.parametrize("file", ["Main.java", "main.go", "app.rb"])
def test_fix_in_a_language_without_a_test_command_is_never_verified(monkeypatch, tmp_path, file):
    """It used to run `echo ... && exit 0` and call the fix verified."""
    result, log = _repair(monkeypatch, tmp_path, passes_on=1, file=file)
    assert result.status == RepairStatus.UNVERIFIED and not result.tests_passed
    assert log["created"] == 0 and file in result.test_output


@pytest.mark.parametrize("file,output,code", [
    ("app.py", "no tests ran in 0.00s", 5),
    ("app.js", 'npm error Missing script: "test"', 1),
    ("app.js", "> shop@1.0.0 test\n> echo 'Error: no test specified' && exit 1\n\nError: no test specified", 1),
    ("app.js", "No tests found, exiting with code 0", 0),
])
def test_project_without_tests_gives_an_unverified_fix(monkeypatch, tmp_path, file, output, code):
    result, log = _repair(monkeypatch, tmp_path, passes_on=1, file=file, output=output, exit_code=code)
    assert result.status == RepairStatus.UNVERIFIED and result.attempts_taken == 1
    assert "No tests were found" in result.test_output and log["created"] == log["cleaned"] == 1


def test_failing_tests_still_fail_the_repair(monkeypatch, tmp_path):
    result, _ = _repair(monkeypatch, tmp_path, passes_on=1, output="FAILED test_app.py::t - no tests for this found\n1 failed", exit_code=1)
    assert result.status == RepairStatus.FAILED


def test_the_findings_are_shown_before_the_repairs(monkeypatch, tmp_path):
    """The dashboard only had their number until the last repair was done, minutes later."""
    _fake_llm(monkeypatch)
    (tmp_path / ".pulse" / "settings.json").write_text(json.dumps({"static_analysis": False}), encoding="utf-8")
    sent = []

    async def emit(name, data, room=None):
        sent.append((name, data))

    async def repair(finding, finding_index, **kwargs):
        sent.append(("repairing", finding_index))
        return RepairResult(finding_index=finding_index, status=RepairStatus.UNVERIFIED, patch="p")

    monkeypatch.setattr(socket_server.sio, "emit", emit)
    monkeypatch.setattr(graph_builder, "run_repair", repair)
    asyncio.run(review_runner.run_review(ReviewRequest(diff=DIFF, source=ReviewSource.MANUAL)))
    names = [name for name, _ in sent]
    assert names.index("findings_ready") < names.index("repairing")
    early, final = dict(sent)["findings_ready"], dict(sent)["review_completed"]
    assert early["review_id"] == final["review_id"]
    assert early["results"] == final["results"] and len(final["results"]) == 3  # the same findings in the same order


# ─── Pull requests are repaired from their own code ───

def _pr_review(monkeypatch, tmp_path):
    """Review PR 7 with auto-repair on. Returns the folders the repairs worked in."""
    _fake_llm(monkeypatch)
    (tmp_path / ".pulse" / "settings.json").write_text(json.dumps({"static_analysis": False}), encoding="utf-8")
    folders = []

    async def diff(repo, number):
        return DIFF

    async def files(repo, number):
        return [{"filename": "src/users.js"}]

    async def comment(repo, number, body):
        pass

    async def repair(finding, finding_index, project_path=None, **kwargs):
        folders.append(project_path)
        return RepairResult(finding_index=finding_index, status=RepairStatus.UNVERIFIED, patch="p")

    monkeypatch.setattr(review_runner.github_client, "fetch_pr_diff", diff)
    monkeypatch.setattr(review_runner.github_client, "fetch_pr_files", files)
    monkeypatch.setattr(review_runner.github_client, "post_pr_comment", comment)
    monkeypatch.setattr(graph_builder, "run_repair", repair)
    monkeypatch.setattr(on_demand_repair, "run_repair", repair)
    response = asyncio.run(review_runner.run_review(
        ReviewRequest(diff="", repo="acme/shop", pr_number=7, head_sha="abc", source=ReviewSource.GITHUB_PR)))
    return response, folders


def test_pull_request_is_repaired_from_its_own_code(monkeypatch, tmp_path):
    code = tmp_path / "pr-code"
    code.mkdir()
    _pr_code(monkeypatch, code)
    response, folders = _pr_review(monkeypatch, tmp_path)
    assert folders and set(folders) == {str(code)}

    # a repair asked for later uses the same commit, also after a restart
    monkeypatch.setattr(review_runner, "_review_store", {})
    folders.clear()

    async def go():
        assert on_demand_repair.start_repair(response.review_id, 0)[0]
        await asyncio.gather(*on_demand_repair._running.values())

    asyncio.run(go())
    assert folders == [str(code)]
    assert review_runner.get_review(response.review_id)["request"].head_sha == "abc"


def test_pull_request_is_not_repaired_from_the_local_copy(monkeypatch, tmp_path):
    response, folders = _pr_review(monkeypatch, tmp_path)  # the download fails
    assert response.status == "completed" and sum(len(r.findings) for r in response.results) == 3
    assert folders == [] and response.repair_results == []


# ─── Full audit in several batches ───

def test_audit_keeps_every_batch(monkeypatch):
    events = _record_events(monkeypatch)

    class Graph:
        async def ainvoke(self, state):
            file = state["changed_files"][0]
            finding = Finding(file=file, line=1, severity=Severity.WARNING, category="bug", title=file,
                              explanation="x", suggested_fix="", confidence=0.9)
            return {"results": [AgentResult(agent_name="security", findings=[finding, finding])],
                    "repair_results": [RepairResult(finding_index=1, finding_indices=[0, 1], patch=file)]}

    monkeypatch.setattr(review_runner, "review_graph", Graph())
    for file in ("one.py", "two.py"):
        asyncio.run(review_runner.run_review(ReviewRequest(
            review_id="audit1", diff=f"## File: {file}", changed_files=[file], source=ReviewSource.FULL_AUDIT)))

    for restarted in (False, True):
        if restarted:
            monkeypatch.setattr(review_runner, "_review_store", {})
        review = review_runner.get_review("audit1")
        assert review["request"].changed_files == ["one.py", "two.py"]
        titles = [f.title for r in review["results"] for f in r.findings]
        assert titles == ["one.py", "one.py", "two.py", "two.py"]
        # each repair still belongs to a finding of its own file
        assert [(r.patch, titles[r.finding_index], r.finding_indices) for r in review["repair_results"]] == [
            ("one.py", "one.py", [0, 1]), ("two.py", "two.py", [2, 3])]
    completed = [data for name, data in events if name == "review_completed"]
    assert [d["repair_results"][0]["finding_index"] for d in completed] == [1, 3]

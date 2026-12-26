"""Incidents on GitHub, with a pretend GitHub."""

import json

import httpx
import pytest

from app.integrations import github_issues as gi
from app.integrations.github_issues import GitHub, GitHubError, body, read_incident
from app.sentinel import __main__ as command
from app.sentinel.mailbox import Mailbox
from app.sentinel.models import Action, Decision, Incident, Kind, LogError, Release, TimelineEntry
from app.sentinel.store import Store


class FakeGitHub:
    def __init__(self, private=True):
        self.private, self.issues, self.comments, self.pulls, self.fail = private, [], [], [], []
        self.pulls_allowed = True

    def __call__(self, request):
        assert request.headers["authorization"] == "Bearer t" and request.url.path.startswith("/repos/ali/shop")
        path, data = request.url.path.removeprefix("/repos/ali/shop"), json.loads(request.content or "null")
        if self.fail:
            return self.fail.pop(0)
        if path == "":
            return httpx.Response(200, json={"private": self.private, "default_branch": "main"})
        if path == "/issues" and request.method == "GET":
            return httpx.Response(200, json=[i for i in self.issues if i["state"] == "open"])
        if path == "/issues":
            n = len(self.issues) + 1
            issue = {**data, "number": n, "state": "open", "html_url": f"https://github.test/ali/shop/issues/{n}", "author_association": "OWNER",
                     "labels": [{"name": name} for name in data["labels"]]}
            self.issues.append(issue)
            return httpx.Response(201, json=issue)
        if path.endswith("/comments"):
            self.comments.append((int(path.split("/")[2]), data["body"]))
            return httpx.Response(201, json={})
        if path == "/pulls":
            if not self.pulls_allowed:
                return httpx.Response(403, json={"message": "GitHub Actions is not permitted to create pull requests"})
            self.pulls.append(data)
            return httpx.Response(201, json={"html_url": "https://github.test/pull/9"})
        return httpx.Response(200, json=self.issues[int(path.split("/")[2]) - 1])

    def client(self):
        return GitHub("ali/shop", "t", transport=httpx.MockTransport(self))


def incident(id="inc-20270101-000001-abcd", **changes):
    return Incident(**{
        "id": id, "app": "shop", "kind": Kind.REPEATED_ERROR, "title": "The same error keeps happening: TypeError: x", "started_at": 1, "detected_at": 5,
        "release": Release(image_id="i", commit="a" * 40), "logs": "ali@example.com password=hunter2hunter2\n```\n@everyone <!-- x -->",
        "error": LogError(at=1, type="TypeError", message="x", file="/app/cart.js", line=2, stack="TypeError: x\n```\n<!-- pulse-data -->"),
        "decision": Decision(action=Action.REPORT, reason="", needs_code_fix=True), "timeline": [TimelineEntry(at=1, text="The problem started")], **changes,
    })


def box(fake, tmp_path, pauses=None):
    said = []
    mailbox = Mailbox(fake.client(), Store(tmp_path), lambda app, text: said.append(text), sleep=(pauses if pauses is not None else []).append)
    return mailbox, said


def test_the_incident_survives_the_trip_and_secrets_do_not():
    sent = incident()
    text = body(sent)
    assert "hunter2" not in text and "ali@example" not in text and "@everyone" not in text
    got = read_incident({"body": text.replace("\n", "\r\n"), "labels": [{"name": gi.FIX_LABEL}], "author_association": "OWNER"})
    assert (got.id, got.release.commit, got.error.file, got.error.line, got.error.stack) == (sent.id, "a" * 40, "/app/cart.js", 2, sent.error.stack)


@pytest.mark.parametrize("change,why", [
    ({"author_association": "NONE"}, "without access"),
    ({"labels": [{"name": "bug"}]}, "label"),
    ({"pull_request": {}, "labels": []}, "label"),
    ({"body": "hello"}, "no readable incident"),
    ({"body": body(incident(id="../../x"))}, "invalid id"),
])
def test_issues_that_are_not_trusted(change, why):
    issue = {"body": body(incident()), "labels": [{"name": gi.FIX_LABEL}], "author_association": "OWNER", **change}
    with pytest.raises(GitHubError, match=why):
        read_incident(issue)


def test_one_issue_per_incident_with_news_in_comments(tmp_path):
    fake = FakeGitHub()
    mailbox, said = box(fake, tmp_path)
    for status in ("healing", "healing", "recovered", "recovered"):
        mailbox.send(incident(status=status))
    mailbox.finish()
    assert len(fake.issues) == 1 and [l["name"] for l in fake.issues[0]["labels"]] == ["pulse-incident", "pulse-fix"]
    assert [n for n, _ in fake.comments] == [1] and "works again" in fake.comments[0][1]
    assert Store(tmp_path).issues() == {incident().id: "https://github.test/ali/shop/issues/1"}


def test_the_same_crash_does_not_open_a_second_issue(tmp_path):
    fake = FakeGitHub()
    mailbox, said = box(fake, tmp_path)
    mailbox.send(incident())
    mailbox.send(incident(id="inc-20270101-000002-abcd"))
    mailbox.send(incident(id="inc-20270101-000003-abcd", app="other"))
    mailbox.finish()
    assert len(fake.issues) == 2 and "happened again" in fake.comments[0][1]


def test_after_a_restart_of_guard_the_same_issue_hears_the_news(tmp_path):
    fake = FakeGitHub()
    first, _ = box(fake, tmp_path)
    first.send(incident(status="healing"))
    first.finish()
    second, _ = box(fake, tmp_path)
    second.send(incident(status="recovered"))
    second.finish()
    assert len(fake.issues) == 1 and ["works again" in text for _, text in fake.comments] == [True]


def test_no_code_no_fix_label(tmp_path):
    fake = FakeGitHub()
    mailbox, _ = box(fake, tmp_path)
    mailbox.send(incident(error=None, kind=Kind.MEMORY_LEAK))
    mailbox.finish()
    assert [l["name"] for l in fake.issues[0]["labels"]] == ["pulse-incident"] and "needs you" in fake.issues[0]["body"]


def test_it_waits_for_github_but_not_for_a_wrong_token(tmp_path):
    fake, pauses = FakeGitHub(), []
    fake.fail = [httpx.Response(502), httpx.Response(403, headers={"retry-after": "1"}, json={})]
    mailbox, said = box(fake, tmp_path, pauses)
    mailbox.send(incident())
    mailbox._waiting.join()
    assert pauses == [5, 10] and len(fake.issues) == 1
    fake.fail = [httpx.Response(401, json={})]
    mailbox.send(incident(id="inc-20270101-000002-abcd"))
    mailbox._waiting.join()
    assert len(pauses) == 2 and "refused the token" in said[-1]


def test_public_repositories_are_refused():
    with pytest.raises(GitHubError, match="public"):
        FakeGitHub(private=False).client().require_private()
    with pytest.raises(GitHubError, match="owner/name"):
        GitHub("https://github.com/ali/shop", "t")


def test_a_token_from_an_env_file_is_not_used(monkeypatch, capsys):
    from app.config import settings
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(settings, "github_token", "from-a-dotenv-file")
    monkeypatch.setattr("sys.argv", ["guard", "--github", "ali/shop"])
    assert command.main() == 2 and "No GitHub token" in capsys.readouterr().out


def test_guard_tells_the_mailbox(tmp_path):
    from app.sentinel.guard import Guard
    from tests.test_guard import FakePlatform
    news = []

    class News:
        def send(self, i): news.append(i.status)
        def finish(self): news.append("finish")

    platform = FakePlatform()
    guard = Guard(platform, Store(tmp_path), [], say=lambda _: None, news=News())
    guard.check_all()
    app = guard.apps["shop"]
    from app.sentinel.models import Problem
    guard._on_problem(app, platform.now(), platform.state, Problem(kind=Kind.STOPPED, title="Stopped", since=platform.now()), [])
    guard._close(app, platform.now(), "ok")
    guard.finish()
    assert news == ["open", "recovered", "finish"]

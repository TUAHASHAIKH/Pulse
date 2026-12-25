"""The review button of the dashboard: what changed in the project on this computer."""

import subprocess

import pytest
from fastapi.testclient import TestClient

from app import main
from app.context.diff_parser import parse_diff
from app.models.agent_models import ReviewAPIResponse


def git(folder, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t.test", *args], cwd=folder, check=True, capture_output=True)


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A repository with a committed file in it. The server runs in another folder."""
    folder = tmp_path / "project"
    (folder / "web").mkdir(parents=True)
    for name in ("app.py", "web/café.js", "yarn.lock"):
        (folder / name).write_text("old = 1\n", encoding="utf-8")
    git(folder, "init", "-q")
    git(folder, "add", ".")
    git(folder, "commit", "-qm", "start")
    monkeypatch.setattr(main, "get_project_root", lambda: str(tmp_path))
    return folder


@pytest.fixture
def review(monkeypatch):
    """Sends the request of the review button. Gives the request the review gets, or the answer if there is none."""
    seen = []

    async def run_review(request):
        seen.append(request)
        return ReviewAPIResponse(status="completed")

    monkeypatch.setattr(main, "run_review", run_review)

    def send(folder):
        answer = TestClient(main.app).post("/api/review", json={"project_root": str(folder)})
        return seen[-1] if seen else answer.json()
    return send


def change(folder, *names):
    for name in names:
        (folder / name).write_text("new = 2\n", encoding="utf-8")


def test_the_project_in_the_request_is_reviewed(project, review):
    """It always looked in the folder where the server was started."""
    change(project, "app.py")
    request = review(project)
    assert parse_diff(request.diff).files == ["app.py"] and request.project_root == str(project)


@pytest.mark.parametrize("setting", [
    ("color.ui", "always"), ("diff.noprefix", "true"), ("diff.mnemonicPrefix", "true"), ("diff.external", "echo"),
])
def test_personal_git_settings_do_not_matter(project, review, setting):
    git(project, "config", *setting)
    change(project, "app.py", "web/café.js", "yarn.lock")
    assert sorted(parse_diff(review(project).diff).files) == ["app.py", "web/café.js"]


def test_paths_fit_when_the_project_is_a_part_of_a_repository(project, review):
    change(project, "app.py", "web/café.js")
    assert parse_diff(review(project / "web").diff).files == ["café.js"]


def test_staged_changes_come_first_unless_they_are_only_a_lock_file(project, review):
    change(project, "app.py", "yarn.lock")
    git(project, "add", "yarn.lock")
    assert parse_diff(review(project).diff).files == ["app.py"]
    change(project, "web/café.js")
    git(project, "add", "web")
    assert parse_diff(review(project).diff).files == ["web/café.js"]


def test_the_answer_says_why_there_is_nothing_to_review(project, review, tmp_path):
    assert "git add" in review(project)["message"]
    assert "not a git repository" in review(tmp_path)["message"]
    assert "git could not be started" in review(tmp_path / "gone")["message"]


def test_the_list_of_reviews_says_what_started_them(project, review, monkeypatch):
    """`pulse review` and `git push` were listed as "dashboard" too."""
    change(project, "app.py")
    assert review(project).source.value == "manual"
    seen = []

    async def run_review(request):
        seen.append(request.source.value)
        return ReviewAPIResponse()
    monkeypatch.setattr(main, "run_review", run_review)
    TestClient(main.app).post("/api/review", json={"diff": "+x", "project_root": str(project)})
    assert seen == ["cli"]


@pytest.mark.parametrize("hook, installed", [(None, False), ("#!/bin/sh\nnpm test\n", False), ("#!/bin/sh\npulse review --push || exit $?\n", True)])
def test_the_dashboard_knows_whether_a_push_is_reviewed(project, monkeypatch, hook, installed):
    """The setting was shown as "On" while git had no hook to start Pulse with."""
    monkeypatch.setattr(main, "get_project_root", lambda: str(project))
    if hook:
        (project / ".git" / "hooks").mkdir(exist_ok=True)
        (project / ".git" / "hooks" / "pre-push").write_text(hook, encoding="utf-8")
    assert TestClient(main.app).get("/api/push-hook").json() == {"installed": installed}

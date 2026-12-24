"""From a GitHub issue to a pull request, with a pretend GitHub and a real git remote."""

import asyncio

import pytest

from app.heal.from_issue import heal_issue
from app.heal.git_code import HealError
from app.integrations.github_issues import GitHubError, body, labels
from tests.test_guard_github import FakeGitHub
from tests.test_heal import CRASHED, LIKE_LIVE, PASSED, git, incident, lab, project  # noqa: F401  (fixtures)


@pytest.fixture
def remote(project, tmp_path):  # noqa: F811
    """The app's repository on GitHub, and the copy that the workflow checks out."""
    git(tmp_path, "clone", "-q", "--bare", str(project), "remote.git")
    git(tmp_path, "clone", "-q", "remote.git", "copy")
    copy = tmp_path / "copy"
    for key, value in {"user.name": "T", "user.email": "t@example.invalid", "core.autocrlf": "false"}.items():
        git(copy, "config", key, value)
    return tmp_path / "remote.git", copy


def answer(fake, copy, tmp_path, key=lambda: "anthropic"):
    i = incident(commit=git(copy, "rev-parse", "origin/main"))
    fake.client().open_issue("t", body(i), labels(i))
    code = asyncio.run(heal_issue(fake.client(), 1, tmp_path / "work", copy, lambda _: None, lambda _: None, key))
    return code, i


def test_a_verified_fix_becomes_a_draft_pull_request(remote, lab, tmp_path):  # noqa: F811
    fake = FakeGitHub()
    lab(PASSED, LIKE_LIVE, LIKE_LIVE, PASSED, PASSED, test="test('empty cart', () => {});")
    code, i = answer(fake, remote[1], tmp_path)
    pull = fake.pulls[0]
    assert code == 0 and pull["draft"] and (pull["head"], pull["base"]) == (f"pulse/fix-{i.id}", "main")
    assert "Fixes #1" in pull["body"] and "Verified" in pull["body"]
    assert "(items || []).length" in git(remote[0], "show", f"{pull['head']}:cart.js")
    assert fake.comments[-1][0] == 1 and "https://github.test/pull/9" in fake.comments[-1][1]
    # once more: another branch, nothing overwritten
    lab(CRASHED, PASSED)
    git(remote[1], "branch", "-D", pull["head"])
    git(remote[1], "fetch", "-q")
    answer(fake, remote[1], tmp_path)
    assert fake.pulls[1]["head"] == pull["head"] + "-2"


def test_the_pull_request_goes_to_the_branch_that_was_released(remote, lab, tmp_path):  # noqa: F811
    bare, copy = remote
    git(copy, "checkout", "-qb", "release/2")
    git(copy, "commit", "-q", "--allow-empty", "-m", "release 2")
    git(copy, "push", "-q", "origin", "release/2")
    fake = FakeGitHub()
    lab(CRASHED, PASSED)
    i = incident(commit=git(copy, "rev-parse", "HEAD"))
    fake.client().open_issue("t", body(i), labels(i))
    asyncio.run(heal_issue(fake.client(), 1, tmp_path / "work", copy, lambda _: None, lambda _: None, lambda: "x"))
    assert fake.pulls[0]["base"] == "release/2"


def test_without_permission_for_pull_requests_it_gives_a_link(remote, lab, tmp_path):  # noqa: F811
    fake = FakeGitHub()
    fake.pulls_allowed = False
    lab(CRASHED, PASSED)
    _, i = answer(fake, remote[1], tmp_path)
    assert f"https://github.com/ali/shop/compare/main...pulse/fix-{i.id}?expand=1" in fake.comments[-1][1]


def test_no_fix_and_no_key_are_answered_too(remote, lab, tmp_path):  # noqa: F811
    fake = FakeGitHub()
    lab(CRASHED, CRASHED, CRASHED, CRASHED)
    assert answer(fake, remote[1], tmp_path)[0] == 0
    assert "No fix" in fake.comments[-1][1] and not fake.pulls and git(remote[0], "branch", "--list", "pulse/*") == ""

    def no_key():
        raise HealError("No AI key is set")
    with pytest.raises(HealError):
        answer(fake, remote[1], tmp_path, no_key)
    assert "No AI key" in fake.comments[-1][1]


def test_nothing_happens_in_a_public_repository(remote, tmp_path):
    fake = FakeGitHub(private=False)
    with pytest.raises(GitHubError, match="public"):
        answer(fake, remote[1], tmp_path)
    assert not fake.comments

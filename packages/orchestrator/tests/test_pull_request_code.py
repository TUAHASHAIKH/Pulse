"""Reading a pull request from GitHub: every page of files, and its code as a safe download."""

import asyncio
import io
import tarfile

import httpx
import pytest

from app.agents import fix_applicator, review_runner
from app.integrations import github_client as github_module
from app.integrations import pr_snapshot as snapshot_module
from app.integrations.github_client import GitHubClient
from app.models.agent_models import ReviewRequest, ReviewSource


def _client(handler):
    client = GitHubClient()
    client._client = httpx.AsyncClient(base_url="https://api.fake.test", transport=httpx.MockTransport(handler))
    return client


@pytest.mark.parametrize("total,requests", [(45, 1), (100, 2), (250, 3)])
def test_every_file_of_a_large_pull_request_is_read(total, requests):
    names, seen = [f"f{i}.py" for i in range(total)], []

    def handler(request):
        size, page = int(request.url.params.get("per_page", 30)), int(request.url.params.get("page", 1))
        seen.append(page)
        return httpx.Response(200, json=[{"filename": n} for n in names[(page - 1) * size:page * size]])

    files = asyncio.run(_client(handler).fetch_pr_files("a/b", 1))
    assert [f["filename"] for f in files] == names and len(seen) == requests


def _archive(entries):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            if data is None:
                info.type, info.linkname = tarfile.SYMTYPE, "../../secret"
                tar.addfile(info)
            else:
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def _use(monkeypatch, archive):
    def handler(request):
        if request.url.path.endswith("/pulls/7"):
            return httpx.Response(200, json={"head": {"sha": "newest"}})
        if request.url.host == "api.fake.test":  # GitHub redirects to its download host
            return httpx.Response(302, headers={"Location": f"https://files.fake.test{request.url.path}"})
        assert request.url.path == "/repos/a/b/tarball/newest"
        return httpx.Response(200, content=archive)

    monkeypatch.setattr(snapshot_module, "github_client", _client(handler))


def test_snapshot_holds_the_code_and_is_removed_afterwards(monkeypatch):
    _use(monkeypatch, _archive([("a-b-newest/src/app.py", b"x = 1\n")]))

    async def go():
        async with snapshot_module.pr_snapshot("a/b", 7) as (folder, sha):
            root = snapshot_module.Path(folder)
            assert sha == "newest" and (root / "src/app.py").read_bytes() == b"x = 1\n"
            return root

    assert not asyncio.run(go()).parent.exists()


def test_snapshot_never_writes_outside_its_folder(monkeypatch, tmp_path):
    archive, dest = tmp_path / "x" / "a.tar.gz", tmp_path / "x" / "code"
    dest.mkdir(parents=True)
    archive.write_bytes(_archive([("r/ok.py", b"1"), ("r/../../../evil.py", b"2"), ("r/link", None)]))
    assert snapshot_module.extract_archive(archive, dest) == 1
    assert sorted(p.name for p in tmp_path.rglob("*") if p.is_file()) == ["a.tar.gz", "ok.py"]


def test_oversized_snapshot_is_refused_and_removed(monkeypatch, tmp_path):
    _use(monkeypatch, _archive([("r/app.py", b"x" * 100)]))
    monkeypatch.setattr(snapshot_module, "MAX_ARCHIVE_BYTES", 10)
    monkeypatch.setattr(snapshot_module.tempfile, "mkdtemp", lambda prefix: str(tmp_path / "t"))
    (tmp_path / "t").mkdir()

    async def go():
        async with snapshot_module.pr_snapshot("a/b", 7):
            raise AssertionError("must not open")

    with pytest.raises(RuntimeError, match="MB"):
        asyncio.run(go())
    assert not (tmp_path / "t").exists()


@pytest.mark.parametrize("answer, token, helps", [
    (httpx.Response(401, json={"message": "Bad credentials"}), "t", "refused the token"),
    (httpx.Response(404, json={"message": "Not Found"}), "", "pulse init"),                      # a private repository looks like this
    (httpx.Response(404, json={"message": "Not Found"}), "t", "PR #7 of acme/shop"),
    (httpx.Response(403, json={"message": "Resource not accessible by personal access token"}), "t", "Resource not accessible"),
    (httpx.Response(403, headers={"x-ratelimit-remaining": "0"}, json={"message": "API rate limit exceeded"}), "", "limit"),
    (httpx.Response(406, json={"message": "Sorry, the diff exceeded the maximum number of lines (20000)"}), "t", "20000"),
    (httpx.Response(502, text="<html>"), "t", "502"),
    (httpx.ConnectError(""), "t", "can't be reached"),
])
def test_a_refusal_of_github_is_explained(monkeypatch, tmp_path, answer, token, helps):
    """It said: Client error '401 Unauthorized' for url ... For more information check: https://developer.mozilla.org/..."""
    def handler(request):
        if isinstance(answer, Exception):
            raise answer
        return answer

    client = _client(handler)
    monkeypatch.setattr(github_module.settings, "github_token", token)
    for module in (review_runner, fix_applicator):
        monkeypatch.setattr(module, "github_client", client)
    request = ReviewRequest(diff="", repo="acme/shop", pr_number=7, source=ReviewSource.MANUAL, project_root=str(tmp_path))
    patch = "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n"

    async def all_three():
        return (
            await review_runner.run_review(request),
            await fix_applicator.post_as_pr_comment(patch, "why", "T", "acme/shop", 7),
            await fix_applicator.commit_to_branch(patch, "why", "T", "0a1b2c3d", "acme/shop", 7),
        )

    for said in asyncio.run(all_three()):
        assert helps in said.message
        assert "http" not in said.message and "\n" not in said.message

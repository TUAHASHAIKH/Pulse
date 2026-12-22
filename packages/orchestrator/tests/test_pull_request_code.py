"""Reading a pull request from GitHub: every page of files, and its code as a safe download."""

import asyncio
import io
import tarfile

import httpx
import pytest

from app.integrations import pr_snapshot as snapshot_module
from app.integrations.github_client import GitHubClient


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

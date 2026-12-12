"""Safety rules that can be checked without Docker or GitHub: what the sandbox is given,
what a delivered fix is allowed to touch, and which files a repeated audit reads."""

import asyncio
import base64
import io
import tarfile

from app import state_tracker
from app.agents import fix_applicator
from app.sandbox.docker_runner import DockerRunner

PATCH = "--- a/app.py\n+++ b/app.py\n@@ -1,1 +1,1 @@\n-x = eval(y)\n+x = int(y)\n"


class FakeContainer:
    id, short_id = "abc", "abc"

    def __init__(self):
        self.files = []

    def start(self):
        pass

    def put_archive(self, path, data):
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            self.files = tar.getnames()


def _sandbox(monkeypatch, project):
    container, options = FakeContainer(), {}

    class Containers:
        def create(self, **kwargs):
            options.update(kwargs)
            return container

    runner = DockerRunner()

    async def image_ready():
        pass

    monkeypatch.setattr(runner, "ensure_image", image_ready)
    monkeypatch.setattr(runner, "_get_client", lambda: type("Client", (), {"containers": Containers()})())
    asyncio.run(runner.create_sandbox(str(project)))
    return options, container.files


def test_sandbox_is_requested_without_network_or_host_access(monkeypatch, tmp_path):
    options, _ = _sandbox(monkeypatch, tmp_path)
    assert options["network_mode"] == "none"
    assert options["mem_limit"] and options["nano_cpus"] > 0
    assert not any(options.get(k) for k in ("volumes", "mounts", "privileged"))


def test_sandbox_copy_leaves_out_pulse_config_and_heavy_folders(monkeypatch, tmp_path):
    """.pulse/config.json holds the API key: it must never reach code under test."""
    for name in ("app.py", ".pulse/config.json", ".git/HEAD", "node_modules/x/index.js", ".venv/a.py"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
    _, files = _sandbox(monkeypatch, tmp_path)
    assert files == ["app.py"]


def test_fix_branch_never_writes_to_another_branch(monkeypatch):
    writes = []

    class Reply:
        status_code = 200

        def __init__(self, data):
            self._data = data

        def raise_for_status(self):
            pass

        def json(self):
            return self._data

    class FakeGitHub:
        async def get(self, url, params=None):
            if "/contents/" in url:
                return Reply({"content": base64.b64encode(b"x = eval(y)\n").decode()})
            return Reply({"head": {"sha": "head"}, "tree": {"sha": "tree"}})

        async def post(self, url, json=None):
            writes.append((url, json))
            return Reply({"sha": "new"})

        async def patch(self, url, json=None):
            writes.append((url, json))
            return Reply({})

    monkeypatch.setattr(fix_applicator.github_client, "_get_client", lambda: FakeGitHub())
    result = asyncio.run(fix_applicator.commit_to_branch(
        PATCH, "why", "eval", review_id="r1", repo="acme/shop", pr_number=7))
    assert result.success, result.message
    refs = [json["ref"] for url, json in writes if url.endswith("/git/refs")]
    moved = [url for url, _ in writes if "/git/refs/heads/" in url]
    assert refs == ["refs/heads/pulse/fix-r1"]
    assert all(url.endswith("/git/refs/heads/pulse/fix-r1") for url in moved)
    assert not any("merge" in url or "/pulls" in url for url, _ in writes)


def test_repeated_audit_reads_only_changed_files(monkeypatch, tmp_path):
    monkeypatch.setattr(state_tracker, "_get_state_path", lambda: tmp_path / ".pulse" / "state.json")
    (tmp_path / "a.py").write_text("a = 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("b = 1\n", encoding="utf-8")

    def scan(force=False):
        return state_tracker.get_files_needing_scan(str(tmp_path), force_full=force)[0]

    assert len(scan()) == 2
    state = state_tracker.load_state()
    for name in ("a.py", "b.py"):
        state_tracker.update_file_state(state, name, state_tracker.file_sha256(tmp_path / name), 0)
    state_tracker.save_state(state)
    assert scan() == []
    (tmp_path / "b.py").write_text("b = 2\n", encoding="utf-8")
    assert [p.name for p in scan()] == ["b.py"]
    assert len(scan(force=True)) == 2

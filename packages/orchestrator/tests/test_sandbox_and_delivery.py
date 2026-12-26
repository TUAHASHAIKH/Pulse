"""Safety rules that can be checked without Docker or GitHub: what the sandbox is given,
what a delivered fix is allowed to touch, and which files a repeated audit reads."""

import asyncio
import base64
import sys
import tarfile
import threading
import types

import httpx
import pytest

from app import state_tracker
from app.agents import fix_applicator
from app.sandbox.docker_runner import DockerRunner
from app.sandbox.test_plan import plan_tests

PATCH = "--- a/app.py\n+++ b/app.py\n@@ -1,1 +1,1 @@\n-x = eval(y)\n+x = int(y)\n"


class FakeContainer:
    id, short_id = "abc", "abc"

    def __init__(self):
        self.files = []

    def start(self):
        pass

    def put_archive(self, path, data):
        with tarfile.open(fileobj=data) as tar:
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


def test_a_sandbox_that_was_left_behind_ends_by_itself(monkeypatch, tmp_path):
    """When Pulse was closed during a repair, the box ran on for ever and kept its memory."""
    options, _ = _sandbox(monkeypatch, tmp_path)
    assert options.get("auto_remove") is True
    assert 60 < int(options["command"].removeprefix("sleep ")) <= 60 * 60


def test_sandbox_copy_leaves_out_pulse_config_and_heavy_folders(monkeypatch, tmp_path):
    """.pulse/config.json holds the API key: it must never reach code under test."""
    for name in ("app.py", ".pulse/config.json", ".git/HEAD", "node_modules/x/index.js", ".venv/a.py"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
    _, files = _sandbox(monkeypatch, tmp_path)
    assert files == ["app.py"]


class SlowDocker:
    """Notes every call that would freeze the server: Docker can take a minute to answer."""

    id = short_id = "abc"
    labels = {}

    def __init__(self, broken=False):
        self.on_the_event_loop, self.broken = [], broken

    def __getattr__(self, name):
        if name in ("images", "containers"):
            return self

        def call(*args, **kwargs):
            if threading.current_thread() is threading.main_thread():
                self.on_the_event_loop.append(name)
            if name == "exec_run":
                if self.broken:
                    raise ConnectionError("Docker went away")
                return types.SimpleNamespace(exit_code=0, output=b"PULSE_NOT_INSTALLED left-pad")
            return [] if name == "list" else self
        return call


def _docker(monkeypatch, client):
    monkeypatch.setitem(sys.modules, "docker", types.SimpleNamespace(from_env=lambda: client.connect() and client))
    return DockerRunner()


def test_the_server_goes_on_while_docker_works(monkeypatch, tmp_path):
    client = SlowDocker()
    runner = _docker(monkeypatch, client)
    (tmp_path / "requirements.txt").write_text("requests\n")

    async def everything():
        assert await runner.is_available()
        plan = plan_tests(str(tmp_path), "app.py")
        image, problem = await runner.prepare(plan)
        box = await runner.create_sandbox(str(tmp_path), image)
        assert await runner.apply_patch(box, PATCH) and (await runner.run_tests(box, "pytest")).passed
        await runner.cleanup(box)

    monkeypatch.setattr(client, "attrs", {}, raising=False)
    asyncio.run(everything())
    assert client.on_the_event_loop == []


@pytest.mark.parametrize("step", [lambda runner: runner.apply_patch("abc", PATCH), lambda runner: runner.run_tests("abc", "pytest")])
def test_a_docker_error_is_not_reported_as_a_bad_fix(monkeypatch, step):
    with pytest.raises(ConnectionError):
        asyncio.run(step(_docker(monkeypatch, SlowDocker(broken=True))))


class FakeGitHub:
    """A small in-memory repository: PR head "head" holds `text` as app.py."""

    def __init__(self, text):
        self.commits, self.blobs, self.trees = {"head": {"app.py": text}}, {}, {}
        self.refs, self.writes = {}, []

    @staticmethod
    def _reply(data=None, status=200):
        return httpx.Response(status, json=data or {}, request=httpx.Request("GET", "https://fake.test"))

    async def get(self, url, params=None):
        if "/contents/" in url:
            text = self.commits[params["ref"]][url.split("/contents/")[1]]
            return self._reply({"content": base64.b64encode(text.encode("utf-8", "surrogateescape")).decode()})
        if "/git/trees/" in url:
            return self._reply({"tree": [{"path": "app.py", "mode": "100755", "type": "blob"}]})
        if "/git/ref/heads/" in url:
            sha = self.refs.get("refs/heads/" + url.split("/git/ref/heads/")[1])
            return self._reply({"object": {"sha": sha}}) if sha else self._reply(status=404)
        if "/git/commits/" in url:
            return self._reply({"tree": {"sha": url.rsplit("/", 1)[1]}})  # a commit's tree has its name
        return self._reply({"head": {"sha": "head"}})

    async def post(self, url, json=None):
        self.writes.append((url, json))
        sha = f"sha{len(self.writes)}"
        if url.endswith("/git/blobs"):
            assert json["encoding"] == "base64"
            self.blobs[sha] = base64.b64decode(json["content"]).decode("utf-8", "surrogateescape")
        elif url.endswith("/git/trees"):
            self.trees[sha] = {**self.commits[json["base_tree"]], **{e["path"]: self.blobs[e["sha"]] for e in json["tree"]}}
        elif url.endswith("/git/commits"):
            self.commits[sha] = self.trees[json["tree"]]
        elif url.endswith("/git/refs"):
            self.refs[json["ref"]] = json["sha"]
        return self._reply({"sha": sha})

    async def patch(self, url, json=None):
        self.writes.append((url, json))
        self.refs["refs/heads/" + url.split("/git/refs/heads/")[1]] = json["sha"]
        return self._reply()


def _send(patch, review_id="r1"):
    return asyncio.run(fix_applicator.commit_to_branch(
        patch, "why", "eval", review_id=review_id, repo="acme/shop", pr_number=7))


def test_fix_branch_never_writes_to_another_branch(monkeypatch):
    github = FakeGitHub("x = eval(y)\n")
    monkeypatch.setattr(fix_applicator.github_client, "_get_client", lambda: github)
    result = _send(PATCH)
    assert result.success, result.message
    assert list(github.refs) == ["refs/heads/pulse/fix-r1"]
    assert not any("merge" in url or "/pulls" in url for url, _ in github.writes)


def test_fix_branch_keeps_the_rest_of_the_file_and_its_mode(monkeypatch):
    """Other bytes than UTF-8 were replaced, and an executable script lost its permission."""
    github = FakeGitHub("# caf\udce9\r\nx = eval(y)\r\n")
    monkeypatch.setattr(fix_applicator.github_client, "_get_client", lambda: github)
    result = _send(PATCH)
    assert result.success and result.files_changed == ["app.py"]
    assert github.commits[github.refs["refs/heads/pulse/fix-r1"]]["app.py"] == "# caf\udce9\r\nx = int(y)\r\n"
    assert [e["mode"] for url, json in github.writes if url.endswith("/git/trees") for e in json["tree"]] == ["100755"]


def test_second_fix_is_added_to_the_branch_not_put_in_place_of_the_first(monkeypatch):
    github = FakeGitHub("x = eval(y)\nkeep = 1\nz = eval(w)\n")
    monkeypatch.setattr(fix_applicator.github_client, "_get_client", lambda: github)
    assert _send(PATCH).success
    assert _send(PATCH.replace("x =", "z =").replace("(y)", "(w)")).success
    branch = github.commits[github.refs["refs/heads/pulse/fix-r1"]]
    assert branch["app.py"] == "x = int(y)\nkeep = 1\nz = int(w)\n"

    again = _send(PATCH)  # the same button pressed twice
    assert again.success and "already on branch" in again.message
    assert not any((json or {}).get("force") for _, json in github.writes)


def test_a_patch_saved_without_its_secret_is_never_applied(tmp_path):
    (tmp_path / "app.py").write_text("x = eval(y)\n", encoding="utf-8")
    patch = PATCH.replace("int(y)", '"<REDACTED_SECRET>"')
    result = asyncio.run(fix_applicator.apply_locally(patch, str(tmp_path)))
    assert not result.success and "Repair the finding again" in result.message
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "x = eval(y)\n"
    assert not _send(patch).success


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

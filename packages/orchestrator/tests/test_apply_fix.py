"""Writing a fix into the user's files: the right file, the right line, and nothing else."""

import asyncio
import subprocess

import pytest
from fastapi.testclient import TestClient

from app import main, settings_store
from app.agents import review_runner
from app.agents.fix_applicator import apply_locally, auto_deliver_repairs
from app.models.agent_models import RepairResult, ReviewRequest

PATCH = "--- a/{0}\n+++ b/{0}\n@@ -1,3 +1,3 @@\n one\n-two\n+TWO\n three\n"


def apply(patch, root):
    return asyncio.run(apply_locally(patch, str(root)))


@pytest.mark.parametrize("before, after", [
    (b"one\ntwo\nthree\n", b"one\nTWO\nthree\n"),
    (b"one\r\ntwo\r\nthree\r\n", b"one\r\nTWO\r\nthree\r\n"),
    (b"one\ntwo\nthree\ncaf\xe9\x0c\n", b"one\nTWO\nthree\ncaf\xe9\x0c\n"),
])
def test_only_the_fixed_line_changes(tmp_path, before, after):
    """On Windows the fixed line got other line endings, and characters that aren't UTF-8 were lost."""
    (tmp_path / "a.txt").write_bytes(before)
    result = apply(PATCH.format("a.txt"), tmp_path)
    assert result.success and result.files_changed == ["a.txt"]
    assert (tmp_path / "a.txt").read_bytes() == after


def test_a_copy_with_the_same_name_is_left_alone(tmp_path):
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist" / "login.py").write_bytes(b"one\ntwo\nthree\n")
    result = apply(PATCH.format("src/login.py"), tmp_path)
    assert not result.success and "src/login.py" in result.message
    assert (tmp_path / "dist" / "login.py").read_bytes() == b"one\ntwo\nthree\n"


def test_nothing_is_written_outside_the_project(tmp_path):
    (tmp_path / "project").mkdir()
    (tmp_path / "victim.txt").write_bytes(b"one\ntwo\nthree\n")
    assert not apply(PATCH.format("../victim.txt"), tmp_path / "project").success
    assert (tmp_path / "victim.txt").read_bytes() == b"one\ntwo\nthree\n"


def test_two_files_or_none(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"one\ntwo\nthree\n")
    (tmp_path / "b.txt").write_bytes(b"changed since\n")
    assert not apply(PATCH.format("a.txt") + PATCH.format("b.txt"), tmp_path).success
    assert (tmp_path / "a.txt").read_bytes() == b"one\ntwo\nthree\n"


def test_success_means_the_file_changed(tmp_path):
    """In a subfolder of a repository, git skipped such a patch and still reported success."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    app = tmp_path / "app"
    app.mkdir()
    (app / "a.txt").write_bytes(b"one\ntwo\nthree\n")
    assert apply("diff --git a/a.txt b/a.txt\n" + PATCH.format("a.txt"), app).success
    assert b"TWO" in (app / "a.txt").read_bytes()


def test_pressing_apply_twice_is_harmless(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"one\nthree\n")
    patch = "--- a/a.txt\n+++ b/a.txt\n@@ -1,1 +1,2 @@\n one\n+two\n"
    assert apply(patch, tmp_path).success
    again = apply(patch, tmp_path)
    assert again.success and "already" in again.message
    assert (tmp_path / "a.txt").read_bytes() == b"one\ntwo\nthree\n"


def test_the_same_code_elsewhere_is_not_touched_by_a_second_press(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"one\ntwo\nthree\n" * 2)
    assert apply(PATCH.format("a.txt"), tmp_path).success
    assert "already" in apply(PATCH.format("a.txt"), tmp_path).message
    assert (tmp_path / "a.txt").read_bytes() == b"one\nTWO\nthree\none\ntwo\nthree\n"


def test_code_that_was_indented_differently_still_gets_the_fix(tmp_path):
    (tmp_path / "a.py").write_bytes(b"def f():\n\tone\n\ttwo\n\tthree\n")
    patch = "--- a/a.py\n+++ b/a.py\n@@ -1,4 +1,4 @@\n def f():\n     one\n-    two\n+    TWO\n     three\n"
    assert apply(patch, tmp_path).success
    assert b"TWO" in (tmp_path / "a.py").read_bytes()


def test_the_fix_goes_to_the_project_that_was_reviewed(tmp_path, monkeypatch):
    """`pulse review` in project B, with a server that was started in project A, changed project A."""
    mine, other = tmp_path / "a", tmp_path / "b"
    for folder in (mine, other):
        folder.mkdir()
        (folder / "a.txt").write_bytes(b"one\ntwo\nthree\n")
    fix = RepairResult(finding_index=0, finding_title="t", finding_file="a.txt", status="succeeded", patch=PATCH.format("a.txt"))
    review = {"results": [], "repair_results": [fix], "request": ReviewRequest(diff="", project_root=str(other))}
    monkeypatch.setitem(review_runner._review_store, "rB", review)
    monkeypatch.setattr(main, "get_project_root", lambda: str(mine))
    client = TestClient(main.app)

    checked = client.post("/api/fix/apply-all", json={"review_id": "rB", "dry_run": True}).json()
    assert checked["files_changed"] == ["a.txt"]
    assert client.post("/api/fix/apply-local", json={"review_id": "rB", "finding_index": 0}).json()["success"]
    assert b"TWO" in (other / "a.txt").read_bytes() and b"TWO" not in (mine / "a.txt").read_bytes()
    assert "not found" in client.post("/api/fix/apply-local", json={"review_id": "none", "finding_index": 0}).json()["message"]
    assert "No repair" in client.post("/api/fix/apply-local", json={"review_id": "rB", "finding_index": 7}).json()["message"]


def test_a_pull_requests_fix_is_not_written_into_the_local_copy(tmp_path, monkeypatch):
    """With "Apply locally" as the setting, somebody's pull request changed the owner's own files."""
    (tmp_path / "a.txt").write_bytes(b"one\ntwo\nthree\n")
    monkeypatch.setattr(settings_store, "get_setting", lambda key, default=None: "local" if key == "fix_delivery" else default)
    fix = RepairResult(finding_index=0, finding_title="t", finding_file="a.txt", status="succeeded", patch=PATCH.format("a.txt"))
    assert asyncio.run(auto_deliver_repairs([fix], "r", str(tmp_path), repo="o/r", pr_number=1)) == []
    assert (tmp_path / "a.txt").read_bytes() == b"one\ntwo\nthree\n"
    assert asyncio.run(auto_deliver_repairs([fix], "r", str(tmp_path)))[0].success  # a local review still gets it

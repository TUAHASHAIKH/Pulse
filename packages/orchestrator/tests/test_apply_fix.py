"""Writing a fix into the user's files: the right file, the right line, and nothing else."""

import asyncio
import subprocess

import pytest

from app.agents.fix_applicator import apply_locally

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

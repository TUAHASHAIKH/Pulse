"""An AI's patch is fitted to the real file, and changes nothing else in it."""

import subprocess

import pytest

from app.validation.patches import DoesNotFit, apply_to_text, clean, fit, is_applied, is_in_text, parse

PATCH = "--- a/{0}\n+++ b/{0}\n@@ -1,3 +1,3 @@\n one\n-two\n+TWO\n three\n"


def put(root, name, content: bytes):
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_bytes(content)


def git_apply(root, patch: str):
    """What git makes of the fitted patch, without any of its forgiving options."""
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "core.autocrlf=false", "apply", "-"], input=patch.encode("utf-8", "surrogateescape"), check=True)


@pytest.mark.parametrize("before, after", [
    (b"one\ntwo\nthree\n", b"one\nTWO\nthree\n"),
    (b"one\r\ntwo\r\nthree\r\n", b"one\r\nTWO\r\nthree\r\n"),                       # Windows line endings
    (b"one\ntwo\nthree\nfour\r\nfi\x0cve\n", b"one\nTWO\nthree\nfour\r\nfi\x0cve\n"),    # mixed, and a form feed
    (b"one  \ntwo\t\nthree\n", b"one  \nTWO\nthree\n"),                            # spaces at line ends
    (b"zero\none\ntwo\nthree\ncaf\xe9\n", b"zero\none\nTWO\nthree\ncaf\xe9\n"),       # not UTF-8, and wrong line numbers
    (b"\xef\xbb\xbfzero\r\none\r\ntwo\r\nthree", b"\xef\xbb\xbfzero\r\none\r\nTWO\r\nthree"),  # a BOM, no last line break
    (b"other\ntwo\nmore\nlines\n", b"other\nTWO\nmore\nlines\n"),                     # only the removed line is known
])
def test_only_the_changed_line_changes_and_git_agrees(tmp_path, before, after):
    put(tmp_path, "a.txt", before)
    fitted = fit(PATCH.format("a.txt"), tmp_path)
    assert fitted.contents == {"a.txt": after}
    assert (tmp_path / "a.txt").read_bytes() == before  # fit only looks
    git_apply(tmp_path, fitted.patch)
    assert (tmp_path / "a.txt").read_bytes() == after


def test_whole_lines_only():
    hunks = parse("--- a/a\n+++ b/a\n@@ -1 +1 @@\n-line 2\n+new\n")[0].hunks
    assert apply_to_text("line 20\nline 2\n", hunks) == "line 20\nnew\n"
    with pytest.raises(DoesNotFit):
        apply_to_text("line 20\n", hunks)  # only its start looks like "line 2"


def test_the_line_number_decides_between_equal_places():
    content = "x\none\ntwo\nthree\ny\none\ntwo\nthree\n"
    hunks = parse(PATCH.format("a").replace("-1,3 +1,3", "-6,3 +6,3"))[0].hunks
    assert apply_to_text(content, hunks) == "x\none\ntwo\nthree\ny\none\nTWO\nthree\n"
    with pytest.raises(DoesNotFit):
        apply_to_text(content, parse(PATCH.format("a"))[0].hunks)  # line 1 is neither of them


def test_a_path_stays_in_the_project(tmp_path):
    root = tmp_path / "project"
    put(tmp_path, "out.txt", b"one\ntwo\nthree\n")
    put(root, ".pulse/config.json", b"one\ntwo\nthree\n")
    for name in ("../out.txt", ".pulse/config.json", ".git/config"):
        with pytest.raises(DoesNotFit, match="outside the project"):
            fit(PATCH.format(name), root)


def test_another_file_with_the_same_name_is_not_used(tmp_path):
    put(tmp_path, "dist/login.py", b"one\ntwo\nthree\n")
    with pytest.raises(DoesNotFit, match="not found: src/login.py"):
        fit(PATCH.format("src/login.py"), tmp_path)


def test_one_file_that_does_not_fit_stops_the_whole_patch(tmp_path):
    put(tmp_path, "a.txt", b"one\ntwo\nthree\n")
    put(tmp_path, "b.txt", b"something else\n")
    with pytest.raises(DoesNotFit, match="b.txt"):
        fit(PATCH.format("a.txt") + PATCH.format("b.txt"), tmp_path)


def test_a_new_file(tmp_path):
    patch = "--- /dev/null\n+++ b/src/new.py\n@@ -0,0 +1,2 @@\n+a = 1\n+b = 2\n"
    fitted = fit(patch, tmp_path)
    assert fitted.contents == {"src/new.py": b"a = 1\nb = 2\n"}
    git_apply(tmp_path, fitted.patch)
    assert (tmp_path / "src/new.py").read_bytes() == b"a = 1\nb = 2\n"


def test_what_is_already_there_is_recognised(tmp_path):
    put(tmp_path, "a.txt", b"zero\r\none\r\nTWO\r\nthree\r\n")
    assert is_applied(PATCH.format("a.txt"), tmp_path)
    put(tmp_path, "a.txt", b"one\ntwo\nthree\n")
    assert not is_applied(PATCH.format("a.txt"), tmp_path)
    assert not is_applied("", tmp_path)


@pytest.mark.parametrize("content, applied", [
    ("safe()\nx = 1\neval(y)\n", False),    # the new code is there, but so is the old
    ("x = 1\nsafe()\n", True),
    ("changed = 1\nsafe()\nx = 2\n", True),  # the lines around it changed since
    ("nothing of it\n", False),
])
def test_old_code_that_is_still_there_means_not_applied(content, applied):
    hunks = parse("--- a/a\n+++ b/a\n@@ -1,2 +1,2 @@\n x = 1\n-eval(y)\n+safe()\n")[0].hunks
    assert is_in_text(content, hunks) is applied


def test_fences_and_git_headers_around_the_patch_are_ignored():
    messy = (
        "```diff\ndiff --git a/a.md b/a.md\nindex 111..222 100644\n--- a/a.md\n+++ b/a.md\n@@ -1,9 +1,9 @@ title\n # T\n ```js\n-a\n+b\n ```\n\n"
        "diff --git a/b.sql b/b.sql\nindex 333..444 100644\n--- a/b.sql\n+++ b/b.sql\n@@ @@\nSELECT 1;\n--- old note\n+-- new note\n\n SELECT 2;\n```\n"
    )
    assert clean(messy) == (
        "--- a/a.md\n+++ b/a.md\n@@ -1,4 +1,4 @@\n # T\n ```js\n-a\n+b\n ```\n"
        "--- a/b.sql\n+++ b/b.sql\n@@ -1,4 +1,4 @@\n SELECT 1;\n--- old note\n+-- new note\n \n SELECT 2;\n"
    )
    assert parse(messy)[1].hunks[0].old == ["SELECT 1;", "-- old note", "", "SELECT 2;"]
    assert clean("no patch at all") == ""


def test_a_name_with_spaces(tmp_path):
    put(tmp_path, "my file.txt", b"one\ntwo\nthree\n")
    git_apply(tmp_path, fit(PATCH.format("my file.txt"), tmp_path).patch)
    assert b"TWO" in (tmp_path / "my file.txt").read_bytes()

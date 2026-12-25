"""Only a patch that fits, for the file of the finding, goes on to the tests."""

import subprocess

import pytest

from app.validation.patch_validator import validate_patch
from app.validation.patches import exact

PATCH = "--- a/{0}\n+++ b/{0}\n@@ -1,3 +1,3 @@\n one\n-two\n+TWO\n three\n"


def put(root, name, content=b"one\ntwo\nthree\n"):
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_bytes(content)


def test_a_patch_for_another_file_with_the_same_name_is_refused(tmp_path):
    put(tmp_path, "src/login.py")
    put(tmp_path, "other/login.py")
    result = validate_patch(PATCH.format("other/login.py"), str(tmp_path), "src/login.py")
    assert not result.valid and "modifies 'other/login.py'" in result.message


def test_a_shortened_path_is_completed(tmp_path):
    put(tmp_path, "src/auth/login.py")
    put(tmp_path, ".venv/auth/login.py")
    result = validate_patch(PATCH.format("auth/login.py"), str(tmp_path), "src/auth/login.py")
    assert result.valid and "+++ b/src/auth/login.py" in result.cleaned_patch


@pytest.mark.parametrize("content", [b"one\r\ntwo\r\nthree\r\n", b"one \ntwo\nthree\n", b"0\n" * 40 + b"one\ntwo\nthree\n"])
def test_git_applies_the_patch_that_goes_to_the_sandbox(tmp_path, content):
    """The sandbox only has plain `git apply`, which refused what the check before it had accepted."""
    put(tmp_path, "a.txt", content)
    result = validate_patch(PATCH.format("a.txt").replace("-1,3 +1,3", "-7,9 +7,2"), str(tmp_path), "a.txt")
    assert result.valid and "\r" not in result.cleaned_patch
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    patch = exact(result.cleaned_patch, tmp_path).encode()
    subprocess.run(["git", "-C", str(tmp_path), "-c", "core.autocrlf=false", "apply", "-"], input=patch, check=True)
    assert (tmp_path / "a.txt").read_bytes() == content.replace(b"two", b"TWO")


def test_a_patch_that_does_not_fit_says_why(tmp_path):
    put(tmp_path, "a.txt", b"something else\n")
    result = validate_patch(PATCH.format("a.txt"), str(tmp_path), "a.txt")
    assert not result.valid and "a.txt" in result.message
    assert not validate_patch("", str(tmp_path), "a.txt").valid
    assert not validate_patch("just words", str(tmp_path), "a.txt").valid

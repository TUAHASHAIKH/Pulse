"""Reading the project's files for the agents: only its own, and quickly."""

import time

import pytest

from app.context.context_builder import _resolve_file, read_full_file


@pytest.mark.parametrize("path", ["../secret.txt", "src/../../secret.txt", ".pulse/config.json", ".git/config", "/etc/passwd", "C:/Windows/win.ini", ""])
def test_a_path_from_an_answer_can_not_leave_the_project(tmp_path, path):
    """The file's text goes into the next prompt, so this could have sent the API key."""
    root = tmp_path / "project"
    for name in (".pulse/config.json", ".git/config"):
        (root / name).parent.mkdir(parents=True)
        (root / name).write_text("key")
    (tmp_path / "secret.txt").write_text("secret")
    assert read_full_file(str(root), path) is None


def test_a_missing_file_does_not_search_the_whole_project(tmp_path):
    for n in range(40):
        folder = tmp_path / "node_modules" / f"package-{n}"
        folder.mkdir(parents=True)
        for m in range(40):
            (folder / f"{m}.js").write_text("")
    start = time.perf_counter()
    for _ in range(20):
        assert _resolve_file(tmp_path, "src/removed.py") is None
    assert time.perf_counter() - start < 0.1

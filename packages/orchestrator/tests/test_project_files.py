"""Reading the project's files for the agents: only its own, and quickly."""

import time

import pytest

from app.agents.repair_agent import _build_user_message
from app.context.context_builder import _resolve_file, around, read_full_file
from app.models.agent_models import Finding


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


LONG = "import os\n" + "".join(f"value_{n} = {n}\n" for n in range(2, 3001))


def test_the_repair_agent_sees_the_flagged_code_of_a_long_file(tmp_path):
    """It only got the first 500 lines, and was told that this was the whole file."""
    (tmp_path / "big.py").write_text(LONG)
    finding = Finding(file="big.py", line=2500, severity="critical", category="bug", title="T", explanation="E")
    message = _build_user_message(finding, "", project_root=str(tmp_path))
    assert "value_2500 = 2500" in message and "import os" in message
    assert "are not shown" in message and len(message) < 14_000


def test_what_is_left_out_is_marked_with_its_lines():
    text = around(LONG, [1500, 2990], limit=2000)
    assert "value_1500 = 1500" in text and "value_3000 = 3000" in text and len(text) < 2200
    assert text.startswith("import os\nvalue_2 = 2\n") and "... (lines 31 to " in text
    assert around("a\nb\n", [2]) == "a\nb\n"
    assert around(LONG, [99_999]).endswith("value_3000 = 3000")
    assert len(around("x" * 500_000, [1])) < 3000


def test_other_steps_read_the_complete_file(tmp_path):
    (tmp_path / "big.py").write_text(LONG)
    assert read_full_file(str(tmp_path), "big.py") == LONG

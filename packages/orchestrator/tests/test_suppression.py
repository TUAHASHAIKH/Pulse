"""Suppressions: .pulseignore, inline pulse-ignore comments, false-positive feedback."""

import json

import pytest
from fastapi.testclient import TestClient

from app import settings_store
from app.context.diff_parser import parse_diff
from app.main import app
from app.models.agent_models import AgentResult, Finding, Severity
from app.validation.suppression import (
    apply_suppressions, filter_ignored_files, fingerprint, is_ignored_path, load_pulseignore,
)

DIFF = (
    "diff --git a/src/app.py b/src/app.py\n--- a/src/app.py\n+++ b/src/app.py\n"
    "@@ -0,0 +1,3 @@\n"
    "+x = eval(cmd)  # pulse-ignore\n"
    "+# pulse-ignore[sql-injection]\n"
    "+cur.execute(q % name)\n"
    "diff --git a/dist/bundle.min.js b/dist/bundle.min.js\n--- a/dist/bundle.min.js\n+++ b/dist/bundle.min.js\n"
    "@@ -0,0 +1,1 @@\n"
    "+var a=1;\n"
)


def _f(line, category, evidence="", file="src/app.py", title="t"):
    return Finding(file=file, line=line, severity=Severity.WARNING, category=category,
                   title=title, explanation="", confidence=0.9, evidence=evidence)


def test_pulseignore_patterns():
    pats = ["dist/", "*.min.js", "/legacy/", "src/gen/*.py"]
    assert is_ignored_path("dist/bundle.js", pats)
    assert is_ignored_path("packages/web/dist/app.js", pats)      # dir anywhere
    assert is_ignored_path("assets/app.min.js", pats)             # basename glob
    assert is_ignored_path("legacy/old.py", pats)                 # anchored dir
    assert not is_ignored_path("src/legacy/old.py", pats)         # anchored = root only
    assert is_ignored_path("src/gen/models.py", pats)
    assert not is_ignored_path("src/app.py", pats)


def test_ignored_files_removed_from_diff():
    diff, files, removed = filter_ignored_files(DIFF, ["src/app.py", "dist/bundle.min.js"], ["dist/"])
    assert "bundle.min.js" not in diff and "src/app.py" in diff
    assert files == ["src/app.py"] and removed == ["dist/bundle.min.js"]
    assert parse_diff(diff).files == ["src/app.py"]


def test_inline_comments(tmp_path):
    parsed = parse_diff(DIFF)
    results = [AgentResult(agent_name="security", summary="", findings=[
        _f(1, "code-injection"),        # same-line pulse-ignore → suppressed
        _f(3, "sql-injection"),         # line above: pulse-ignore[sql-injection] → suppressed
        _f(3, "xss"),                   # category not listed → kept
    ])]
    out, n = apply_suppressions(results, None, parsed, feedback_file=tmp_path / "none.json")
    assert n == 2
    assert [f.category for f in out[0].findings] == ["xss"]


def test_feedback_fingerprint_survives_line_moves(tmp_path):
    fb = tmp_path / "agent_feedback.json"
    evidence = "+    cur.execute(q % name)"
    fb.write_text(json.dumps([
        {"file": "src/db.py", "category": "sql-injection", "title": "SQLi",
         "fingerprint": fingerprint("sql-injection", "src/db.py", evidence)},
        {"file": "src/old.py", "category": "naming", "title": "Bad name"},   # legacy entry
    ]), encoding="utf-8")
    results = [AgentResult(agent_name="security", summary="", findings=[
        _f(42, "sql-injection", evidence="cur.execute(q  %  name)", file="src/db.py"),  # moved + reformatted
        _f(7, "sql-injection", evidence="cur.execute(other)", file="src/db.py"),        # different code
        _f(3, "naming", file="src/old.py", title="Bad name"),
    ])]
    out, n = apply_suppressions(results, None, None, feedback_file=fb)
    assert n == 2
    assert [f.line for f in out[0].findings] == [7]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_pulseignore_written_by_windows_tools(tmp_path, encoding):
    """`echo dist/ > .pulseignore` in Windows PowerShell writes UTF-16; the whole review failed on it."""
    (tmp_path / ".pulseignore").write_bytes("dist/\n# comment\nsecret.py\n".encode(encoding))
    assert load_pulseignore(str(tmp_path)) == ["dist/", "secret.py"]


@pytest.mark.parametrize("path, pattern", [
    (".env", ".env"), ("config/.env", ".env"), (".env.local", ".env*"), (".github/workflows/ci.yml", ".github/"), ("./src/a.py", "src/*.py"),
])
def test_names_that_start_with_a_dot_can_be_ignored(path, pattern):
    """The dot was cut off, so an ignored .env was still sent to the AI."""
    assert is_ignored_path(path, [pattern])
    assert not is_ignored_path("src/env.py", [".env"])


@pytest.mark.parametrize("path, pattern", [
    ("dist/a.js", "dist"), ("web/node_modules/x/i.js", "node_modules"), ("src/generated/a/b.ts", "src/generated"), ("legacy/a.py", "/legacy"),
    ("x.gen.py", "**/x.gen.py"), ("a/b/x.gen.py", "**/x.gen.py"), ("src/c.py", "src/**/c.py"), ("src/a/b/c.py", "src/**/c.py"), ("src/a/b.py", "src/**"),
])
def test_a_folder_covers_what_is_in_it(path, pattern):
    assert is_ignored_path(path, [pattern])


@pytest.mark.parametrize("path, pattern", [
    ("distribution/a.js", "dist"), ("a/src/generated/b.ts", "src/generated"), ("src/legacy/a.py", "/legacy"), ("build", "build/"), ("src/a.py", "**/b.py"),
])
def test_other_files_are_still_reviewed(path, pattern):
    assert not is_ignored_path(path, [pattern])


@pytest.mark.parametrize("content", ["{}", "null", "not json", "[]"])
def test_a_damaged_feedback_file_does_not_stop_new_feedback(tmp_path, monkeypatch, content):
    """A file that isn't a list made "false positive" fail with a server error."""
    path = tmp_path / ".pulse" / "agent_feedback.json"
    path.parent.mkdir()
    path.write_text(content)
    monkeypatch.setattr(settings_store, "get_project_root", lambda: str(tmp_path))
    answer = TestClient(app).post("/api/feedback/false-positive", json={"file": "a.py", "category": "bug", "evidence": "x = 1"})
    assert answer.json()["success"] and [r["file"] for r in json.loads(path.read_text())] == ["a.py"]

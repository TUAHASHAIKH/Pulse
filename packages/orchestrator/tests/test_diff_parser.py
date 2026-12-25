"""
Regression tests for ParsedDiff:
  - full-audit payloads ("## File:" blocks) must accept lines anywhere in the file
  - to_dict()/from_dict() must preserve added_lines and the full_file flag
  - agent-reported basenames resolve to the real diff path
"""

import asyncio

import pytest

from app.graph import builder
from app.context.diff_parser import ParsedDiff, drop_files, parse_diff, path_in_header
from app.models.agent_models import AgentResult, Finding, Severity
from app.validation.finding_validator import validate_agent_results

FULL_PAYLOAD = (
    "## File: src/auth/login.py\n```\n"
    "import os\n"
    "def login(email):\n"
    "    q = f\"SELECT * FROM users WHERE email = '{email}'\"\n"
    "    return db.execute(q)\n"
    "```"
)

UNIFIED = (
    "diff --git a/src/a.py b/src/a.py\n"
    "--- a/src/a.py\n"
    "+++ b/src/a.py\n"
    "@@ -1,1 +1,2 @@\n"
    " x = 1\n"
    "+y = eval(z)\n"
)


def test_full_file_lines_are_in_scope():
    parsed = parse_diff(FULL_PAYLOAD)
    assert parsed.full_file
    assert parsed.line_in_diff("src/auth/login.py", 3)
    assert not parsed.line_in_diff("src/auth/login.py", 500)


def test_roundtrip_preserves_added_lines_and_mode():
    for payload in (FULL_PAYLOAD, UNIFIED):
        original = parse_diff(payload)
        restored = ParsedDiff.from_dict(original.to_dict())
        assert restored.added_lines == original.added_lines
        assert restored.full_file == original.full_file


def test_basename_resolves_to_diff_path():
    parsed = parse_diff(UNIFIED)
    assert parsed.resolve_file("a.py") == "src/a.py"
    assert parsed.line_in_diff("a.py", 2)


def test_hunk_range_includes_context_lines():
    """Regression: leading context lines shifted the hunk range off the added lines."""
    diff = (
        "diff --git a/m.py b/m.py\n--- a/m.py\n+++ b/m.py\n"
        "@@ -10,3 +10,10 @@\n"
        " a\n b\n c\n"
        "+d1\n+d2\n+d3\n+d4\n+d5\n+d6\n+d7\n"
    )
    parsed = parse_diff(diff)
    assert parsed.added_lines["m.py"][-1] == (19, "d7")
    assert parsed.line_in_diff("m.py", 19, tolerance=0)


def _finding(file: str, line: int, evidence: str) -> Finding:
    return Finding(
        file=file, line=line, severity=Severity.CRITICAL,
        category="sql-injection", title="SQL injection",
        explanation="x", suggested_fix="x", confidence=0.95, evidence=evidence,
    )


def test_full_audit_finding_survives_validation():
    """Before the fix, every full-audit finding with line > 0 was rejected."""
    parsed = ParsedDiff.from_dict(parse_diff(FULL_PAYLOAD).to_dict())
    result = AgentResult(
        agent_name="security",
        findings=[_finding("src/auth/login.py", 3, "q = f\"SELECT * FROM users WHERE email = '{email}'\"")],
        summary="",
    )
    validated = validate_agent_results([result], FULL_PAYLOAD, parsed, ["src/auth/login.py"])
    assert len(validated[0].findings) == 1


def _diff(name: str, *lines: str, header: str = "") -> str:
    old = sum(1 for l in lines if l[:1] != "+")
    new = sum(1 for l in lines if l[:1] != "-")
    head = header or f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}"
    return "\n".join([head, f"@@ -1,{old} +1,{new} @@", *lines]) + "\n"


def test_full_audit_lines_have_their_real_numbers():
    """The ``` before the file was counted as its first line, so pulse-ignore comments did not work."""
    assert parse_diff(FULL_PAYLOAD).added_lines["src/auth/login.py"][0] == (1, "import os")
    assert len(parse_diff("## File: a.py\n```\nx = 1\n\n```\n\n## File: b.py\n```\ny = 1\n```").added_lines["a.py"]) == 1


def test_names_with_other_letters_and_spaces():
    quoted = 'diff --git "a/src/caf\\303\\251.py" "b/src/caf\\303\\251.py"\n--- "a/src/caf\\303\\251.py"\n+++ "b/src/caf\\303\\251.py"'
    assert parse_diff(_diff("", " x", "+y", header=quoted)).added_lines == {"src/café.py": [(2, "y")]}
    assert path_in_header('diff --git "a/tab\\there" "b/tab\\there"') == "tab\there"
    assert path_in_header("diff --git a/lib b/x.py b/lib b/x.py") == "lib b/x.py"
    assert path_in_header("diff --git a/old name.py b/new.py") == "new.py"


def test_added_and_removed_lines_that_look_like_headers():
    """"++ x" was dropped, and every later line had the wrong number."""
    parsed = parse_diff(_diff("a.sql", " a", "--- old comment", "+++ i", "+z"))
    assert parsed.added_lines["a.sql"] == [(2, "++ i"), (3, "z")]


def test_the_next_file_ends_the_hunk():
    text = _diff("a.py", " x", "+y") + "diff --git a/b.sh b/b.sh\nold mode 100644\nnew mode 100755\n" + _diff("c.py", " x", "+z")
    parsed = parse_diff(text)
    assert parsed.files == ["a.py", "b.sh", "c.py"] and parsed.hunks_by_file["b.sh"] == []
    assert parsed.hunks_by_file["a.py"][0].lines == [" x", "+y"]


def test_a_form_feed_in_a_line_does_not_shift_the_numbers():
    parsed = parse_diff(_diff("a.py", " x", "+y = '\x0c'", "+z"))
    assert parsed.added_lines["a.py"] == [(2, "y = '\x0c'"), (3, "z")]


def test_a_diff_that_git_did_not_make():
    text = "--- a/x.py\n+++ b/x.py\n@@ -1 +1,2 @@\n a\n+b\n--- /dev/null\n+++ b/n.py\n@@ -0,0 +1 @@\n+c\n--- a/gone.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-d\n"
    parsed = parse_diff(text)
    assert parsed.added_lines == {"x.py": [(2, "b")], "n.py": [(1, "c")], "gone.py": []}


@pytest.mark.parametrize("name, noise", [
    ("package-lock.json", True), ("web/yarn.lock", True), ("Cargo.lock", True), ("api/uv.lock", True), ("Gemfile.lock", True),
    ("composer.lock", True), (".pulse/config.json", True), ("src/yarn.lock.parser.ts", False), ("my.gitignore.py", False), ("src/lock.py", False),
])
def test_lock_files_by_their_whole_name(name, noise):
    assert (parse_diff(_diff(name, " x", "+y")).files == []) is noise


def test_drop_files_from_both_kinds_of_text():
    unwanted = lambda f: f.startswith("b")
    text, files, removed = drop_files(_diff("a.py", "+x") + _diff("b.py", "+y"), ["a.py", "b.py", "bin.png"], unwanted)
    assert text == _diff("a.py", "+x") and files == ["a.py"] and removed == ["b.py", "bin.png"]
    text, files, removed = drop_files("## File: a.py\n```\nx\n```\n\n## File: b.py\n```\ny\n```", ["a.py", "b.py"], unwanted)
    assert text == "## File: a.py\n```\nx\n```" and files == ["a.py"] and removed == ["b.py"]
    untouched = _diff("a.py", "+x")
    assert drop_files(untouched, ["a.py"], unwanted) == (untouched, ["a.py"], [])


def test_lock_files_never_reach_the_ai(monkeypatch, tmp_path):
    """A pull request's package-lock.json was sent along: thousands of lines, for nothing."""
    async def quiet(*_):
        pass

    monkeypatch.setattr(builder, "emit_event", quiet)
    diff = _diff("package-lock.json", " x", "+lock") + _diff("a.py", " x", "+y = 1")
    out = asyncio.run(builder.prepare_context_node({"diff": diff, "changed_files": ["package-lock.json", "a.py"], "project_root": str(tmp_path)}))
    assert "+lock" not in out["diff"] and "+y = 1" in out["diff"] and out["changed_files"] == ["a.py"]

"""
Unit tests for syntax error detection, validation, and domain ownership.
"""

import shutil

import pytest

from app.context.diff_parser import parse_diff
from app.context.syntax_checker import (
    check_python_syntax,
    check_json_syntax,
    check_syntax_for_file,
    _check_delimiters,
)
from app.models.agent_models import Finding, Severity, AgentResult
from app.validation.finding_validator import validate_finding
from app.agents.dedup import _get_domain_owner, deduplicate_findings


SAMPLE_DIFF_WITH_SYNTAX_ERROR = """diff --git a/src/utils.py b/src/utils.py
index 1111111..2222222 100644
--- a/src/utils.py
+++ b/src/utils.py
@@ -10,3 +10,4 @@ def calculate_total(items):
-    return sum(item.price for item in items)
+    for item in items
+        total += item.price
+    return total
"""


def test_validate_finding_accepts_syntax_error_for_code_quality():
    parsed = parse_diff(SAMPLE_DIFF_WITH_SYNTAX_ERROR)
    finding = Finding(
        file="src/utils.py",
        line=10,
        severity=Severity.CRITICAL,
        category="syntax-error",
        title="Python SyntaxError: missing colon after for statement",
        explanation="The for loop statement is missing a trailing colon, causing SyntaxError.",
        suggested_fix="for item in items:",
        confidence=0.98,
        evidence="for item in items",
    )
    ok, reason = validate_finding(
        finding, "code_quality", SAMPLE_DIFF_WITH_SYNTAX_ERROR, parsed, ["src/utils.py"]
    )
    assert ok is True, f"Expected finding to be accepted, but got: {reason}"


def test_validate_finding_rejects_syntax_error_for_wrong_agent():
    parsed = parse_diff(SAMPLE_DIFF_WITH_SYNTAX_ERROR)
    finding = Finding(
        file="src/utils.py",
        line=10,
        severity=Severity.CRITICAL,
        category="syntax-error",
        title="Syntax error",
        explanation="broken",
        confidence=0.9,
        evidence="for item in items",
    )
    ok, reason = validate_finding(
        finding, "security", SAMPLE_DIFF_WITH_SYNTAX_ERROR, parsed, ["src/utils.py"]
    )
    assert ok is False
    assert "belongs to code_quality" in reason


def test_syntax_error_domain_ownership():
    finding = Finding(
        file="src/utils.py",
        line=10,
        severity=Severity.CRITICAL,
        category="syntax-error",
        title="SyntaxError",
        explanation="broken",
    )
    owner = _get_domain_owner(finding)
    assert owner in ("quality", "code_quality")


def test_python_syntax_checker_catches_missing_colon():
    bad_python = "def calculate_total(items)\n    return 42\n"
    issues = check_python_syntax(bad_python, "test.py")
    assert len(issues) == 1
    assert issues[0].line == 1
    assert "SyntaxError" in issues[0].message
    assert issues[0].error_type == "SyntaxError"


def test_python_syntax_checker_catches_indentation_error():
    bad_python = "def hello():\nprint('bad indent')\n"
    issues = check_python_syntax(bad_python, "test.py")
    assert len(issues) == 1
    assert "IndentationError" in issues[0].message


def test_python_syntax_checker_passes_clean_code():
    clean_python = "def calculate_total(items):\n    return sum(items)\n"
    issues = check_python_syntax(clean_python, "test.py")
    assert len(issues) == 0


def test_json_syntax_checker_catches_trailing_comma():
    bad_json = '{\n  "key": "value",\n}\n'
    issues = check_json_syntax(bad_json, "config.json")
    assert len(issues) == 1
    assert issues[0].line >= 2
    assert "JSONDecodeError" in issues[0].message


def test_delimiter_checker_catches_unclosed_brace():
    bad_js = "function test() {\n  if (true) {\n    console.log('hi');\n}\n"
    issues = _check_delimiters(bad_js, "app.js")
    assert len(issues) == 1
    assert "Unclosed delimiter" in issues[0].message


def test_check_syntax_for_file_dispatcher():
    bad_code = "def foo()\n  pass"
    issues = check_syntax_for_file(bad_code, "my_file.py")
    assert len(issues) == 1
    assert "SyntaxError" in issues[0].message


# ─── Right code that was called broken ───


def _certain(content: str, name: str) -> list[int]:
    return [i.line for i in check_syntax_for_file(content, name) if i.certain]


COMMENTS = '{\n  // targets\n  "a": "http://x.test/*", /* two\n  lines */\n  "b": [1, 2,],\n}\n'


@pytest.mark.parametrize("name", ["tsconfig.json", "web/tsconfig.app.json", "jsconfig.json", ".eslintrc.json", ".vscode/settings.json", ".devcontainer/devcontainer.json"])
def test_config_files_may_have_comments(name):
    """tsconfig.json got a CRITICAL "syntax error" in every TypeScript project."""
    assert check_syntax_for_file(COMMENTS, name) == []
    assert _certain('{\n  // ok\n  "a": 1\n  "b": 2\n}\n', name) == [4]


def test_comments_in_other_json_files():
    assert _certain(COMMENTS, "package.json") == [2]
    [hint] = check_syntax_for_file(COMMENTS, "data/items.json")
    assert not hint.certain
    assert _certain('{"a": 1,, }', "data/items.json") == [1]


needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")


@needs_node
@pytest.mark.parametrize("code", [
    "import React from 'react';\nexport default function App() {\n  return <div className=\"a\">Hi</div>;\n}\n",
    "const App = () => <p>it's</p>;\nmodule.exports = App;\n",
    "// @flow\ntype A = { a: number };\nconst x: A = { a: 1 };\n",
    "const data = await fetch('/x');\n",           # a module only by its package.json
    "var a = 010;\nwith (Math) { a = floor(1.5) }\n",  # allowed outside of modules
    "/* a note about the\n   import of files */\nvar b = 010;\n",
])
def test_right_javascript_is_not_called_broken(code):
    assert _certain(code, "src/App.js") == []


@needs_node
@pytest.mark.parametrize("code, line", [
    ("const a = 1;\nfunction f( {\n", 3), ("import a from 'a';\nconst b = ;\n", 2), ("export const a = 1;\nfoo(]);\n", 2),
])
def test_broken_javascript_is_still_found(code, line):
    assert _certain(code, "src/a.js") and abs(_certain(code, "src/a.js")[0] - line) <= 1


def test_the_hidden_mark_of_windows_editors_is_no_error():
    assert check_syntax_for_file("\ufeffimport os\n", "a.py") == []
    assert check_syntax_for_file('\ufeff{"a": 1}', "a.json") == []


def test_counting_brackets_is_only_a_hint():
    [issue] = check_syntax_for_file("const x = foo(1;\n", "a.ts")
    assert not issue.certain

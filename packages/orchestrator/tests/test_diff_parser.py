"""
Regression tests for ParsedDiff:
  - full-audit payloads ("## File:" blocks) must accept lines anywhere in the file
  - to_dict()/from_dict() must preserve added_lines and the full_file flag
  - agent-reported basenames resolve to the real diff path
"""

from app.context.diff_parser import ParsedDiff, parse_diff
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

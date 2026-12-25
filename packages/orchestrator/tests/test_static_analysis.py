"""
Static analysis stage: secret scanner, tool runners, diff filtering and the
merge of guaranteed findings into agent results.

Fake credentials are assembled at runtime so no key-shaped literal is committed.
"""

import importlib.util
import json
import shutil
import time
from pathlib import Path

import pytest

from app.context.diff_parser import parse_diff
from app.models.agent_models import AgentResult, Finding, Severity
from app.static_analysis import merge_static_findings, run_static_analysis
from app.static_analysis import analyzer, tools
from app.static_analysis.analyzer import format_signals
from app.static_analysis.models import StaticFinding
from app.static_analysis.secrets_scanner import scan_secrets
from eval.run_eval import build_diff

HAS_RUFF = importlib.util.find_spec("ruff") is not None
HAS_BANDIT = importlib.util.find_spec("bandit") is not None
HAS_NODE = shutil.which("node") is not None


def _project(tmp_path: Path, files: dict[str, tuple[str | None, str]]):
    """Write before/after trees; return (after_root, diff, changed, parsed)."""
    before, after = tmp_path / "before", tmp_path / "after"
    for rel, (old, new) in files.items():
        if old is not None:
            (before / rel).parent.mkdir(parents=True, exist_ok=True)
            (before / rel).write_text(old, encoding="utf-8", newline="\n")
        (after / rel).parent.mkdir(parents=True, exist_ok=True)
        (after / rel).write_text(new, encoding="utf-8", newline="\n")
    before.mkdir(exist_ok=True)
    diff, changed = build_diff(before, after)
    return after, diff, changed, parse_diff(diff)


# ─── secrets ───

def test_provider_key_is_auto_reported():
    key = "AKIA" + "Z7Q4" * 4
    found = scan_secrets(f'AWS_KEY = "{key}"\n', "cfg.py")
    assert len(found) == 1
    assert found[0].rule_id == "aws-access-key" and found[0].auto_report
    assert found[0].severity == Severity.CRITICAL


def test_random_generic_secret_auto_placeholder_ignored():
    random_value = "q8Zr" + "T2mX" + "v9Lp" + "W4nK" + "c7Hd"
    found = scan_secrets(
        f'api_key = "{random_value}"\n'
        'password = "changeme-please-123"\n'
        'token = os.environ["TOKEN"]\n',
        "settings.py",
    )
    assert [f.line for f in found] == [1]
    assert found[0].auto_report


def test_low_entropy_generic_secret_is_only_a_hint():
    found = scan_secrets('db_password = "abcabcabcabcabcd"\n', "db.py")
    assert len(found) == 1 and not found[0].auto_report


# ─── pipeline stage ───

@pytest.mark.skipif(not HAS_RUFF, reason="ruff not installed")
def test_only_added_lines_and_syntax_errors_are_kept(tmp_path):
    old = "import os\n\n\ndef a():\n    return undefined_old\n"
    new = old + "\n\ndef b():\n    return undefined_new\n"
    root, diff, changed, parsed = _project(tmp_path, {"m.py": (old, new)})
    report = run_static_analysis(changed, str(root), parsed)
    f821 = [f for f in report.findings if f.rule_id == "F821"]
    # undefined_old (unchanged line 5) is dropped; undefined_new (added line 9) kept
    assert [f.line for f in f821] == [9]
    assert f821[0].auto_report and f821[0].agent == "code_quality"
    assert "ruff" in report.tools_run


def test_disk_content_that_differs_from_diff_is_skipped(tmp_path):
    root, diff, changed, parsed = _project(tmp_path, {"m.py": (None, "x = 1\n")})
    (root / "m.py").write_text("something = 'else'\n", encoding="utf-8")
    report = run_static_analysis(changed, str(root), parsed)
    assert report.files_skipped == ["m.py"] and report.findings == []


def test_python_syntax_error_is_auto(tmp_path):
    root, diff, changed, parsed = _project(
        tmp_path, {"p.py": ("def a():\n    pass\n", "def a():\n    pass\n\ndef b(x)\n    return x\n")}
    )
    report = run_static_analysis(changed, str(root), parsed)
    syntax = [f for f in report.findings if f.category == "syntax-error"]
    assert len(syntax) == 1 and syntax[0].auto_report and syntax[0].line == 4


@pytest.mark.skipif(not HAS_NODE, reason="node not installed")
def test_esm_js_syntax_error_detected(tmp_path):
    src = "export function f(x) {\n  if (x) {\n    return 1;\n  return 2;\n}\n"
    root, diff, changed, parsed = _project(tmp_path, {"f.js": (None, src)})
    report = run_static_analysis(changed, str(root), parsed)
    syntax = [f for f in report.findings if f.category == "syntax-error"]
    assert syntax and syntax[0].auto_report
    assert syntax[0].line <= 5  # clamped to the file even if node reports EOF


@pytest.mark.skipif(not HAS_BANDIT, reason="bandit not installed")
def test_bandit_sql_hint_goes_to_security_prompt(tmp_path):
    src = "def q(cur, name):\n    cur.execute(\"SELECT * FROM t WHERE n = '%s'\" % name)\n"
    root, diff, changed, parsed = _project(tmp_path, {"q.py": (None, src)})
    report = run_static_analysis(changed, str(root), parsed)
    b608 = [f for f in report.findings if f.rule_id == "B608"]
    assert b608 and b608[0].category == "sql-injection"
    assert "B608" in format_signals(report.findings, "security")
    assert format_signals(report.findings, "performance") == ""


# ─── merge ───

def _sf(line=4, agent="code_quality", auto=True):
    return StaticFinding(
        tool="ruff", rule_id="F821", agent=agent, category="bug",
        severity=Severity.WARNING, confidence=0.95, file="m.py", line=line,
        message="Undefined name `x`", evidence="return x", auto_report=auto,
    )


def _llm_finding(line):
    return Finding(file="m.py", line=line, severity=Severity.WARNING, category="bug",
                   title="NameError", explanation="", confidence=0.9)


def test_merge_adds_missed_and_skips_covered():
    results = [AgentResult(agent_name="code_quality", findings=[_llm_finding(20)], summary="")]
    merged = merge_static_findings(results, [_sf(line=4), _sf(line=21), _sf(line=30, auto=False)])
    lines = sorted(f.line for f in merged[0].findings)
    # the LLM's line-20 finding is the same issue as the tool's line 21 →
    # moved onto 21 (not duplicated); line 4 was missed → added; hints never merged
    assert lines == [4, 21]
    added = [f for f in merged[0].findings if f.source == "static"]
    assert len(added) == 1 and added[0].rule_id == "ruff:F821"


def test_nearby_unrelated_llm_finding_does_not_hide_tool_result():
    """
    Reproduces the benchmark failure: ruff says undefined `total` on line 10;
    the LLM reported it on line 8 as a 'syntax-error' and an unused `totl` on
    line 7. The undefined-name finding must end up on line 10 as a bug, and
    the `totl` finding must not be mistaken for it.
    """
    f821 = StaticFinding(
        tool="ruff", rule_id="F821", agent="code_quality", category="bug",
        severity=Severity.WARNING, confidence=0.95, file="cart/pricing.py", line=10,
        message="Undefined name `total`", evidence="return total * (1 - discount)", auto_report=True,
    )
    f841 = StaticFinding(
        tool="ruff", rule_id="F841", agent="code_quality", category="dead-code",
        severity=Severity.INFO, confidence=0.7, file="cart/pricing.py", line=9,
        message="Local variable `totl` is assigned to but never used", auto_report=False,
    )
    llm_undefined = Finding(
        file="cart/pricing.py", line=8, severity=Severity.CRITICAL, category="syntax-error",
        title="Undefined variable 'total' used in return statement", explanation="", confidence=0.9,
    )
    llm_unused = Finding(
        file="cart/pricing.py", line=7, severity=Severity.INFO, category="dead-code",
        title="Variable 'totl' assigned but never used", explanation="", confidence=0.8,
    )
    results = [AgentResult(agent_name="code_quality", findings=[llm_undefined, llm_unused], summary="")]
    merged = merge_static_findings(results, [f821, f841])
    by_line = {f.line: f for f in merged[0].findings}
    assert sorted(by_line) == [9, 10]
    assert by_line[10].category == "bug" and by_line[10].rule_id == "ruff:F821"
    assert by_line[10].severity == Severity.CRITICAL  # never downgraded
    assert by_line[10].source == "llm"  # LLM's explanation kept, no duplicate added
    assert by_line[9].category == "dead-code" and by_line[9].rule_id == "ruff:F841"


def test_merge_creates_result_for_agent_that_did_not_run():
    merged = merge_static_findings([], [_sf(agent="security")])
    assert [r.agent_name for r in merged] == ["security"]
    assert len(merged[0].findings) == 1


def _bandit_md5(category="security"):
    return StaticFinding(
        tool="bandit", rule_id="B324", agent="security", category=category,
        severity=Severity.CRITICAL, confidence=0.9, file="accounts/service.py", line=10,
        message="Use of weak MD5 hash for security. Consider usedforsecurity=False", auto_report=True,
    )


def _agent_md5():
    return Finding(file="accounts/service.py", line=10, severity=Severity.CRITICAL, category="weak-crypto",
                   title="Passwords hashed with unsalted MD5", explanation="", confidence=0.9)


def test_bandit_md5_is_named_weak_crypto():
    from app.static_analysis.tools import BANDIT_CATEGORIES
    assert BANDIT_CATEGORIES["B324"] == BANDIT_CATEGORIES["B303"] == "weak-crypto"


def test_generic_tool_category_matches_agent_finding_by_wording():
    """Pilot 15 Dec: bandit's MD5 warning (category 'security') was added next to the agent's weak-crypto finding."""
    results = [AgentResult(agent_name="security", findings=[_agent_md5()], summary="")]
    merged = merge_static_findings(results, [_bandit_md5()])
    assert len(merged[0].findings) == 1
    assert merged[0].findings[0].rule_id == "bandit:B324"


def test_generic_tool_category_without_shared_words_is_still_added():
    other = Finding(file="accounts/service.py", line=10, severity=Severity.WARNING, category="missing-validation",
                    title="Email is not validated before saving", explanation="", confidence=0.8)
    results = [AgentResult(agent_name="security", findings=[other], summary="")]
    merged = merge_static_findings(results, [_bandit_md5()])
    assert len(merged[0].findings) == 2


# ─── many files ───

def test_tools_run_side_by_side_and_late_files_are_reported(tmp_path, monkeypatch):
    """One tool waited for the other, and files after the 50th were dropped without a word."""
    def slow(files, root):
        time.sleep(0.3)
        return [], True

    for name in ("run_ruff", "run_bandit", "run_eslint"):
        monkeypatch.setattr(tools, name, slow)
    monkeypatch.setattr(analyzer, "MAX_FILES", 3)
    root, _, changed, parsed = _project(tmp_path, {f: (None, "x = 1\n") for f in ("a.py", "b.py", "c.ts", "d.py")})
    start = time.perf_counter()
    report = run_static_analysis(changed, str(root), parsed)
    assert time.perf_counter() - start < 0.8
    assert report.files_skipped == ["d.py"] and {"ruff", "bandit", "eslint"} <= set(report.tools_run)


@pytest.mark.skipif(not (HAS_RUFF and HAS_BANDIT), reason="needs ruff and bandit")
def test_a_file_in_a_folder_that_begins_with_a_dash(tmp_path):
    root, _, changed, parsed = _project(tmp_path, {"-x/a b.py": (None, "import pickle\nprint(missing)\npickle.loads(input())\n")})
    found = {(f.tool, f.file, f.line) for f in run_static_analysis(changed, str(root), parsed).findings}
    assert {("ruff", "-x/a b.py", 2), ("bandit", "-x/a b.py", 3)} <= found


@pytest.mark.skipif(not HAS_NODE, reason="needs Node")
@pytest.mark.parametrize("message, certain", [
    # what ESLint says about healthy code when it isn't set up for it
    ("Unexpected token <", False),
    ("Unexpected token :", False),
    ("The keyword 'interface' is reserved", False),
    ("'import' and 'export' may appear only with 'sourceType: module'", False),
    ("Cannot read file '/shop/tsconfig.json'.", False),
    ('"parserOptions.project" has been provided for @typescript-eslint/parser.', False),
    # what TypeScript says about broken code
    ("Expression expected.", True),
    ("'}' expected.", True),
    ("Merge conflict marker encountered.", True),
])
def test_eslint_without_the_right_settings_reports_no_syntax_errors(tmp_path, message, certain):
    """Every React or TypeScript file was a critical syntax error in such a project."""
    entry = tmp_path / "node_modules" / "eslint" / "bin" / "eslint.js"
    entry.parent.mkdir(parents=True)
    (tmp_path / "eslint.config.js").write_text("")
    file = tmp_path / "a.tsx"
    file.write_text("const a = 1;\n")
    report = [{"filePath": str(file), "messages": [{"ruleId": None, "fatal": True, "severity": 2, "line": 1, "message": f"Parsing error: {message}"}]}]
    entry.write_text(f"console.log(JSON.stringify({json.dumps(report)}))")
    findings, ran = tools.run_eslint([file], tmp_path)
    assert ran and [f.auto_report for f in findings] == [True] * certain


@pytest.mark.skipif(not HAS_NODE, reason="needs Node")
def test_code_in_the_project_never_sees_the_keys(tmp_path, monkeypatch):
    """ESLint runs eslint.config.js, which belongs to the reviewed project. It could read the API key."""
    for name in ("LLM_API_KEY", "GITHUB_TOKEN", "GITHUB_WEBHOOK_SECRET"):
        monkeypatch.setenv(name, "test-value")
    entry = tmp_path / "node_modules" / "eslint" / "bin" / "eslint.js"
    entry.parent.mkdir(parents=True)
    (tmp_path / "eslint.config.js").write_text("")
    (tmp_path / "a.js").write_text("")
    entry.write_text("console.log(JSON.stringify([{filePath: 'a.js', messages: Object.entries(process.env).map(([k, v]) => ({ruleId: 'x', message: k + '=' + v}))}]))")
    findings, _ = tools.run_eslint([tmp_path / "a.js"], tmp_path)
    seen = [f.message for f in findings]
    assert any(m.upper().startswith("PATH=") for m in seen) and not any("test-value" in m for m in seen)

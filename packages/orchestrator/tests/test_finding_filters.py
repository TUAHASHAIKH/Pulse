"""Pulse must not silently throw away real findings."""

import asyncio

import pytest

from app import settings_store
from app.context.diff_parser import parse_diff
from app.graph import builder
from app.models.agent_models import AgentResult, Finding, Severity
from app.validation.finding_filters import apply_post_parse_filters
from app.validation.finding_validator import category_owner, validate_agent_results

DIFF = """diff --git a/backend/index.js b/backend/index.js
--- a/backend/index.js
+++ b/backend/index.js
@@ -1,2 +1,6 @@
 const app = express();
+app.get('/api/redirect', (req, res) => {
+  res.redirect(req.query.url);
+});
+await Todo.findByIdAndUpdate(req.params.id, req.body);
 module.exports = app;
"""


def f(sev, category="bug", file="backend/index.js", line=2, conf=0.9, evidence="", title="t"):
    return Finding(file=file, line=line, severity=sev, category=category, title=title,
                   explanation="", confidence=conf, evidence=evidence)


def test_criticals_do_not_use_up_the_per_file_budget():
    findings = [f(Severity.CRITICAL, title=f"c{i}") for i in range(5)] + \
               [f(Severity.WARNING, title=f"w{i}") for i in range(8)]
    stats = {}
    kept = apply_post_parse_filters(findings, "performance", stats)
    assert len(kept) == 13 and stats == {}          # 5 criticals + all 8 warnings


def test_dropped_findings_are_counted_by_reason():
    findings = [f(Severity.WARNING, title=f"w{i}") for i in range(10)] + [f(Severity.INFO, conf=0.3)]
    stats = {}
    kept = apply_post_parse_filters(findings, "performance", stats)
    assert len(kept) == 8
    assert stats == {"over the per-file limit": 2, "low confidence": 1}


def test_new_category_names_are_kept_not_dropped():
    parsed = parse_diff(DIFF)
    findings = [
        f(Severity.CRITICAL, "open-redirect", evidence="+  res.redirect(req.query.url);", line=3),
        f(Severity.CRITICAL, "mass-assignment", evidence="+await Todo.findByIdAndUpdate(req.params.id, req.body);", line=5),
        f(Severity.WARNING, "made-up-category", evidence="+  res.redirect(req.query.url);", line=3),
        f(Severity.WARNING, "naming", evidence="+  res.redirect(req.query.url);", line=3),  # code quality's
    ]
    out = validate_agent_results([AgentResult(agent_name="security", findings=findings)], DIFF, parsed, ["backend/index.js"])[0]
    assert [x.category for x in out.findings] == ["open-redirect", "mass-assignment", "made-up-category"]
    assert out.filtered == {"another agent's category": 1}


ROUTES = """diff --git a/routes.js b/routes.js
--- a/routes.js
+++ b/routes.js
@@ -10,5 +10,9 @@
 const users = db.collection("users");
-app.use(requireLogin);
+app.get("/a", async (req, res) => {
+  res.json(await users.find(req.query));
+});
+
+app.get("/b", async (req, res) => {
+  res.json(await users.find(req.query));
+});
 app.listen(3000);
"""


@pytest.mark.parametrize("said, evidence, right", [
    (14, 'app.get("/a", async (req, res) => {', 11),       # a few lines off
    (400, '+app.get("/b", async (req, res) => {', 15),     # far off: the finding was thrown away
    (17, "res.json(await users.find(req.query));", 16),    # twice in the file: the nearest one
    (10, "res.json(await users.find(req.query));", 12),
    (13, 'app.get("/a", async (req, res) => {\n  res.json(await users.find(req.query));\n});\n\napp.get("/b", async (req, res) => {', 13),  # inside the quote
    (12, "app.listen(3000);", 18),                         # a line that did not change
    (11, "-app.use(requireLogin);", 11),                   # a removed line has no number any more
])
def test_the_line_is_where_the_quoted_code_is(said, evidence, right):
    """The model often miscounts, but it quotes the code."""
    finding = f(Severity.CRITICAL, "nosql-injection", file="routes.js", line=said, evidence=evidence)
    [out] = validate_agent_results([AgentResult(agent_name="security", findings=[finding])], ROUTES, parse_diff(ROUTES), ["routes.js"])
    assert [x.line for x in out.findings] == [right]


def test_the_line_is_right_in_a_full_audit_too():
    files = "## File: a.py\n```\n" + "\n".join(f"x{n} = {n}" for n in range(1, 200)) + "\n```"
    finding = f(Severity.WARNING, file="a.py", line=61, evidence="x150 = 150")
    [out] = validate_agent_results([AgentResult(agent_name="code_quality", findings=[finding])], files, parse_diff(files), ["a.py"])
    assert [x.line for x in out.findings] == [150]


def test_category_owner():
    assert category_owner("XSS") == "security"
    assert category_owner("blocking-io") == "performance"
    assert category_owner("error-handling") == "code_quality"
    assert category_owner("something-new") is None


def _file_diff(path, *added):
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1,{1 + len(added)} @@\n x\n" + "".join(f"+{line}\n" for line in added)


@pytest.mark.parametrize("told, evidence, meant", [
    ("cart.py", "total = price", "shop/cart.py"),
    ("web/shop/cart.py", "total = price", "shop/cart.py"),
    ("b/shop/cart.py", "total = price", "shop/cart.py"),
    ("util.py", "right = 2", "b/util.py"),   # two files with this name: the quoted code decides
    ("util.py", "left = 1", "a/util.py"),
])
def test_a_shortened_path_becomes_the_full_one(told, evidence, meant):
    """The finding kept the short path, so it was not repaired and not recognised as a duplicate."""
    diff = _file_diff("shop/cart.py", "total = price") + _file_diff("a/util.py", "left = 1") + _file_diff("b/util.py", "right = 2")
    parsed = parse_diff(diff)
    [result] = validate_agent_results([AgentResult(agent_name="code_quality", findings=[f(Severity.WARNING, file=told, evidence=evidence)])], diff, parsed, parsed.files)
    assert [x.file for x in result.findings] == [meant]


@pytest.mark.parametrize("state", [{"code_root": "pr"}, {"repair_blocked": "could not be downloaded"}])
def test_a_pull_request_is_not_judged_by_the_local_copy(tmp_path, monkeypatch, state):
    """A pulse-ignore comment in your own version of the file hid a finding in somebody's pull request."""
    diff = _file_diff("app.py", "eval(user)")
    for folder, line in (("mine", "eval(user)  # pulse-ignore"), ("pr", "eval(user)")):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "app.py").write_text(f"x\n{line}\n")
    monkeypatch.setattr(settings_store, "get_project_root", lambda: str(tmp_path / "mine"))
    seen = {}
    real = builder.apply_suppressions
    monkeypatch.setattr(builder, "apply_suppressions", lambda results, code, parsed: seen.update(code=code) or real(results, code, None))
    finding = f(Severity.CRITICAL, "code-injection", file="app.py", evidence="eval(user)")
    state = {k: str(tmp_path / v) if k == "code_root" else v for k, v in state.items()}
    out = asyncio.run(builder.dedup_node({
        "results": [AgentResult(agent_name="security", findings=[finding])], "diff": diff, "changed_files": ["app.py"],
        "parsed_hunks": parse_diff(diff).to_dict(), "project_root": str(tmp_path / "mine"), **state,
    }))
    assert len(out["results"][0].findings) == 1 and "mine" not in str(seen["code"])

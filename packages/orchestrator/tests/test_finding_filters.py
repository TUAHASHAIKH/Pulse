"""Pulse must not silently throw away real findings."""

from app.context.diff_parser import parse_diff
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


def test_category_owner():
    assert category_owner("XSS") == "security"
    assert category_owner("blocking-io") == "performance"
    assert category_owner("error-handling") == "code_quality"
    assert category_owner("something-new") is None

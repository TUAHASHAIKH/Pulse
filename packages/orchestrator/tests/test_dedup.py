"""Dedup: one copy per issue, different issues on the same lines linked, never merged."""

from app.agents.dedup import deduplicate_findings
from app.models.agent_models import AgentResult, Finding, Severity

SOURCE = "\n".join([
    "def search_users(name_fragment):",                                        # 1
    "    conn = get_db()",                                                     # 2
    "    cur = conn.cursor()",                                                 # 3
    "    query = f\"SELECT * FROM users WHERE name LIKE '%{name_fragment}%'\"",  # 4
    "    cur.execute(query)",                                                  # 5
    "    return cur.fetchal()",                                                # 6
] + [f"    # step {n}" for n in range(7, 30)] + [
    "    log_search(name_fragment, cur.rowcount)",                             # 30
])
SOURCES = {"app/users.py": SOURCE}


def f(title, category, evidence="", line=4, severity=Severity.WARNING, confidence=0.8, rule_id=None, fix=""):
    return Finding(file="app/users.py", line=line, severity=severity, category=category, title=title,
                   explanation="", suggested_fix=fix, confidence=confidence, evidence=evidence, rule_id=rule_id)


def run(*by_agent, sources=SOURCES):
    results = [AgentResult(agent_name=name, findings=list(findings)) for name, findings in by_agent]
    out = deduplicate_findings(results, sources=sources)
    return {r.agent_name: r.findings for r in out}


SQL_EVIDENCE = "+    query = f\"SELECT * FROM users WHERE name LIKE '%{name_fragment}%'\""


def test_same_issue_from_two_agents_kept_once_with_reporters():
    out = run(
        ("security", [f("SQL injection in search_users", "sql-injection", SQL_EVIDENCE, severity=Severity.CRITICAL)]),
        ("code_quality", [f("SQL built with an f-string (injection)", "sql-injection", SQL_EVIDENCE, rule_id="bandit:B608")]),
    )
    assert len(out["security"]) == 1 and out["code_quality"] == []
    kept = out["security"][0]
    assert kept.also_reported_by == ["code_quality"]
    assert kept.rule_id == "bandit:B608"      # taken from the removed copy


def test_wrong_reported_line_still_matched_by_quoted_code():
    out = run(
        ("security", [f("SQL injection", "sql-injection", SQL_EVIDENCE, line=4)]),
        ("performance", [f("SQL injection risk", "sql-injection", SQL_EVIDENCE, line=12)]),
    )
    assert sum(len(v) for v in out.values()) == 1


def test_different_issues_on_the_same_lines_are_linked_not_merged():
    out = run(
        ("security", [f("SQL injection", "sql-injection", SQL_EVIDENCE, severity=Severity.CRITICAL)]),
        ("code_quality", [f("fetchal is not a cursor method", "bug", "+    return cur.fetchal()", line=6)]),
    )
    sec, cq = out["security"][0], out["code_quality"][0]
    assert not sec.title.startswith("Multiple Issues")
    assert sec.related_group and sec.related_group == cq.related_group == "app/users.py:4-6"
    assert sec.suggested_fix == "" and cq.title == "fetchal is not a cursor method"


def test_same_identifiers_far_apart_are_not_duplicates():
    # the old rules removed one of these because both mention search_users / name_fragment
    out = run(
        ("security", [f("name_fragment in search_users is unescaped", "sql-injection", SQL_EVIDENCE)]),
        ("code_quality", [f("search_users logs name_fragment", "info-disclosure",
                            "+    log_search(name_fragment, cur.rowcount)", line=30)]),
    )
    assert len(out["security"]) == 1 and len(out["code_quality"]) == 1
    assert out["security"][0].related_group is None    # 26 lines apart: not related either


def test_same_place_but_different_problem_kept_apart():
    out = run(
        ("security", [f("Hard-coded table name", "hardcoded-secret", SQL_EVIDENCE)]),
        ("performance", [f("Unindexed LIKE scan", "missing-index", SQL_EVIDENCE)]),
    )
    assert len(out["security"]) == 1 and len(out["performance"]) == 1


def test_without_quoted_code_uses_reported_lines():
    near = run(("code_quality", [f("Unused variable conn", "dead-code", line=10), f("conn is never used", "dead-code", line=11)]),
               sources={})
    far = run(("code_quality", [f("Unused variable conn", "dead-code", line=10), f("Unused variable cur", "dead-code", line=20)]),
              sources={})
    assert len(near["code_quality"]) == 1
    assert len(far["code_quality"]) == 2


def test_file_deletion_replaces_the_rest_of_the_file():
    out = run(("code_quality", [
        f("Remove this file, it is unused", "dead-code", line=1),
        f("SQL injection", "sql-injection", SQL_EVIDENCE),
    ]))
    assert [x.title for x in out["code_quality"]] == ["Remove this file, it is unused"]


def test_is_file_deletion_needs_the_file_itself_as_the_object():
    from app.agents.dedup import _is_file_deletion

    def g(title, fix=""):
        return Finding(file="a.js", line=1, severity=Severity.WARNING, category="dead-code",
                       title=title, explanation="", suggested_fix=fix, confidence=0.9)

    deletes = [
        g("Remove this file, it is unused"),
        g("Stray placeholder file with debug log", "Delete the file."),
        g("Unused page", "Remove the entire placeholder file"),
        g("Leftover", "remove new.jsx entirely"),
        g("Dead module", "This file should be removed"),
    ]
    keeps = [
        g("Duplicate `const` declarations cause SyntaxError",
          "Remove the duplicate requires and reuse the existing imports at the top of the file"),
        g("Debug endpoint exposes process.env", "Remove the /api/debug route"),
        g("Path traversal", "Remove the file path built from req.query"),
        g("Blocking read", "Delete the file read and use fs.promises"),
    ]
    assert all(_is_file_deletion(x) for x in deletes)
    assert not any(_is_file_deletion(x) for x in keeps)


# ─── Same bug, different words and categories, two agents (pilot 15 Dec) ───

JWT_SOURCE = "\n".join([
    "const jwt = require('jsonwebtoken');",                 # 1
    "",                                                     # 2
    "module.exports = function requireUser(req, res, next) {",  # 3
    "  const header = req.headers.authorization || '';",    # 4
    "  const token = header.replace('Bearer ', '');",       # 5
    "  if (!token) {",                                      # 6
    "    return res.status(401).end();",                    # 7
    "  }",                                                  # 8
    "  const payload = jwt.decode(token);",                 # 9
    "  req.user = { id: payload.sub, role: payload.role };",  # 10
    "  next();",                                            # 11
    "};",                                                   # 12
])
JWT_FILE = "src/middleware/requireUser.js"


def jf(title, category, line, evidence="", severity=Severity.WARNING):
    return Finding(file=JWT_FILE, line=line, severity=severity, category=category, title=title,
                   explanation="", confidence=0.8, evidence=evidence)


def test_same_bug_in_other_words_from_two_agents_is_kept_once():
    out = run(
        ("security", [jf("JWT decoded without signature verification", "insecure-auth", 9,
                         "+  const payload = jwt.decode(token);", Severity.CRITICAL)]),
        ("code_quality", [jf("JWT is decoded but its signature is never verified", "bug", 10)]),
        sources={JWT_FILE: JWT_SOURCE},
    )
    assert len(out["security"]) == 1 and out["code_quality"] == []
    assert out["security"][0].also_reported_by == ["code_quality"]


def test_different_bugs_sharing_one_word_stay_apart():
    out = run(
        ("performance", [jf("Missing index on email lookup", "missing-index", 9)]),
        ("security", [jf("Missing validation of email", "missing-validation", 9)]),
        sources={JWT_FILE: JWT_SOURCE},
    )
    assert len(out["performance"]) == 1 and len(out["security"]) == 1


def test_wording_rule_does_not_merge_within_one_agent():
    out = run(
        ("code_quality", [jf("Token payload role", "logic-error", 10),
                          jf("Role from the token payload is copied into the session, the audit log "
                             "and the response headers", "bug", 10)]),
        sources={JWT_FILE: JWT_SOURCE},
    )
    assert len(out["code_quality"]) == 2


def test_kept_finding_remembers_the_category_of_the_removed_copy():
    out = run(
        ("security", [jf("JWT decoded without signature verification", "insecure-auth", 9,
                         "+  const payload = jwt.decode(token);", Severity.CRITICAL)]),
        ("code_quality", [jf("JWT is decoded but its signature is never verified", "bug", 10)]),
        sources={JWT_FILE: JWT_SOURCE},
    )
    assert out["security"][0].also_categories == ["bug"]


def test_same_category_is_not_repeated():
    out = run(
        ("security", [f("SQL injection in search_users", "sql-injection", SQL_EVIDENCE, severity=Severity.CRITICAL)]),
        ("code_quality", [f("SQL built with an f-string (injection)", "sql-injection", SQL_EVIDENCE)]),
    )
    assert out["security"][0].also_categories == []

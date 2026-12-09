"""Repair planner: findings whose fixes touch the same code get one patch."""

from app.agents.repair_planner import CONFLICT_GAP, MAX_GROUP, edit_span, plan_repairs
from app.models.agent_models import Finding, RepairResult, Severity

USERS = "\n".join([
    "import sqlite3",                                   # 1
    "",                                                 # 2
    "def get_db():",                                    # 3
    "    return sqlite3.connect('app.db')",             # 4
    "",                                                 # 5
    "def search_users(name_fragment):",                 # 6
    "    conn = get_db()",                              # 7
    "    cur = conn.cursor()",                          # 8
    "    query = f\"SELECT * FROM users WHERE name LIKE '%{name_fragment}%'\"",  # 9
    "    cur.execute(query)",                           # 10
    "    return cur.fetchal()",                         # 11
    "",                                                 # 12
] + [f"# filler {n}" for n in range(13, 60)] + [
    "def far_away():",                                  # 60
    "    return totl",                                  # 61
])


def f(title, line, evidence="", severity=Severity.WARNING, file="app/users.py", confidence=0.9):
    return Finding(file=file, line=line, severity=severity, category="bug", title=title,
                   explanation="", suggested_fix="", confidence=confidence, evidence=evidence)


SQL = f("SQL injection", 9, '+    query = f"SELECT * FROM users WHERE name LIKE \'%{name_fragment}%\'"\n+    cur.execute(query)',
        Severity.CRITICAL)
TYPO = f("fetchal is not a method", 11, "+    return cur.fetchal()")
FAR = f("Undefined name totl", 61, "+    return totl")


def plan(targets, sources=None):
    return plan_repairs(targets, sources=sources if sources is not None else {"app/users.py": USERS})


def test_edit_span_uses_evidence_not_reported_line():
    wrong_line = f("x", 30, "+    cur.execute(query)")
    assert edit_span(wrong_line, USERS.splitlines()) == (10, 10)
    assert edit_span(SQL, USERS.splitlines()) == (9, 10)


def test_edit_span_falls_back_to_reported_line():
    assert edit_span(f("x", 12, "+ nothing like this"), USERS.splitlines()) == (12, 12)
    assert edit_span(f("x", 12, "+ anything"), None) == (12, 12)


def test_findings_on_nearby_lines_share_one_patch():
    groups = plan([(TYPO, 4), (SQL, 0)])
    assert len(groups) == 1
    g = groups[0]
    assert g.indices == [0, 4]          # worst first: the critical one leads
    assert g.title == "SQL injection + fetchal is not a method"
    assert (g.start, g.end) == (9, 11)


def test_distant_findings_get_separate_patches():
    groups = plan([(SQL, 0), (FAR, 1)])
    assert [g.indices for g in groups] == [[0], [1]]


def test_different_files_never_grouped():
    other = f("SQL injection", 9, SQL.evidence, Severity.CRITICAL, file="app/other.py")
    groups = plan([(SQL, 0), (other, 1)], {"app/users.py": USERS, "app/other.py": USERS})
    assert len(groups) == 2


def test_same_small_function_grouped_even_if_lines_apart():
    src = "\n".join(["def handler(req):"] + [f"    step_{n} = {n}" for n in range(1, 15)] + ["    return step_14", ""])
    a = f("first", 2, "+    step_1 = 1", file="h.py")
    b = f("last", 15, "+    step_14 = 14", file="h.py")
    assert 15 - 2 > CONFLICT_GAP
    groups = plan([(a, 0), (b, 1)], {"h.py": src})
    assert len(groups) == 1


def test_overlap_is_transitive():
    a, b, c = f("a", 9, "+    query = x"), f("b", 14), f("c", 19)  # 9..14..19: each pair within the gap only via b
    groups = plan([(a, 0), (b, 1), (c, 2)], {"app/users.py": ""})
    assert len(groups) == 1 and sorted(groups[0].indices) == [0, 1, 2]


def test_large_cluster_is_split():
    many = [(f(f"issue {n}", 9 + n), n) for n in range(MAX_GROUP + 2)]
    groups = plan(many, {"app/users.py": ""})
    assert [len(g.items) for g in groups] == [MAX_GROUP, 2]


def test_no_file_on_disk_still_plans_by_reported_line():
    groups = plan([(f("a", 10), 0), (f("b", 12), 1), (f("c", 40), 2)], {})
    assert sorted(len(g.items) for g in groups) == [1, 2]


def test_repair_result_covers_group_members():
    r = RepairResult(finding_index=0, finding_indices=[0, 4])
    assert r.covers(0) and r.covers(4) and not r.covers(1)
    assert RepairResult(finding_index=2).covers(2)


def test_repair_prompt_lists_every_finding_of_a_group():
    from app.agents.repair_agent import _build_user_message
    msg = _build_user_message(SQL, "+x\n", related=[TYPO])
    assert "fix ALL of them in ONE patch" in msg
    assert "### Finding 1" in msg and "### Finding 2" in msg
    assert "SQL injection" in msg and "fetchal is not a method" in msg
    single = _build_user_message(SQL, "+x\n")
    assert "## Finding to Fix" in single and "Finding 2" not in single


def test_on_demand_repair_includes_overlapping_repaired_findings(monkeypatch):
    from app.agents import on_demand_repair
    from app.agents.repair_planner import plan_repairs as real_plan
    from app.models.agent_models import AgentResult, ReviewRequest, ReviewSource

    monkeypatch.setattr(on_demand_repair, "plan_repairs",
                        lambda targets, root: real_plan(targets, sources={"app/users.py": USERS}))
    review = {
        "results": [AgentResult(agent_name="security", findings=[SQL, FAR]),
                    AgentResult(agent_name="code_quality", findings=[TYPO])],
        "repair_results": [RepairResult(finding_index=0, status="succeeded")],
        "request": ReviewRequest(diff="", source=ReviewSource.CLI),
    }
    # TYPO (index 2) sits next to the already-repaired SQL finding (index 0)
    assert [i for i, _ in on_demand_repair._related(review, 2, TYPO)] == [0]
    # FAR (index 1) is far away: repaired on its own
    assert on_demand_repair._related(review, 1, FAR) == []

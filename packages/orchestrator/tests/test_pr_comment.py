"""The comment Pulse writes on a pull request: honest, complete, and safe to post."""

from app.agents.formatter import format_as_github_comment
from app.models.agent_models import AgentResult, Finding, RepairResult, RepairStatus


def finding(**changes):
    return Finding(**{"file": "app.py", "line": 3, "severity": "critical", "category": "bug", "title": "A bug", "explanation": "It fails", **changes})


def repair(status, **changes):
    return RepairResult(**{"finding_index": 0, "finding_title": "A bug", "finding_file": "app.py", "status": status, **changes})


FAILED = AgentResult(agent_name="security", error="Security Agent failed: 401 invalid key\nlong trace")


def test_a_review_that_failed_is_not_called_clean():
    body = format_as_github_comment([FAILED])
    assert "looks good" not in body and "No issues found" not in body
    assert "did not finish" in body and "401 invalid key" in body and "long trace" not in body
    assert "Reviewed by Pulse Security Agent" not in body


def test_a_missing_agent_is_mentioned_next_to_the_findings():
    body = format_as_github_comment([FAILED, AgentResult(agent_name="code_quality", findings=[finding()])])
    assert "A bug" in body and "did not finish" in body
    assert "Reviewed by Pulse Code Quality Agent" in body


def test_nothing_to_review_is_said():
    assert "Nothing to review" in format_as_github_comment([])


def test_fixes_without_a_test_are_listed_as_not_verified():
    """They were left out, under an empty "Automated Fixes" heading."""
    fix = repair(RepairStatus.UNVERIFIED, patch="--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-a\n+b\n", explanation="Use b")
    gone = repair(RepairStatus.SKIPPED, finding_title="Old bug", error="The code is gone")
    body = format_as_github_comment([AgentResult(agent_name="security", findings=[finding()])], [fix, gone])
    assert "not verified by tests" in body and "+b" in body and "Use b" in body
    assert "generated and verified" not in body
    assert "Old bug" in body and "The code is gone" in body


def test_a_failed_fix_stays_on_one_line():
    fix = repair(RepairStatus.FAILED, error="3 attempts failed.\n\n# Traceback\n" + "x" * 900)
    body = format_as_github_comment([AgentResult(agent_name="security", findings=[finding()])], [fix])
    line = next(l for l in body.splitlines() if l.startswith("- ❌"))
    assert "# Traceback" in line and len(line) < 400


def test_code_with_backticks_stays_inside_its_block():
    fix = repair(RepairStatus.SUCCEEDED, patch="--- a/R.md\n+++ b/R.md\n@@ -1 +1 @@\n-```js\n+```ts\n")
    body = format_as_github_comment([AgentResult(agent_name="security", findings=[finding(suggested_fix="```\ncode\n```")])], [fix])
    assert "````\n```\ncode\n```\n````" in body
    assert "````diff\n" in body and "+```ts\n````" in body


def test_words_from_the_code_are_shown_and_notify_nobody():
    """`@property` in a comment notifies the GitHub user "property", and an <input> tag disappears."""
    body = format_as_github_comment([AgentResult(agent_name="security", findings=[
        finding(title="Missing @property", explanation="The <input> is read by @app.route, see `<b> @here`")
    ])])
    assert "@property" not in body and "@app" not in body
    assert "&lt;input>" in body and "`<b> @here`" in body


def test_a_long_review_still_fits_in_one_comment():
    """GitHub refuses a comment over 65,536 characters, so the whole review stayed invisible."""
    many = [finding(title=f"Bug number {n}", severity="critical" if n == 79 else "warning", explanation="why " * 200) for n in range(80)]
    fixes = [repair(RepairStatus.SUCCEEDED, finding_index=n, patch="+line\n" * 500) for n in range(20)]
    body = format_as_github_comment([AgentResult(agent_name="security", findings=many)], fixes)
    assert len(body) < 65_536
    assert "80 issue(s) found" in body and "Bug number 79" in body  # the critical one comes first
    assert "Pulse dashboard" in body and "Reviewed by Pulse" in body


def test_patches_are_left_out_before_any_finding_is():
    fixes = [repair(RepairStatus.SUCCEEDED, finding_index=n, patch="+line\n" * 1500) for n in range(10)]
    body = format_as_github_comment([AgentResult(agent_name="security", findings=[finding(title="Only bug")])], fixes)
    assert len(body) < 65_536 and "Only bug" in body and "+line" not in body and "Pulse dashboard" in body

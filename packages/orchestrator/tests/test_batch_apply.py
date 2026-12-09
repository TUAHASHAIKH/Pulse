"""Apply all fixes together: all fit or nothing changes."""

import asyncio

import pytest

from app.agents.batch_apply import apply_all
from app.models.agent_models import RepairResult

ORIGINAL = "".join(f"line {n}\n" for n in range(1, 21))


def patch(line: int, new: str, file: str = "app.py") -> str:
    """A unified diff replacing `line N` with `new` (3 lines of context)."""
    start = max(1, line - 3)
    end = min(20, line + 3)
    body = []
    for n in range(start, end + 1):
        if n == line:
            body += [f"-line {n}", f"+{new}"]
        else:
            body.append(f" line {n}")
    count = end - start + 1
    return "\n".join([f"--- a/{file}", f"+++ b/{file}", f"@@ -{start},{count} +{start},{count} @@", *body]) + "\n"


def repair(index, p, status="succeeded"):
    return RepairResult(finding_index=index, finding_title=f"fix {index}", finding_file="app.py",
                        patch=p, status=status, tests_passed=status == "succeeded")


@pytest.fixture
def project(tmp_path):
    (tmp_path / "app.py").write_text(ORIGINAL, encoding="utf-8", newline="\n")
    return tmp_path


def run(*args, **kw):
    return asyncio.run(apply_all(*args, **kw))


def content(project):
    return (project / "app.py").read_text(encoding="utf-8")


def test_dry_run_reports_fits_and_changes_nothing(project):
    res = run([repair(0, patch(2, "fixed two")), repair(1, patch(15, "fixed fifteen"))], str(project))
    assert res.success and res.dry_run
    assert [o.status for o in res.outcomes] == ["fits", "fits"]
    assert res.files_changed == ["app.py"]
    assert content(project) == ORIGINAL


def test_apply_writes_every_fix(project):
    res = run([repair(0, patch(2, "fixed two")), repair(1, patch(15, "fixed fifteen"))], str(project), dry_run=False)
    assert res.success and not res.dry_run
    text = content(project)
    assert "fixed two" in text and "fixed fifteen" in text and "line 2\n" not in text


def test_conflict_blocks_everything(project):
    # both were written against the original line 2: once one is in, the other can't match
    res = run([repair(0, patch(2, "version A")), repair(1, patch(2, "version B")), repair(2, patch(15, "ok"))],
              str(project), dry_run=False)
    assert not res.success
    assert [o.status for o in res.outcomes] == ["fits", "conflict", "fits"]
    assert "Nothing was changed" in res.message
    assert content(project) == ORIGINAL


def test_only_applies_the_chosen_fixes(project):
    res = run([repair(0, patch(2, "version A")), repair(1, patch(2, "version B")), repair(2, patch(15, "ok"))],
              str(project), only=[0, 2], dry_run=False)
    assert res.success
    assert "version A" in content(project) and "version B" not in content(project) and "ok\n" in content(project)


def test_already_applied_fix_is_recognised(project):
    run([repair(0, patch(2, "fixed two"))], str(project), dry_run=False)
    res = run([repair(0, patch(2, "fixed two")), repair(1, patch(15, "fixed fifteen"))], str(project), dry_run=False)
    assert [o.status for o in res.outcomes] == ["already_applied", "fits"]
    assert res.success and "fixed fifteen" in content(project)


def test_unverified_skipped_unless_included(project):
    repairs = [repair(0, patch(2, "verified")), repair(1, patch(15, "untested"), status="unverified")]
    res = run(repairs, str(project))
    assert sorted((o.finding_index, o.status) for o in res.outcomes) == [(0, "fits"), (1, "skipped")]
    res = run(repairs, str(project), include_unverified=True)
    assert sorted(o.status for o in res.outcomes) == ["fits", "fits"]


def test_failed_and_empty_repairs_are_ignored(project):
    res = run([repair(0, patch(2, "x"), status="failed"), repair(1, "")], str(project))
    assert not res.success and res.outcomes == []


def test_patch_outside_project_is_refused(project, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    (outside / "victim.py").write_text(ORIGINAL, encoding="utf-8")
    evil = patch(2, "pwned", file=f"../{outside.name}/victim.py")
    res = run([repair(0, evil)], str(project), dry_run=False)
    assert not res.success and res.outcomes[0].status == "conflict"
    assert (outside / "victim.py").read_text(encoding="utf-8") == ORIGINAL


def test_fallback_applier_matches_whole_lines_only():
    from app.agents.fix_applicator import _apply_hunks_to_content
    content = "line 2\nline 20\n"
    # removes "line 2" only once it is gone: must not rewrite the start of "line 20"
    ok, out, _ = _apply_hunks_to_content("line 20\n", [(["line 2"], ["new"], ["line 2"], ["new"])])
    assert not ok and out == "line 20\n"
    ok, out, _ = _apply_hunks_to_content(content, [(["line 2"], ["new"], ["line 2"], ["new"])])
    assert ok and out == "new\nline 20\n"


def test_fallback_applier_keeps_crlf_line_endings():
    from app.agents.fix_applicator import _apply_hunks_to_content
    ok, out, _ = _apply_hunks_to_content("a\r\nb\r\nc\r\n", [(["a", "b"], ["a", "B"], ["b"], ["B"])])
    assert ok and out == "a\r\nB\r\nc\r\n"

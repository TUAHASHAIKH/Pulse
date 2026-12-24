"""What the test runs before and after a fix prove about it."""

import asyncio

import pytest

from app.agents import repair_runner
from app.sandbox.docker_runner import TestResult
from app.sandbox.test_plan import plan_tests
from app.sandbox.test_verdict import Verdict, judge, read_run


def _project(tmp_path, files):
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode())
    return str(tmp_path)


def _py(*failed, code=None, extra=""):
    text = "\n".join(f"FAILED {f} - boom" for f in failed) + extra + (f"\n{len(failed)} failed, 3 passed" if failed else "\n3 passed")
    return read_run(TestResult(not failed, code if code is not None else int(bool(failed)), text, "", 1.0), "python")


CANT_START = read_run(TestResult(False, 1, "ERROR test_app.py\n1 error in 0.1s", "", 1.0), "python")


@pytest.mark.parametrize("before,after,verdict,reason", [
    (_py(), _py(), Verdict.VERIFIED, ""),
    (_py("test_app.py::a"), _py(), Verdict.VERIFIED, ""),
    (CANT_START, _py(), Verdict.VERIFIED, ""),                                                     # e.g. a syntax error was fixed
    (_py(), _py("test_x.py::a"), Verdict.RETRY, "broke tests that passed before it: test_x.py::a"),
    (_py("test_x.py::a"), _py("test_x.py::a", "test_x.py::b"), Verdict.RETRY, "before it: test_x.py::b"),
    (_py("test_app.py::a"), _py("test_app.py::a"), Verdict.RETRY, "still fail"),                   # maybe this very bug
    (_py("test_x.py::a"), _py("test_x.py::a"), Verdict.UNVERIFIED, "already failing without it"),
    (CANT_START, CANT_START, Verdict.UNVERIFIED, "could not start, even without the fix"),
    (_py(), CANT_START, Verdict.RETRY, "no longer start"),
    (None, _py("test_x.py::a"), Verdict.RETRY, "failed"),
])
def test_verdict(before, after, verdict, reason):
    got, why = judge(before, after, "src/app.py")
    assert got == verdict and reason in why


@pytest.mark.parametrize("output,failed,started", [
    ("FAIL ./calc.test.js\n  \u25cf math \u203a add\n\nTests: 1 failed", {"math \u203a add"}, True),
    ("\x1b[31m FAIL \x1b[39m src/a.test.ts > add > works\n", {"src/a.test.ts > add > works"}, True),
    ("  1) add works:\n     AssertionError", {"add works"}, True),
    ("not ok 2 - add works\n", {"add works"}, True),
    ("FAIL ./a.test.js\n  \u25cf Test suite failed to run\n\n    Cannot find module 'express'", set(), False),
    ("sh: 1: vitest: not found", set(), False),
])
def test_failed_javascript_tests_are_read(output, failed, started):
    run = read_run(TestResult(False, 1, output, "", 1.0), "node")
    assert (run.failed, run.started) == (failed, started)


def test_repairs_of_one_review_share_the_run_before_the_fix(monkeypatch, tmp_path):
    root = _project(tmp_path, {"a.py": "", "b.py": "", "requirements.txt": "flask\n"})
    measured = []

    async def measure(project_path, plan):
        measured.append(plan.command)
        await asyncio.sleep(0.01)
        return repair_runner.Baseline("image", None)

    monkeypatch.setattr(repair_runner, "_measure_baseline", measure)

    async def go():
        shared = {}
        await asyncio.gather(*(repair_runner._baseline(root, plan_tests(root, f), shared) for f in ("a.py", "b.py")))

    asyncio.run(go())
    assert len(measured) == 1


def test_a_live_crash_that_is_still_there_is_not_fixed():
    from app.sandbox.test_verdict import TestRun, Verdict, judge
    crash = "Cannot read properties of undefined"
    before = TestRun(False, failed={"counts"}, output=f"error: {crash}")
    other = TestRun(False, failed={"counts"}, output="error: something else")
    assert judge(before, before, "cart.js", crash)[0] == Verdict.RETRY
    assert judge(before, other, "cart.js", crash)[0] == Verdict.UNVERIFIED
    assert judge(before, before, "cart.js")[0] == Verdict.UNVERIFIED  # an ordinary review


def test_a_crash_test_that_passes_now_decides_unless_something_else_broke():
    from app.sandbox.test_verdict import TestRun, Verdict, judge
    old, worse = TestRun(False, failed={"app: login"}), TestRun(False, failed={"app: login", "cart"})
    assert judge(old, old, "app.py", crash_fixed=True)[0] == Verdict.VERIFIED
    assert judge(old, worse, "app.py", crash_fixed=True)[0] == Verdict.RETRY
    assert judge(TestRun(True), old, "app.py", crash_fixed=True)[0] == Verdict.RETRY
    assert judge(TestRun(False, no_tests=True), TestRun(True), "app.py", crash_fixed=True)[0] == Verdict.VERIFIED
    unreadable = TestRun(False)
    assert judge(unreadable, unreadable, "app.py", crash_fixed=True)[0] == Verdict.UNVERIFIED

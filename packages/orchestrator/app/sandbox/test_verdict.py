"""
Pulse Orchestrator — What a test run says about a fix

The project's tests run once before any fix. Without that, "tests failed" can
mean three different things: the fix is wrong, the fix broke something, or the
tests were failing (or could not start) all along.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import PurePosixPath

PYTEST_NO_TESTS = 5  # pytest's exit code when it collected nothing
NO_TESTS = re.compile(
    r"""(?imx)
      missing\ script:\s*["']?test\b            # npm: no "test" script
    | ^\s*(?:error:\s*)?no\ test\ specified    # the script `npm init` writes
    | could\ not\ read\ package\.json          # not a Node project
    | ^\s*(?:error:\s*)?no\ tests?\ (?:files\ )?found\b   # jest, vitest, mocha
    """
)
ANSI = re.compile(r"\x1b\[[0-9;]*m")
PYTEST_FAILED = re.compile(r"^FAILED (.+?)(?: - .*)?$", re.M)
PYTEST_RAN = re.compile(r"\b\d+ (?:passed|failed|xfailed|xpassed|skipped)\b")
NODE_FAILED = re.compile(
    r"""(?mx)
      ^\s*●\ (?!Console|Test\ suite\ failed)(.+?)\s*$   # jest
    | ^\s*FAIL\s+(\S+\ >\ .+?)\s*$                     # vitest
    | ^\s*\d+\)\ (.+?):?\s*$                           # mocha
    | ^\s*not\ ok\ \d+\ -\ (.+?)\s*$                   # node --test, tap
    """
)
NODE_FAILED_FILE = re.compile(r"^\s*FAIL\s+(\S+)", re.M)
CANNOT_START = re.compile(r"(?i)cannot find (?:module|package)|: not found$|test suite failed to run|ERR_MODULE_NOT_FOUND", re.M)


class Verdict(str, Enum):
    VERIFIED = "verified"      # every test passes with the fix
    RETRY = "retry"            # the fix is wrong or broke something: try again
    UNVERIFIED = "unverified"  # the tests can't tell


@dataclass
class TestRun:
    __test__ = False  # not a pytest class

    passed: bool
    no_tests: bool = False
    started: bool = True                             # False: not one test could run
    failed: set[str] = field(default_factory=set)    # names, as far as they can be read
    failed_files: set[str] = field(default_factory=set)  # when the names don't include them
    timed_out: bool = False
    output: str = ""


def read_run(result, language: str) -> TestRun:
    """`result` is a docker_runner.TestResult."""
    output = ANSI.sub("", result.stdout or result.stderr or "")
    if result.exit_code == -1:
        return TestRun(False, started=False, timed_out="timed out" in output, output=output)
    if language == "python":
        failed = set(PYTEST_FAILED.findall(output))
        return TestRun(
            passed=result.exit_code == 0,
            no_tests=result.exit_code == PYTEST_NO_TESTS,
            started=result.exit_code == 0 or bool(failed or PYTEST_RAN.search(output)),
            failed=failed,
            output=output,
        )
    failed = {next(g for g in m if g).strip() for m in NODE_FAILED.findall(output)}
    return TestRun(
        passed=result.exit_code == 0,
        no_tests=bool(NO_TESTS.search(output)),
        started=result.exit_code == 0 or bool(failed) or not CANNOT_START.search(output),
        failed=failed,
        failed_files=set(NODE_FAILED_FILE.findall(output)),
        output=output,
    )


def _names(tests: set[str]) -> str:
    listed = sorted(tests)
    return ", ".join(listed[:5]) + (f" and {len(listed) - 5} more" if len(listed) > 5 else "")


def describe(before: TestRun | None) -> str:
    """One line on the run before the fix, shown with the result."""
    if before is None:
        return "The tests could not be run before the fix, so there is nothing to compare with."
    if before.no_tests:
        return "Before the fix: the project had no tests."
    if before.passed:
        return "Before the fix: all tests passed."
    if not before.started:
        return "Before the fix: the tests could not start."
    return f"Before the fix: {len(before.failed) or 'some'} test(s) failed{': ' + _names(before.failed) if before.failed else ''}."


def why_unusable(before: TestRun | None) -> str:
    """Why no fix can be judged with these tests, or "" if one can be."""
    if before is None:
        return ""
    if before.no_tests:
        return "No tests were found in the project."
    if before.timed_out:
        return "The project's tests take too long to run, even without the fix."
    return ""


def shows(run: TestRun | None, error: str) -> bool:
    """Whether a test failed with this error message."""
    return bool(error and run and not run.passed and error in run.output)


def judge(
    before: TestRun | None, after: TestRun, file: str, crash: str = "", crash_fixed: bool = False,
) -> tuple[Verdict, str]:
    """
    Compare the runs without and with the fix. Returns (verdict, reason).
    `crash` is the error message of the live crash being repaired, if there is one.
    `crash_fixed`: a test written for that crash failed before the fix and passes
    with it. Then the project's other tests only have to be no worse than before.
    """
    if crash_fixed and before is not None and before.no_tests:
        return Verdict.VERIFIED, ""
    if after.no_tests:
        return Verdict.UNVERIFIED, "No tests were found in the project."
    if after.passed:
        return Verdict.VERIFIED, ""
    if before is None:
        return Verdict.RETRY, "The tests failed."
    if not before.started and not after.started:
        return Verdict.UNVERIFIED, "The project's tests could not start, even without the fix."
    if not after.started:
        return Verdict.RETRY, "With the patch, the tests can no longer start."
    if before.passed:
        broken = f": {_names(after.failed)}" if after.failed else ""
        return Verdict.RETRY, f"The patch broke tests that passed before it{broken}"
    if not before.started:
        return Verdict.RETRY, "The tests failed."

    if shows(before, crash) and shows(after, crash):
        return Verdict.RETRY, f"The tests still fail with the crash that has to be fixed: {crash}"

    new = after.failed - before.failed if before.failed else set()
    if new:
        return Verdict.RETRY, f"The patch broke tests that passed before it: {_names(new)}"
    if crash_fixed and before.failed and after.failed:
        return Verdict.VERIFIED, ""
    # Only old failures are left. If they are about this file, they may be showing
    # the very bug being fixed, so the patch has to make them pass.
    stem = PurePosixPath(file.replace("\\", "/")).stem.lower()
    if any(stem in name.lower() for name in after.failed | after.failed_files):
        return Verdict.RETRY, f"These tests failed before the patch and still fail: {_names(after.failed)}"
    names = f": {_names(after.failed)}" if after.failed else ""
    return Verdict.UNVERIFIED, f"The fix broke no test, but some were already failing without it{names}."

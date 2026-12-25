"""
Pulse Orchestrator — Repair Runner
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from app.agents import repair_agent
from app.agents.repair_planner import _evidence_lines
from app.context.context_builder import _resolve_file
from app.models.agent_models import Finding, RepairResult, RepairStatus, TokenUsage
from app.sandbox.docker_runner import docker_runner
from app.sandbox.test_plan import TestPlan, plan_tests
from app.sandbox.test_verdict import TestRun, Verdict, describe, judge, read_run, why_unusable
from app.settings_store import get_setting
from app.utils.logger import setup_logger
from app.validation.patch_validator import validate_patch
from app.validation.patches import exact
from app.validation.secret_scrub import is_scrubbed
from app.ws.socket_server import emit_event

logger = setup_logger("pulse.repair")

@dataclass
class CrashCheck:
    """A test in the project that fails with the live crash until it is fixed."""
    path: str
    command: str  # runs only this test


OUTPUT_LIMIT = 3000  # characters of test output the repair agent gets back


@dataclass
class Baseline:
    """The project as it is before a fix: where to test it and how its tests do."""
    image: str
    run: TestRun | None  # None: Docker failed, setup_problem says how
    setup_problem: str = ""  # packages that could not be installed


@dataclass
class Checked:
    """What the tests say about a fix."""
    verdict: Verdict
    reason: str
    baseline: Baseline
    run: TestRun | None = None  # with the fix


async def _twice(step):
    """Once more when Docker itself fails: that says nothing about the fix, so it must not cost an AI call."""
    try:
        return await step()
    except Exception as e:
        logger.warning(f"Docker failed, trying once more: {e}")
        return await step()


def _docker_failed(error: Exception) -> str:
    return f"Docker is running but did not work, so no test could run. Restarting Docker usually helps.\n{error}"


async def _run_without_fix(project_path: str | None, plan: TestPlan) -> Baseline:
    image, problem = await docker_runner.prepare(plan)
    container_id = await docker_runner.create_sandbox(project_path, image)
    try:
        run = read_run(await docker_runner.run_tests(container_id, plan.command), plan.language)
    finally:
        await docker_runner.cleanup(container_id)
    logger.info(describe(run))
    return Baseline(image, run, problem)


async def _measure_baseline(project_path: str | None, plan: TestPlan) -> Baseline:
    """Install the packages and run the tests once without any fix."""
    try:
        return await _twice(partial(_run_without_fix, project_path, plan))
    except Exception as e:
        logger.warning(f"Tests could not be run before the fix: {e}")
        return Baseline("", None, _docker_failed(e))


async def _baseline(project_path: str | None, plan: TestPlan, shared: dict) -> Baseline:
    """Repairs of one review share the result, so it is measured once per test command."""
    key = (project_path, plan.command, plan.key)
    if key not in shared:
        shared[key] = asyncio.create_task(_measure_baseline(project_path, plan))
    return await shared[key]


async def _check_fix(
    patch: str, file: str, project_path: str | None, plan: TestPlan, baselines: dict, crash: str, crash_check: CrashCheck | None,
) -> Checked:
    """Run the project's tests with the fix, in a new sandbox. Raises when Docker itself fails."""
    baseline = await _baseline(project_path, plan, baselines)
    if baseline.run is None:
        return Checked(Verdict.UNVERIFIED, baseline.setup_problem, baseline)
    unusable = why_unusable(baseline.run)
    if unusable and not (crash_check and baseline.run.no_tests):
        return Checked(Verdict.UNVERIFIED, unusable, baseline)

    container_id = await docker_runner.create_sandbox(project_path, baseline.image)
    try:
        if not await docker_runner.apply_patch(container_id, patch):
            return Checked(Verdict.RETRY, "Failed to apply patch in sandbox (git apply failed)", baseline)
        if crash_check:
            check = read_run(await docker_runner.run_tests(container_id, crash_check.command), plan.language)
            # a test runner that ignores the file name also runs tests that failed all along
            if not check.passed and not (check.failed and check.failed <= baseline.run.failed):
                reason = f"The app still crashes: the test {crash_check.path} fails with this fix. Change the code, not the test."
                return Checked(Verdict.RETRY, reason, baseline, check)
        run = read_run(await docker_runner.run_tests(container_id, plan.command), plan.language)
        verdict, reason = judge(baseline.run, run, file, crash, crash_fixed=crash_check is not None)
        return Checked(verdict, reason, baseline, run)
    finally:
        await docker_runner.cleanup(container_id)


def _tail(output: str) -> str:
    """The end of the output: that is where test runners put the failures."""
    output = output.strip()
    return output if len(output) <= OUTPUT_LIMIT else "...\n" + output[-OUTPUT_LIMIT:]


def _validate_patch_or_error(
    patch: str,
    project_path: str | None,
    finding: Finding,
) -> tuple[bool, str, str]:
    """Returns (ok, error_message, cleaned_patch)."""
    if not project_path:
        return True, "", patch

    validation = validate_patch(patch, project_path, finding.file)
    if validation.valid:
        return True, "", validation.cleaned_patch or patch

    return False, validation.message, validation.cleaned_patch or patch


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def gone_from_disk(project_path: str | None, findings: list[Finding]) -> str | None:
    """
    Why the flagged code can't be repaired on disk, or None if it can.

    Reviews read the diff (e.g. staged changes) while patches are applied to
    the working copy. If the file was deleted, or every line a finding quotes
    was edited away after staging, no patch can apply and the repair agent
    would spend all its attempts failing.
    """
    if not project_path:
        return None
    file = findings[0].file
    resolved = _resolve_file(Path(project_path), file)
    if resolved is None:
        return f"{file} is no longer in your working copy."
    quoted = [ev for f in findings for ev in _evidence_lines(f)]
    if any(is_scrubbed(ev) for ev in quoted):
        return None  # reloaded from history without its secret: can't be compared
    if not quoted:
        return None  # nothing to look for; let the repair agent try
    try:
        on_disk = _squash(resolved.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None
    if any(_squash(ev) in on_disk for ev in quoted):
        return None
    return (
        f"The flagged code is no longer in {file} on disk — it was changed after "
        "the reviewed diff was made (for example, edited after staging). "
        "Review again to check the current version."
    )


async def run_repair(
    finding: Finding,
    finding_index: int,
    diff: str,
    changed_files: list[str],
    project_path: str | None = None,
    related: list[tuple[int, Finding]] | None = None,
    baselines: dict | None = None,
    crash: str = "",
    crash_check: CrashCheck | None = None,
) -> RepairResult:
    """
    Repair `finding` (and the `related` findings in the same code, from the
    repair planner) with one patch, tested in a sandbox. Repairs of one review
    pass the same `baselines` dict to share the test run before the fix.
    `crash` is the message of a live crash: a fix that leaves it in the tests failed.
    `crash_check` is a test for it, which the fix has to make pass.
    """
    start_time = time.time()
    related = related or []
    related_findings = [f for _, f in related]
    indices = [finding_index, *(i for i, _ in related)] if related else []
    title = " + ".join([finding.title, *(f.title for f in related_findings)])
    max_attempts = int(get_setting("repair_max_attempts", 3))

    plan = plan_tests(project_path, finding.file)
    baselines = {} if baselines is None else baselines

    logger.info(
        f"Starting repair for finding '{finding.title}' "
        f"in {finding.file}:{finding.line}"
    )

    await emit_event("repair_started", {
        "finding_index": finding_index,
        "finding_indices": indices,
        "finding_title": title,
        "finding_file": finding.file,
        "max_attempts": max_attempts,
    })

    reason = gone_from_disk(project_path, [finding, *related_findings])
    if reason:
        logger.info(f"Repair skipped for '{finding.title}': {reason}")
        result = RepairResult(
            finding_index=finding_index,
            finding_indices=indices,
            finding_title=title,
            finding_file=finding.file,
            patch="",
            explanation=reason,
            tests_passed=False,
            attempts_taken=0,
            status=RepairStatus.SKIPPED,
            confidence=0.0,
            duration_seconds=round(time.time() - start_time, 2),
            error=reason,
        )
        await emit_event("repair_skipped", {
            "finding_index": finding_index,
            "finding_indices": indices,
            "finding_title": title,
            "reason": reason,
        })
        return result

    previous_errors: list[str] = []
    last_patch = ""
    last_explanation = ""
    last_confidence = 0.0
    ai_error = ""

    spent = TokenUsage()
    docker_available = await docker_runner.is_available()

    async def unverified(attempt: int, why: str) -> RepairResult:
        """The patch fits the code, but no test ran: never call that verified."""
        duration = round(time.time() - start_time, 2)
        logger.warning(f"Marking the patch as UNVERIFIED: {why.splitlines()[0]}")
        result = RepairResult(
            finding_index=finding_index,
            finding_indices=indices,
            finding_title=title,
            finding_file=finding.file,
            patch=last_patch,
            explanation=last_explanation,
            test_output=f"The patch fits the code, but tests did not confirm it.\n{why}",
            tests_passed=False,
            attempts_taken=attempt,
            status=RepairStatus.UNVERIFIED,
            token_usage=spent,
            confidence=last_confidence,
            duration_seconds=duration,
        )
        await emit_event("repair_succeeded", {
            "finding_index": finding_index,
            "finding_indices": indices,
            "finding_title": title,
            "attempt": attempt,
            "patch": last_patch,
            "explanation": last_explanation,
            "test_output": result.test_output,
            "confidence": last_confidence,
            "duration": duration,
            "docker_verified": False,
            "status": RepairStatus.UNVERIFIED.value,
        })
        return result

    for attempt in range(1, max_attempts + 1):
        logger.info(f"Repair attempt {attempt}/{max_attempts}...")

        await emit_event("repair_attempt", {
            "finding_index": finding_index,
            "finding_indices": indices,
            "attempt": attempt,
            "max_attempts": max_attempts,
            "status": "generating_fix",
        })

        fix_result = await repair_agent.generate_fix(
            finding=finding,
            diff=diff,
            previous_errors=previous_errors if previous_errors else None,
            project_root=project_path,
            related=related_findings or None,
        )

        spent += fix_result["token_usage"]
        last_patch = fix_result["patch"]
        last_explanation = fix_result["explanation"]
        last_confidence = fix_result["confidence"]

        if fix_result.get("error"):  # the AI client has already tried again where that helps
            ai_error = f"The AI gave no fix: {fix_result['error']}"
            break

        if not last_patch or last_confidence == 0.0:
            logger.warning(
                f"Repair Agent returned empty/zero-confidence patch on attempt {attempt}"
            )
            previous_errors.append(
                f"Repair Agent returned no viable patch: {last_explanation}"
            )
            continue

        ok, patch_error, cleaned = _validate_patch_or_error(
            last_patch, project_path, finding
        )
        if not ok:
            logger.warning(f"Patch validation failed on attempt {attempt}: {patch_error}")
            previous_errors.append(f"Patch validation failed: {patch_error}")
            continue

        last_patch = cleaned

        if not docker_available:
            return await unverified(attempt, "Docker is not available.")
        if plan is None:
            return await unverified(attempt, f"Pulse has no test command for {finding.file}.")

        await emit_event("repair_attempt", {
            "finding_index": finding_index,
            "finding_indices": indices,
            "attempt": attempt,
            "max_attempts": max_attempts,
            "status": "testing_fix",
            "patch_length": len(last_patch),
            "confidence": last_confidence,
        })

        # the same change that would land in the project, with the files' own line endings
        patch = exact(last_patch, Path(project_path)) if project_path else last_patch
        try:
            checked = await _twice(partial(_check_fix, patch, finding.file, project_path, plan, baselines, crash, crash_check))
        except Exception as e:
            return await unverified(attempt, _docker_failed(e))
        output = _tail(checked.run.output) if checked.run else ""

        if checked.verdict == Verdict.UNVERIFIED:
            notes = [checked.reason, checked.baseline.setup_problem if checked.run else "", output]
            return await unverified(attempt, "\n".join(n for n in notes if n))

        if checked.verdict == Verdict.VERIFIED:
            now = "all tests pass" if checked.run.passed else "the crash is gone and no other test broke"
            test_output = f"{describe(checked.baseline.run)}\nWith the fix: {now}.\n\n{output}"
            duration = round(time.time() - start_time, 2)
            result = RepairResult(
                finding_index=finding_index,
                finding_indices=indices,
                finding_title=title,
                finding_file=finding.file,
                patch=last_patch,
                explanation=last_explanation,
                test_output=test_output,
                tests_passed=True,
                attempts_taken=attempt,
                status=RepairStatus.SUCCEEDED,
                token_usage=spent,
                confidence=last_confidence,
                duration_seconds=duration,
            )
            await emit_event("repair_succeeded", {
                "finding_index": finding_index,
                "finding_indices": indices,
                "finding_title": title,
                "attempt": attempt,
                "patch": last_patch,
                "explanation": last_explanation,
                "test_output": test_output,
                "confidence": last_confidence,
                "duration": duration,
                "status": RepairStatus.SUCCEEDED.value,
            })
            return result

        # reason first: the repair agent only gets the first 2000 characters
        previous_errors.append("\n\n".join(part for part in (checked.reason, output[-1700:]) if part))
        logger.warning(f"Repair attempt {attempt} failed: {checked.reason}")

    duration = time.time() - start_time
    error_msg = ai_error or (
        f"Failed to produce a working fix after {max_attempts} attempts. "
        f"Last error: {previous_errors[-1][:500] if previous_errors else 'unknown'}"
    )
    logger.error(f"Repair FAILED for '{finding.title}': {error_msg}")

    result = RepairResult(
        finding_index=finding_index,
        finding_indices=indices,
        finding_title=title,
        finding_file=finding.file,
        patch=last_patch,
        explanation=last_explanation,
        test_output=previous_errors[-1][:5000] if previous_errors else "",
        tests_passed=False,
        attempts_taken=attempt,
        status=RepairStatus.FAILED,
        token_usage=spent,
        confidence=last_confidence,
        duration_seconds=round(duration, 2),
        error=error_msg,
    )

    await emit_event("repair_failed", {
        "finding_index": finding_index,
        "finding_indices": indices,
        "finding_title": title,
        "attempts": attempt,
        "error": error_msg,
        "duration": round(duration, 2),
    })

    return result

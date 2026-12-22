"""
Pulse Orchestrator — Repair Runner
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from app.agents import repair_agent
from app.agents.repair_planner import _evidence_lines
from app.context.context_builder import _resolve_file
from app.models.agent_models import Finding, RepairResult, RepairStatus
from app.sandbox.docker_runner import docker_runner
from app.settings_store import get_setting
from app.utils.logger import setup_logger
from app.validation.patch_validator import validate_patch
from app.validation.secret_scrub import is_scrubbed
from app.ws.socket_server import emit_event

logger = setup_logger("pulse.repair")

DEFAULT_TEST_COMMANDS = {
    "python": "cd /workspace && python -m pytest -x -q 2>&1",
    "node": "cd /workspace && npm test 2>&1",
}

PYTEST_NO_TESTS = 5  # pytest's exit code when it collected nothing
NO_TESTS_OUTPUT = re.compile(
    r"""(?imx)
      missing\ script:\s*["']?test\b            # npm: no "test" script
    | ^\s*(?:error:\s*)?no\ test\ specified    # the script `npm init` writes
    | could\ not\ read\ package\.json          # not a Node project
    | ^\s*(?:error:\s*)?no\ tests?\ (?:files\ )?found\b   # jest, vitest, mocha
    """
)


def _detect_test_command(file: str) -> str | None:
    """
    The test command for the file being fixed, or None when Pulse has none for
    its language. Another language's tests say nothing about this fix.
    """
    ext = file.rsplit(".", 1)[-1].lower() if "." in file else ""
    if ext in {"py", "pyi"}:
        return DEFAULT_TEST_COMMANDS["python"]
    if ext in {"js", "ts", "jsx", "tsx", "mjs", "cjs", "mts", "cts"}:
        return DEFAULT_TEST_COMMANDS["node"]
    return None


def _ran_no_tests(result, test_command: str) -> bool:
    """True when the command finished without running a single test."""
    if "pytest" in test_command and result.exit_code == PYTEST_NO_TESTS:
        return True
    return bool(NO_TESTS_OUTPUT.search(result.stdout or ""))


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
    test_command: str | None = None,
    related: list[tuple[int, Finding]] | None = None,
) -> RepairResult:
    """
    Repair `finding` (and the `related` findings in the same code, from the
    repair planner) with one patch, tested in a sandbox.
    """
    start_time = time.time()
    related = related or []
    related_findings = [f for _, f in related]
    indices = [finding_index, *(i for i, _ in related)] if related else []
    title = " + ".join([finding.title, *(f.title for f in related_findings)])
    max_attempts = int(get_setting("repair_max_attempts", 3))

    if not test_command:
        test_command = _detect_test_command(finding.file)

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

    docker_available = await docker_runner.is_available()

    async def unverified(attempt: int, why: str) -> RepairResult:
        """The patch fits the code, but no test ran: never call that verified."""
        duration = round(time.time() - start_time, 2)
        logger.warning(f"{why} Marking the patch as UNVERIFIED")
        result = RepairResult(
            finding_index=finding_index,
            finding_indices=indices,
            finding_title=title,
            finding_file=finding.file,
            patch=last_patch,
            explanation=last_explanation,
            test_output=f"{why} The patch fits the code, but it was not tested.",
            tests_passed=False,
            attempts_taken=attempt,
            status=RepairStatus.UNVERIFIED,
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

        last_patch = fix_result["patch"]
        last_explanation = fix_result["explanation"]
        last_confidence = fix_result["confidence"]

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
        if not test_command:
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

        container_id = None
        try:
            container_id = await docker_runner.create_sandbox(project_path)
            patch_applied = await docker_runner.apply_patch(container_id, last_patch)
            if not patch_applied:
                previous_errors.append(
                    "Failed to apply patch in sandbox (git apply failed)"
                )
                continue

            test_result = await docker_runner.run_tests(container_id, test_command)

            if _ran_no_tests(test_result, test_command):
                return await unverified(attempt, "No tests were found in the project.")

            if test_result.passed:
                duration = time.time() - start_time
                result = RepairResult(
                    finding_index=finding_index,
                    finding_indices=indices,
                    finding_title=title,
                    finding_file=finding.file,
                    patch=last_patch,
                    explanation=last_explanation,
                    test_output=test_result.stdout[:5000],
                    tests_passed=True,
                    attempts_taken=attempt,
                    status=RepairStatus.SUCCEEDED,
                    confidence=last_confidence,
                    duration_seconds=round(duration, 2),
                )
                await emit_event("repair_succeeded", {
                    "finding_index": finding_index,
                    "finding_indices": indices,
                    "finding_title": title,
                    "attempt": attempt,
                    "patch": last_patch,
                    "explanation": last_explanation,
                    "test_output": test_result.stdout[:2000],
                    "confidence": last_confidence,
                    "duration": round(duration, 2),
                    "status": RepairStatus.SUCCEEDED.value,
                })
                return result

            error_output = test_result.stdout or test_result.stderr
            previous_errors.append(error_output[:3000])
            logger.warning(
                f"Repair attempt {attempt} failed — tests exited with "
                f"code {test_result.exit_code}"
            )

        except Exception as e:
            logger.error(f"Sandbox error on attempt {attempt}: {e}")
            previous_errors.append(f"Sandbox error: {e!s}")
        finally:
            if container_id:
                try:
                    await docker_runner.cleanup(container_id)
                except Exception:
                    pass

    duration = time.time() - start_time
    error_msg = (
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
        attempts_taken=max_attempts,
        status=RepairStatus.FAILED,
        confidence=last_confidence,
        duration_seconds=round(duration, 2),
        error=error_msg,
    )

    await emit_event("repair_failed", {
        "finding_index": finding_index,
        "finding_indices": indices,
        "finding_title": title,
        "attempts": max_attempts,
        "error": error_msg,
        "duration": round(duration, 2),
    })

    return result

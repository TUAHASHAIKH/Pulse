"""
A new test that fails the way the live app did.

The project's own tests often miss the crash; that is how it reached the live
app. This test is only kept if it fails twice with the same error in the same
file. The repair is then judged with it, and may not change it.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Optional

from app.context.context_builder import around, read_full_file
from app.heal.git_code import HealError
from app.heal.locate import locate
from app.integrations.llm_client import llm_client
from app.sandbox.docker_runner import docker_runner
from app.sandbox.test_plan import SKIP_DIRS, TestPlan
from app.sandbox.test_verdict import read_run
from app.sentinel.log_errors import _VARIABLE_PARTS, own_files
from app.sentinel.models import LogError
from app.utils.logger import setup_logger
from app.utils.prompts import get_prompt_path
from app.validation.secret_scrub import scrub_log

logger = setup_logger("pulse.heal")

ATTEMPTS = 3
MAX_SIZE = 12_000
NEARBY = 4000  # characters of output around the error in which its file must be named
TEST_FILE = {
    "python": re.compile(r"test_.*\.py|.*_test\.py"),
    "node": re.compile(r".*[.-](?:test|spec)\.[cm]?[jt]sx?"),
}
SCHEMA = {
    "type": "object",
    "properties": {"test": {"type": "string"}, "explanation": {"type": "string"}},
    "required": ["test", "explanation"],
}


@dataclass
class CrashTest:
    path: str         # in the repository
    content: str
    command: str      # runs only this test
    explanation: str = ""


# ─── Where it goes ───


def _in_repository(plan: TestPlan) -> PurePosixPath:
    return PurePosixPath(plan.test_dir).relative_to("/workspace")


def _example(folder: Path, plan: TestPlan, file: str) -> Optional[str]:
    """An existing test to imitate: about the crashed file if possible. Relative to the test folder."""
    base = folder / _in_repository(plan)
    stem = PurePosixPath(file).stem.lower()
    found = []
    for root, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in files:
            if TEST_FILE[plan.language].fullmatch(name):
                path = (Path(root) / name).relative_to(base).as_posix()
                found.append((stem not in name.lower(), path.count("/"), path))
    return min(found)[2] if found else None


def _new_path(folder: Path, plan: TestPlan, file: str, example: Optional[str], incident_id: str) -> Optional[str]:
    """Next to the example and named like it, so that the project's test runner finds it."""
    name = "pulse-crash-" + incident_id.removeprefix("inc-")
    if plan.language == "python":
        name, end = "test_" + name.replace("-", "_"), ".py"
    elif example:
        end = re.search(r"[.-](?:test|spec)\.\w+$", example)[0]
    else:
        ext = PurePosixPath(file).suffix
        if ext not in (".js", ".mjs", ".cjs") and not plan.has_test_script:
            return None  # plain Node can't run it
        end = ".test" + ext
    where = PurePosixPath(example).parent if example else PurePosixPath("tests" if plan.language == "python" else "test")
    for suffix in ("", *(f"_{n}" for n in range(2, 100))):
        path = (where / f"{name}{suffix}{end}").as_posix()
        if not (folder / _in_repository(plan) / path).exists():
            return path
    return None


# ─── Does it show the crash? ───


def repeats(output: str, error: LogError, file: str) -> bool:
    """The same type of error with the same message, from the same file. Numbers and ids may differ."""
    message = _VARIABLE_PARTS.sub("#", error.message.strip())
    # line numbers are needed to recognise a stack trace, so mark the file before hiding the numbers
    here = re.compile(rf"(?:^|[\s/\\\"'(]){re.escape(file)}(?::\d+|\", line \d+)", re.M)
    text = _VARIABLE_PARTS.sub("#", here.sub(" @@CRASHED-FILE@@ ", output))
    kind = error.type.rsplit(".", 1)[-1]
    if not kind and not message:
        return False
    for match in re.finditer(re.escape(message or kind), text):
        around = text[max(0, match.start() - NEARBY):match.end() + NEARBY]
        if "@@CRASHED-FILE@@" in around and re.search(rf"\b{re.escape(kind)}\b", around):
            return True
    return False


def _refused(content: str, error: LogError) -> str:
    if not content.strip():
        return "There was no test in the answer."
    if len(content) > MAX_SIZE:
        return "The test is too long. Write only what triggers the crash."
    if len(error.message) >= 8 and error.message in content:
        return "The test contains the error's own message. It must make the real code fail, not name the error."
    return ""


async def _try(folder: Path, image: str, plan: TestPlan, command: str, error: LogError, file: str) -> str:
    """Why the test does not show the crash, or "" when it does, twice."""
    container = await docker_runner.create_sandbox(str(folder), image)
    try:
        for _ in range(2):
            run = read_run(await docker_runner.run_tests(container, command), plan.language)
            tail = run.output.strip()[-1500:]
            if run.timed_out:
                return "The test did not finish. Close servers and timers."
            if run.passed:
                return f"The test passes, so it does not trigger the crash.\n{tail}"
            if not repeats(run.output, error, file):
                return f"The test fails, but not with {error.type} in {file}.\n{tail}"
        return ""
    finally:
        await docker_runner.cleanup(container)


# ─── Writing it ───


def _question(folder: Path, plan: TestPlan, error: LogError, file: str, path: str, example: Optional[str], diff: str) -> str:
    prefix = _in_repository(plan)
    sources = [file]
    for live in own_files(error.stack):
        try:
            sources.append(locate(folder, live, 1)[0])
        except HealError:
            continue
    parts = [
        f"## The crash\n{error.type} in `{file}` line {error.line}\n```\n{scrub_log(error.stack or error.message)[:2500]}\n```",
        f"## Where your test is saved\n`{(prefix / path).as_posix()}`, run from the folder `{prefix.as_posix()}` with: {plan.command_for(path)}",
    ]
    for source in list(dict.fromkeys(sources))[:4]:
        text = read_full_file(str(folder), source) or ""
        parts.append(f"## Source: `{source}`\n```\n{around(text, [error.line] if source == file else [])}\n```")
    if example:
        shown = (prefix / example).as_posix()
        parts.append(f"## An existing test: `{shown}`\n```\n{(read_full_file(str(folder), shown) or '')[:6000]}\n```")
    else:
        parts.append("## An existing test\nNone. Use " + ("pytest." if plan.language == "python" else "node:test and node:assert."))
    if diff:
        parts.append(f"## What changed in this release\n```diff\n{diff[:6000]}\n```")
    return "\n\n".join(parts)


async def ask(question: str, refused: list[str]) -> dict:
    """One answer from the AI."""
    for n, why in enumerate(refused, 1):
        question += f"\n\n## Attempt {n} was refused\n{why}"
    prompt = get_prompt_path("crash_test").read_text(encoding="utf-8")
    response = await llm_client.call(system_prompt=prompt, user_message=question, result_schema=SCHEMA)
    return response.parsed_json if isinstance(response.parsed_json, dict) else {}


async def write_crash_test(
    folder: Path, image: str, plan: TestPlan, error: LogError, file: str, incident_id: str, diff: str,
) -> tuple[Optional[CrashTest], str]:
    """
    (test, "") with the test saved in `folder`, a copy of the project, or (None, why not).
    """
    example = _example(folder, plan, file)
    path = _new_path(folder, plan, file, example, incident_id)
    if path is None:
        return None, "Pulse does not know how to run a single test in this project."
    command = plan.command_for(path)
    question = _question(folder, plan, error, file, path, example, diff)
    in_repository = (_in_repository(plan) / path).as_posix()
    prefix = _in_repository(plan)
    seen_as = PurePosixPath(file).relative_to(prefix).as_posix() if PurePosixPath(file).is_relative_to(prefix) else file
    target = folder / in_repository

    refused: list[str] = []
    for _ in range(ATTEMPTS):
        try:
            answer = await ask(question, refused)
        except Exception as e:
            logger.error(f"The crash test could not be written: {e}")
            return None, f"The AI did not answer: {scrub_log(str(e))[:300]}"
        content = str(answer.get("test") or "").replace("\r\n", "\n").strip() + "\n"
        why = _refused(content, error)
        if not why:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content.encode("utf-8"))
            try:
                why = await _try(folder, image, plan, command, error, seen_as)
            except Exception as e:
                target.unlink(missing_ok=True)
                return None, f"The sandbox failed: {e}"
            if not why:
                return CrashTest(in_repository, content, command, str(answer.get("explanation") or "")), ""
            target.unlink(missing_ok=True)
        logger.info(f"Crash test refused: {why.splitlines()[0]}")
        refused.append(why)
    return None, refused[-1].splitlines()[0]

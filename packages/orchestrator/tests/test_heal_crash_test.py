"""Writing a test that shows a live crash, without Docker or an AI."""

import asyncio

import pytest

from app.heal import crash_test
from app.heal.crash_test import repeats, write_crash_test
from app.sandbox.docker_runner import TestResult
from app.sandbox.test_plan import plan_tests
from app.sentinel.log_errors import own_files
from app.sentinel.models import LogError
from app.validation.patch_validator import validate_patch

MESSAGE = "Cannot read properties of undefined (reading 'trim')"
STACK = f"TypeError: {MESSAGE}\n    at update (/app/todos.js:18:30)\n    at async handle (/app/server.js:30:18)\n    at x (/app/node_modules/y/z.js:1:1)"
ERROR = LogError(at=1, type="TypeError", message=MESSAGE, file="/app/todos.js", line=18, stack=STACK)
SHOWS = f"# TypeError: {MESSAGE}\n#     at update (/workspace/todos.js:18:30)\nnot ok 1 - ticks off a task\n  error: 500 !== 200"
GOOD = "test('ticks off a task', async () => {});"


@pytest.mark.parametrize("output,yes", [
    (SHOWS, True),
    (f"E   TypeError: {MESSAGE}\ntodos.js:18: in update", True),
    (SHOWS.replace("todos.js", "other-todos.js"), False),         # another file
    (SHOWS.replace("todos.js", "other/todos.js"), True),          # only the end of the path is known
    (SHOWS.replace("TypeError", "RangeError"), False),
    (SHOWS.replace("trim", "length"), False),
    ("not ok 1 - ticks off a task\n  error: 500 !== 200", False),
])
def test_only_the_same_crash_counts(output, yes):
    assert repeats(output, ERROR, "todos.js") is yes


def test_numbers_in_the_message_may_differ():
    error = LogError(at=1, type="KeyError", message="4711", file="/app/shop/cart.py", line=3)
    assert repeats('File "/workspace/shop/cart.py", line 9, in total\nKeyError: 12', error, "shop/cart.py")


def test_own_files():
    assert own_files(STACK) == ["/app/todos.js", "/app/server.js"]


@pytest.fixture
def project(tmp_path):
    (tmp_path / "test").mkdir()
    (tmp_path / "todos.js").write_text("line\n" * 20)
    (tmp_path / "server.js").write_text("SERVER CODE\n")
    (tmp_path / "test" / "todos.test.js").write_text("EXAMPLE\n")
    (tmp_path / "package.json").write_text('{"scripts": {"test": "node --test"}}')
    return tmp_path


@pytest.fixture
def lab(monkeypatch):
    questions, commands = [], []

    def prepare(answers, runs):
        answers, runs = iter(answers), iter(runs)

        async def ask(question, refused):
            questions.append((question, list(refused)))
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return {"test": answer, "explanation": "No title."}

        class Docker:
            async def create_sandbox(self, *a): return "c1"
            async def cleanup(self, *a): pass
            async def run_tests(self, container, command):
                commands.append(command)
                passed, output = next(runs)
                return TestResult(passed=passed, exit_code=0 if passed else 1, stdout=output, stderr="", duration_seconds=0)

        monkeypatch.setattr(crash_test, "ask", ask)
        monkeypatch.setattr(crash_test, "docker_runner", Docker())
        return questions, commands
    return prepare


def write(project, file="todos.js", error=ERROR):
    return asyncio.run(write_crash_test(project, "image", plan_tests(str(project), file), error, file, "inc-1-ab", "+ changed"))


def test_a_test_that_fails_twice_like_the_live_app_is_kept(project, lab):
    questions, commands = lab([GOOD], [(False, SHOWS)] * 2)
    found, why = write(project)
    assert not why and found.path == "test/pulse-crash-1-ab.test.js"
    assert (project / found.path).read_text() == GOOD + "\n"
    assert commands == [found.command] * 2 and found.command.endswith("npm test -- test/pulse-crash-1-ab.test.js 2>&1")
    question = questions[0][0]
    assert all(part in question for part in ("SERVER CODE", "EXAMPLE", "+ changed", "todos.js:18", found.path))


def test_refused_tests_are_explained_and_removed(project, lab):
    questions, _ = lab(
        [f"throw new TypeError(\"{MESSAGE}\")", GOOD, GOOD],
        [(True, "ok 1"), (False, SHOWS), (True, "ok 1")],  # the last one fails only the first time
    )
    found, why = write(project)
    assert found is None and "passes" in why
    assert [len(r) for _, r in questions] == [0, 1, 2]
    assert "own message" in questions[1][1][0] and "does not trigger" in questions[2][1][1]
    assert not list(project.glob("test/pulse-*"))


def test_no_answer(project, lab):
    lab([RuntimeError("no credit")], [])
    assert write(project) == (None, "The AI did not answer: no credit")


def test_projects_without_tests(tmp_path, lab):
    lab([GOOD], [(False, SHOWS)] * 2)
    (tmp_path / "todos.js").write_text("x\n" * 20)
    found, _ = write(tmp_path)
    assert found.path == "test/pulse-crash-1-ab.test.js" and "node --test test/" in found.command
    (tmp_path / found.path).unlink()
    (tmp_path / "cart.ts").write_text("x\n")
    assert "does not know" in write(tmp_path, "cart.ts")[1]


def test_python_in_a_subfolder(tmp_path, lab):
    api = tmp_path / "api"
    (api / "tests").mkdir(parents=True)
    (api / "requirements.txt").write_text("")
    (api / "cart.py").write_text("x = 1\n" * 5)
    (api / "tests" / "test_cart.py").write_text("")
    error = LogError(at=1, type="ZeroDivisionError", message="division by zero", file="/srv/cart.py", line=3)
    lab(["def test_x(): pass"], [(False, "cart.py:3: in total\nE   ZeroDivisionError: division by zero\n1 failed")] * 2)
    found, why = write(tmp_path, "api/cart.py", error)
    assert not why and found.path == "api/tests/test_pulse_crash_1_ab.py"
    assert "cd /workspace/api " in found.command and "tests/test_pulse_crash_1_ab.py 2>&1" in found.command


@pytest.mark.parametrize("file", ["test/pulse-crash-1-ab.test.js", "test_todos.js"])
def test_a_fix_may_not_touch_the_tests(project, file):
    (project / file).parent.mkdir(exist_ok=True)
    (project / file).write_text("a\n")
    result = validate_patch(f"--- a/{file}\n+++ b/{file}\n@@ -1 +1 @@\n-a\n+b\n", str(project), "todos.js")
    assert not result.valid and "modifies" in result.message

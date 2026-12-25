"""A full audit: which files it reads, and what it remembers about them."""

import subprocess

import pytest
from fastapi.testclient import TestClient

from app import main, state_tracker
from app.agents import full_audit
from app.models.agent_models import AgentResult, Finding, ReviewAPIResponse


@pytest.fixture
def project(tmp_path, monkeypatch):
    for module in (state_tracker, full_audit):
        monkeypatch.setattr(module, "get_project_root", lambda: str(tmp_path))
    return tmp_path


def names(project):
    return [f.relative_to(project.resolve()).as_posix() for f in state_tracker.collect_project_files(str(project))]


@pytest.mark.parametrize("by_git", [True, False])
def test_only_code_that_people_write(project, by_git):
    for name in ("src/café.py", "src/a b.ts", "package-lock.json", "web/app.min.js", "node_modules/x/i.js", "logo.png", ".pulse/state.json"):
        path = project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}")
    if by_git:
        subprocess.run(["git", "init", "-q", str(project)], check=True)
    assert names(project) == ["src/a b.ts", "src/café.py"]


@pytest.mark.parametrize("text", ["[]", "null", '{"schema_version": 1}', '{"files": []}', '{"files": {"a.py": "x"}}', "{broken"])
def test_an_odd_state_file_is_a_fresh_start(project, text):
    (project / ".pulse").mkdir()
    (project / ".pulse" / "state.json").write_text(text)
    (project / "a.py").write_text("x = 1\n")
    assert state_tracker.get_files_needing_scan(str(project))[1]["files_to_scan"] == 1
    state = state_tracker.load_state()
    state_tracker.update_file_state(state, "a.py", "x", 0)
    assert state_tracker.save_state(state)


def test_deleted_files_are_forgotten(project):
    (project / "a.py").write_text("x = 1\n")
    state = state_tracker.load_state()
    for name in ("a.py", "gone.py"):
        state_tracker.update_file_state(state, name, "x", 0)
    state_tracker.forget_missing_files(state, str(project))
    assert list(state["files"]) == ["a.py"]


def test_the_hash_belongs_to_what_was_read(project):
    (project / "a.py").write_bytes(b"x = 1\r\n")
    [file] = state_tracker.collect_project_files(str(project))
    pairs, hashes = state_tracker.read_files([file, project / "gone.py"], str(project))
    assert pairs == [("a.py", "x = 1\n")] and hashes == {"a.py": state_tracker.file_sha256(file)}


# ─── What is remembered ───


GOOD = AgentResult(agent_name="security")
FAILED = AgentResult(agent_name="security", error="401: wrong API key")


@pytest.fixture
def audit(project, monkeypatch):
    """Runs an audit with one file per batch. `answer` stands for the review of a batch."""
    reviewed = []
    in_batches = state_tracker.batch_files_by_size
    monkeypatch.setattr(state_tracker, "batch_files_by_size", lambda pairs: in_batches(pairs, max_chars_per_batch=1))

    def run(answer, force=False):
        reviewed.clear()

        async def review(request):
            [name] = request.changed_files
            reviewed.append(name)
            found = answer(name)
            return found if isinstance(found, ReviewAPIResponse) else ReviewAPIResponse(review_id=request.review_id, results=found)

        monkeypatch.setattr(full_audit, "run_review", review)
        response = TestClient(main.app).post("/api/review/full", json={"force": force})
        assert response.status_code == 200
        return response.json(), list(reviewed)

    for name in ("a.py", "b.py", "c.py"):
        (project / name).write_text("x = 1\n")
    return run


def test_reviewed_files_are_skipped_next_time(audit, project):
    issue = Finding(file="b.py", line=1, severity="warning", category="bug", title="T", explanation="E")
    done, _ = audit(lambda name: [AgentResult(agent_name="security", findings=[issue])] if name == "b.py" else [GOOD])
    assert done["status"] == "completed" and "1 issue(s)" in done["message"]
    files = state_tracker.load_state()["files"]
    assert files["b.py"]["status"] == "has_findings" and files["a.py"]["status"] == "clean"
    again, reviewed = audit(lambda _: [GOOD])
    assert reviewed == [] and "up to date" in again["message"]
    assert audit(lambda _: [GOOD], force=True)[1] == ["a.py", "b.py", "c.py"]


def test_a_file_whose_agent_failed_is_not_called_clean(audit):
    done, _ = audit(lambda name: [FAILED] if name == "b.py" else [GOOD])
    assert done["status"] == "completed" and done["scan_stats"]["files_unfinished"] == 1
    assert "1 file(s) could not be reviewed completely" in done["message"] and "wrong API key" in done["message"]
    assert audit(lambda _: [GOOD])[1] == ["b.py"]


def test_when_nothing_works_the_audit_stops_early_and_says_why(audit):
    done, reviewed = audit(lambda _: [FAILED])
    assert done["status"] == "error" and "wrong API key" in done["message"]
    assert reviewed == ["a.py", "b.py"] and done["scan_stats"]["files_unfinished"] == 3
    assert state_tracker.load_state()["files"] == {}


def test_a_batch_that_breaks_keeps_the_others(audit):
    def answer(name):
        if name == "a.py":
            raise RuntimeError("boom")
        return [GOOD]

    done, reviewed = audit(answer)
    assert done["status"] == "completed" and "boom" in done["message"] and len(reviewed) == 3
    assert set(state_tracker.load_state()["files"]) == {"b.py", "c.py"}


def test_files_that_change_or_vanish_during_the_audit(audit, project):
    """The answer was an error page when a file was deleted, and an edit was taken for reviewed."""
    def answer(name):
        if name == "a.py":
            (project / "a.py").write_text("x = 2\n")
            (project / "b.py").unlink()
        return [GOOD]

    assert audit(answer)[0]["status"] == "completed"
    assert audit(lambda _: [GOOD])[1] == ["a.py"]


def test_a_cancelled_audit_does_not_start_all_over(audit):
    done, _ = audit(lambda name: ReviewAPIResponse(status="cancelled") if name == "c.py" else [GOOD])
    assert done["status"] == "cancelled"
    assert audit(lambda _: [GOOD])[1] == ["c.py"]

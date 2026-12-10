"""A repair is skipped, without LLM calls, when the flagged code is gone from disk."""

import asyncio

from app.agents import repair_runner
from app.agents.repair_runner import gone_from_disk
from app.models.agent_models import Finding, RepairStatus, Severity


def f(evidence, file="src/new.jsx"):
    return Finding(file=file, line=1, severity=Severity.INFO, category="debug", title="Stray debug log",
                   explanation="", suggested_fix="", confidence=0.9, evidence=evidence)


def test_code_still_on_disk_is_repaired(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/new.jsx").write_text('const a = 1;\nconsole.log("Hello");\n')
    assert gone_from_disk(str(tmp_path), [f('+console.log("Hello");')]) is None
    # spacing differences don't count as a change
    assert gone_from_disk(str(tmp_path), [f('+console.log( "Hello" );')]) is None


def test_code_edited_away_after_staging_is_skipped(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/new.jsx").write_text("")          # emptied after staging
    reason = gone_from_disk(str(tmp_path), [f('+console.log("Hello");')])
    assert reason and "no longer in src/new.jsx" in reason


def test_deleted_file_is_skipped(tmp_path):
    assert "no longer in your working copy" in gone_from_disk(str(tmp_path), [f('+console.log("Hello");')])


def test_one_finding_of_a_group_still_present_means_repair(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/new.jsx").write_text("let total = 0;\n")
    assert gone_from_disk(str(tmp_path), [f('+console.log("Hello");'), f("+let total = 0;")]) is None


def test_no_quoted_code_or_no_project_lets_the_agent_try(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/new.jsx").write_text("x\n")
    assert gone_from_disk(str(tmp_path), [f("")]) is None
    assert gone_from_disk(None, [f('+console.log("Hello");')]) is None


def test_run_repair_skips_without_calling_the_llm(tmp_path, monkeypatch):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/new.jsx").write_text("")
    events = []

    async def fake_emit(name, data):
        events.append(name)

    async def no_llm(**kwargs):
        raise AssertionError("the repair agent must not be called")

    monkeypatch.setattr(repair_runner, "emit_event", fake_emit)
    monkeypatch.setattr(repair_runner.repair_agent, "generate_fix", no_llm)
    result = asyncio.run(repair_runner.run_repair(
        f('+console.log("Hello");'), 3, "", ["src/new.jsx"], project_path=str(tmp_path)))
    assert result.status == RepairStatus.SKIPPED and result.attempts_taken == 0
    assert result.patch == "" and "no longer in src/new.jsx" in result.error
    assert events == ["repair_started", "repair_skipped"]

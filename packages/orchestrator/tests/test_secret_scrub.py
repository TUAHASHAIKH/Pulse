"""Secrets an agent reports must not stay in the files Pulse saves."""

import asyncio
import json
import time

import pytest

from app import history_store, settings_store
from app.agents.repair_runner import gone_from_disk
from app.main import report_false_positive
from app.models.agent_models import (
    AgentResult, Finding, RepairResult, RepairStatus, ReviewRequest, ReviewSource, Severity,
)
from app.validation.secret_scrub import MARK, scrub, scrub_log
from app.validation.suppression import apply_suppressions

PASSWORD = "letmein99"  # too short and plain for the scanner


@pytest.fixture
def pulse_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_store, "_get_settings_path", lambda: tmp_path / ".pulse" / "settings.json")
    return tmp_path / ".pulse"


def _finding(category="hardcoded-secret", evidence=f'+db = connect("shop", "{PASSWORD}")'):
    return Finding(file="app.py", line=1, severity=Severity.CRITICAL, category=category, title="Password in code",
                   explanation=f"{PASSWORD} is in the source", suggested_fix="", confidence=0.9, evidence=evidence)


def _repair(status=RepairStatus.SUCCEEDED):
    return RepairResult(finding_index=0, finding_title="Password in code", status=status,
                        patch=f'--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-db = connect("shop", "{PASSWORD}")\n+db = connect("shop", PW)\n')


def _save():
    request = ReviewRequest(diff=f'+db = connect("shop", "{PASSWORD}")\n', source=ReviewSource.CLI)
    history_store.save_review("s1", status="completed", request=request, started_at=0.0,
                              results=[AgentResult(agent_name="security", findings=[_finding()])],
                              repair_results=[_repair()])


def test_reported_password_is_removed_from_the_whole_saved_review(pulse_dir):
    _save()
    text = (pulse_dir / "history" / "s1.json").read_text(encoding="utf-8")
    assert PASSWORD not in text and text.count(MARK) >= 4  # diff, evidence, explanation, patch
    assert "connect(" in text and "app.py" in text


def test_a_repair_added_after_a_restart_is_cleaned_too(pulse_dir):
    _save()  # the saved finding no longer says what the password was
    history_store.replace_repairs("s1", [_repair(RepairStatus.UNVERIFIED)])
    assert PASSWORD not in (pulse_dir / "history" / "s1.json").read_text(encoding="utf-8")


def test_ordinary_code_is_saved_unchanged(pulse_dir):
    patch = "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-token = get_token(user)\n+token = get_token(user, 'utf-8')\n"
    request = ReviewRequest(diff=patch, source=ReviewSource.CLI)
    history_store.save_review("s2", status="completed", request=request, started_at=0.0,
                              results=[AgentResult(agent_name="code_quality", findings=[_finding("bug", "x = 'version2024'")])],
                              repair_results=[RepairResult(finding_index=0, patch=patch)])
    record = history_store.load_review("s2")
    assert record["diff"] == patch and record["repair_results"][0]["patch"] == patch
    assert record["results"][0]["findings"][0]["evidence"] == "x = 'version2024'"


def test_password_in_a_connection_string_is_removed():
    assert scrub("url = 'postgres://app:hunter2@db/shop'") == f"url = 'postgres://app:{MARK}@db/shop'"
    assert scrub("url = 'postgres://app:${PASS}@db/shop'") == "url = 'postgres://app:${PASS}@db/shop'"


def test_reloaded_finding_can_still_be_repaired(pulse_dir, tmp_path):
    _save()
    (tmp_path / "app.py").write_text(f'db = connect("shop", "{PASSWORD}")\n', encoding="utf-8")
    saved = Finding(**history_store.load_review("s1")["results"][0]["findings"][0])
    assert MARK in saved.evidence
    assert gone_from_disk(str(tmp_path), [saved]) is None


@pytest.mark.parametrize("reloaded", [False, True])
def test_false_positive_is_remembered_without_the_password(pulse_dir, reloaded):
    _save()
    evidence = history_store.load_review("s1")["results"][0]["findings"][0]["evidence"] if reloaded else _finding().evidence
    asyncio.run(report_false_positive({"file": "app.py", "category": "hardcoded-secret", "title": "t", "evidence": evidence}))
    stored = (pulse_dir / "agent_feedback.json").read_text(encoding="utf-8")
    assert PASSWORD not in stored and json.loads(stored)[0]["fingerprint"]
    _, suppressed = apply_suppressions([AgentResult(agent_name="security", findings=[_finding()])], None)
    assert suppressed == 1


def test_long_log_lines_are_cleaned_quickly():
    """One long line without spaces used to take minutes, and Guard waited for it."""
    start = time.perf_counter()
    for text in ("a" * 50_000, "token" * 10_000, "a." * 25_000 + "=1", "x-" * 25_000 + "@"):
        scrub_log(text)
    assert time.perf_counter() - start < 2


@pytest.mark.parametrize("text, clean", [
    ("db.password=hunter2x", "db.password=<REDACTED_SECRET>"),
    ('{"my-api-key": "abcd1234"}', '{"my-api-key": "<REDACTED_SECRET>"}'),
    ("mail to ali.khan+x@mail.example.com now", "mail to <EMAIL> now"),
    ("tokens used: 5123", "tokens used: 5123"),
])
def test_log_values_are_still_found(text, clean):
    assert scrub_log(text) == clean

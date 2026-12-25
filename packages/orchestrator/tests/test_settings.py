"""Settings: whatever is in the file, a review must be able to run."""

import json

import pytest
from fastapi.testclient import TestClient

from app import main, settings_store
from app.settings_store import DEFAULTS, get_setting, load_settings


@pytest.fixture
def file(tmp_path, monkeypatch):
    path = tmp_path / ".pulse" / "settings.json"
    path.parent.mkdir()
    monkeypatch.setattr(settings_store, "_get_settings_path", lambda: path)
    return path


@pytest.mark.parametrize("text", ["[]", "null", "{broken", "", "7"])
def test_a_file_that_is_no_settings_gives_the_defaults(file, text):
    file.write_text(text)
    assert load_settings() == DEFAULTS


def test_a_file_saved_by_notepad_counts(file):
    """It begins with a hidden mark (BOM), and all settings were silently ignored."""
    file.write_bytes(b'\xef\xbb\xbf{"auto_repair": false}')
    assert get_setting("auto_repair") is False


def test_a_value_nobody_can_use_is_ignored(file):
    """"repair_concurrency": "two" ended every review with an error."""
    file.write_text(json.dumps({"repair_concurrency": "two", "auto_repair": "yes", "fix_delivery": "email", "min_confidence_threshold": 0.8, "newer": "kept"}))
    found = load_settings()
    assert (found["repair_concurrency"], found["auto_repair"], found["fix_delivery"]) == (2, True, "ask")
    assert found["min_confidence_threshold"] == 0.8 and found["newer"] == "kept"


def test_the_api_refuses_such_a_value(file):
    client = TestClient(main.app)
    answer = client.post("/api/settings", json={"repair_concurrency": "two", "auto_repair": False})
    assert answer.status_code == 422 and "repair_concurrency" in answer.json()["detail"]
    assert not file.exists()
    assert client.post("/api/settings", json={"repair_concurrency": 3}).json()["settings"]["repair_concurrency"] == 3

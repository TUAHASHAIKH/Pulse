"""Which key, provider and model Pulse uses: environment, then .pulse/config.json, then .env."""

import json
import os
from pathlib import Path

import pytest

from app import config, settings_store, state_tracker


@pytest.fixture
def start(tmp_path, monkeypatch):
    """Gives the settings of a server that starts with these files and environment variables."""
    def start(content=None, dotenv="", **environment):
        (tmp_path / ".pulse").mkdir(exist_ok=True)
        if content is not None:
            data = content if isinstance(content, bytes) else json.dumps(content).encode()
            (tmp_path / ".pulse" / "config.json").write_bytes(data)
        (tmp_path / ".env").write_text(dotenv)
        monkeypatch.setattr(os, "environ", {"PULSE_PROJECT_ROOT": str(tmp_path), **environment})
        return config.load_settings_from(config._find_pulse_config(), _env_file=str(tmp_path / ".env"))
    return start


OTHER = "LLM_API_KEY=other\nLLM_PROVIDER=groq\nLLM_MODEL=groq-model\n"
MINE = {"llm_api_key": "mine", "llm_provider": "openai", "llm_model": "m"}


def llm(settings):
    return settings.llm_api_key, settings.llm_provider, settings.llm_model


def test_the_order_of_the_sources(start):
    assert llm(start(MINE, OTHER)) == ("mine", "openai", "m")
    assert llm(start(MINE, OTHER, LLM_MODEL="now")) == ("mine", "openai", "now")
    assert llm(start({}, OTHER)) == ("other", "groq", "groq-model")


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16"])
def test_a_file_saved_by_notepad_is_read(start, encoding):
    assert llm(start(json.dumps(MINE).encode(encoding), OTHER)) == ("mine", "openai", "m")


@pytest.mark.parametrize("content", [b'{"llm_api_key": "mine",}', b"", b"[]", b"null"])
def test_a_damaged_file_never_leads_to_another_key(start, content):
    """A comma too many made Pulse use the key of a .env file, without a word."""
    settings = start(content, OTHER)
    assert settings.llm_api_key == "" and "config.json" in settings.config_problem
    assert "mine" not in settings.config_problem


def test_a_key_is_not_mixed_with_the_model_of_another_provider(start):
    assert llm(start({"llm_api_key": "mine"}, OTHER)) == ("mine", "anthropic", "")


def test_null_means_not_set(start):
    assert llm(start({**MINE, "llm_model": None})) == ("mine", "openai", "")


def test_other_values_in_a_env_file_do_not_stop_the_server(start):
    assert start(MINE, "DATABASE_URL=postgres://x\nPORT=3000\n").llm_api_key == "mine"


def test_without_a_config_file_everything_still_belongs_to_the_project(tmp_path, monkeypatch):
    """With the key in an environment variable, settings and history of all projects were mixed in the server's own folder."""
    monkeypatch.setattr(config, "_pulse_config", None)
    monkeypatch.setenv("PULSE_PROJECT_ROOT", str(tmp_path))
    monkeypatch.chdir(Path(config.__file__).parent)
    assert config.get_project_root() == str(tmp_path)
    assert settings_store._get_settings_path() == tmp_path / ".pulse" / "settings.json"
    assert state_tracker._get_state_path() == tmp_path / ".pulse" / "state.json"

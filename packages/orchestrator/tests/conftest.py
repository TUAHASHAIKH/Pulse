"""Shared test setup."""

import pytest


@pytest.fixture(autouse=True)
def _no_llm_cache(monkeypatch):
    """Tests must never read or write the real .pulse/cache (tests opt in explicitly)."""
    monkeypatch.setenv("PULSE_LLM_CACHE", "0")

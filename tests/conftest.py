"""Shared test setup: tests never use the developer's .env values or real keys."""

import pytest
from tenacity import wait_none

from src.config import LLMProvider, settings
from src.llm import gateway as gateway_module


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch):
    # settings was built from .env at import; wipe everything that could reach a real provider
    monkeypatch.setattr(settings, "llm_provider", None)
    for key in (
        "claude_api_key",
        "openai_api_key",
        "gemini_api_key",
        "ollama_base_url",
    ):
        monkeypatch.setattr(settings, key, "")
    monkeypatch.setattr(
        gateway_module, "RETRY_WAIT", wait_none()
    )  # no real sleeps in tests


@pytest.fixture
def ollama_provider(monkeypatch):
    """A configured provider whose host does not exist: every test using it must mock the call."""
    monkeypatch.setattr(settings, "llm_provider", LLMProvider.OLLAMA)
    monkeypatch.setattr(settings, "ollama_base_url", "http://ollama.test:11434")

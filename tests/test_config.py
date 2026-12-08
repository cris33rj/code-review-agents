import pytest
from pydantic import ValidationError

from src.config import Settings


def test_empty_llm_provider_means_unset(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "")
    assert (
        Settings(_env_file=None).llm_provider is None
    )  # /ready 503, not a crash at import


def test_misspelled_llm_provider_still_fails_fast(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "olama")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)

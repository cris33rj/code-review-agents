from fastapi.testclient import TestClient

from src.api.main import app
from src.config import LLMProvider, settings
from src.llm.errors import LLMTimeout
from src.llm.gateway import LLMGateway

client = TestClient(app)


def test_health_is_independent_of_llm_config(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", LLMProvider.CLAUDE)
    monkeypatch.setattr(settings, "claude_api_key", "")
    assert client.get("/health").status_code == 200


def test_ready_is_503_when_key_missing(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", LLMProvider.CLAUDE)
    monkeypatch.setattr(settings, "claude_api_key", "")
    r = client.get("/ready")
    assert r.status_code == 503
    assert "CLAUDE_API_KEY" in r.json()["detail"]


def test_ready_never_calls_the_llm(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", LLMProvider.CLAUDE)
    monkeypatch.setattr(settings, "claude_api_key", "sk-test")

    async def forbidden(self, *args, **kwargs):
        raise AssertionError("readiness probe called the LLM")

    monkeypatch.setattr(LLMGateway, "generate", forbidden)
    assert client.get("/ready").status_code == 200


def test_ready_is_503_when_provider_unset(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", None)
    r = client.get("/ready")
    assert r.status_code == 503
    assert "LLM_PROVIDER" in r.json()["detail"]
    assert (
        client.get("/providers").status_code == 200
    )  # must not crash on an unset provider


def test_review_maps_llm_timeout_to_504(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", LLMProvider.OLLAMA)
    monkeypatch.setattr(settings, "ollama_base_url", "http://ollama.test:11434")

    async def timeout(self, *args, **kwargs):
        raise LLMTimeout("test")

    monkeypatch.setattr(LLMGateway, "generate", timeout)
    r = client.post("/review", json={"code": "print(1)", "parallel": True})
    assert r.status_code == 504

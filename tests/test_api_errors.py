import asyncio
import logging

import httpx
from fastapi.testclient import TestClient

from src.agents.security_reviewer import SecurityReviewer
from src.agents.style_reviewer import StyleReviewer
from src.api.main import app
from src.config import settings
from src.llm.errors import LLMTimeout
from src.llm.gateway import LLMGateway, OllamaClient

client = TestClient(app)


def test_oversized_code_is_rejected_with_422():
    r = client.post("/review", json={"code": "x" * (settings.max_code_length + 1)})
    assert r.status_code == 422


def test_provider_error_text_never_reaches_client_or_logs(
    ollama_provider, monkeypatch, caplog
):
    async def leaky(self, prompt, system_prompt=None):
        request = httpx.Request("POST", "http://ollama.test/api/generate")
        raise httpx.HTTPStatusError(
            "LEAKED-PROVIDER-BODY",
            request=request,
            response=httpx.Response(401, request=request),
        )

    monkeypatch.setattr(OllamaClient, "generate", leaky)
    caplog.set_level(logging.DEBUG)
    r = client.post(
        "/review", json={"code": "SECRET_CODE_MARKER = 1", "parallel": True}
    )
    assert r.status_code == 502
    assert r.json()["detail"] == "LLM provider rejected the credentials"
    logged = " ".join(str(record.__dict__) for record in caplog.records)
    assert "LEAKED-PROVIDER-BODY" not in r.text + logged
    assert "SECRET_CODE_MARKER" not in logged


def test_unexpected_error_is_a_generic_500(ollama_provider, monkeypatch):
    async def boom(self, *args, **kwargs):
        raise RuntimeError("internal detail sk-must-not-leak")

    monkeypatch.setattr(LLMGateway, "generate", boom)
    r = client.post("/review", json={"code": "x = 1"})
    assert r.status_code == 500
    assert r.json()["detail"] == "Internal error"


def test_parallel_failure_cancels_the_other_review(ollama_provider, monkeypatch):
    cancelled = {"security": False}

    async def slow_security(self, code, language=None):
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled["security"] = True
            raise

    async def failing_style(self, code, language=None):
        raise LLMTimeout("test")

    monkeypatch.setattr(SecurityReviewer, "review", slow_security)
    monkeypatch.setattr(StyleReviewer, "review", failing_style)
    r = client.post("/review", json={"code": "x = 1", "parallel": True})
    assert r.status_code == 504
    assert cancelled["security"], "the sibling review kept running (orphaned paid call)"


def test_review_deadline_returns_504(ollama_provider, monkeypatch):
    monkeypatch.setattr(settings, "review_deadline", 0.2)

    async def slow(self, *args, **kwargs):
        await asyncio.sleep(5)
        return "too late"

    monkeypatch.setattr(LLMGateway, "generate", slow)
    r = client.post("/review", json={"code": "x = 1", "parallel": False})
    assert r.status_code == 504
    assert "too long" in r.json()["detail"]

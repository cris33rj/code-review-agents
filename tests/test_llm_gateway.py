import httpx
import pytest
from tenacity import wait_none

from src.config import LLMProvider, settings
from src.llm import gateway as gateway_module
from src.llm.errors import LLMAuthError, LLMRateLimited, LLMTimeout


def _status_error(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://llm.test/api/generate")
    return httpx.HTTPStatusError(
        f"HTTP {code}", request=request, response=httpx.Response(code, request=request)
    )


@pytest.fixture
def gateway(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", LLMProvider.OLLAMA)
    monkeypatch.setattr(settings, "ollama_base_url", "http://ollama.test:11434")
    monkeypatch.setattr(settings, "llm_max_retries", 2)
    monkeypatch.setattr(
        gateway_module, "RETRY_WAIT", wait_none()
    )  # no real sleeps in tests
    return gateway_module.LLMGateway()


def _always_fail(gateway, monkeypatch, exc):
    calls = {"n": 0}

    async def fake_generate(prompt, system_prompt=None):
        calls["n"] += 1
        raise exc

    monkeypatch.setattr(gateway.client, "generate", fake_generate)
    return calls


@pytest.mark.asyncio
async def test_timeout_is_retried_then_raised(gateway, monkeypatch):
    calls = _always_fail(gateway, monkeypatch, httpx.ReadTimeout("slow"))
    with pytest.raises(LLMTimeout):
        await gateway.generate("hi")
    assert calls["n"] == 3  # 1 attempt + 2 retries


@pytest.mark.asyncio
async def test_rate_limit_is_retried(gateway, monkeypatch):
    calls = _always_fail(gateway, monkeypatch, _status_error(429))
    with pytest.raises(LLMRateLimited):
        await gateway.generate("hi")
    assert calls["n"] == 3


@pytest.mark.asyncio
async def test_bad_key_is_not_retried(gateway, monkeypatch):
    calls = _always_fail(gateway, monkeypatch, _status_error(401))
    with pytest.raises(LLMAuthError):
        await gateway.generate("hi")
    assert calls["n"] == 1


@pytest.mark.asyncio
async def test_failed_attempt_logs_status_detail(gateway, monkeypatch, caplog):
    _always_fail(gateway, monkeypatch, _status_error(503))
    with pytest.raises(Exception):
        await gateway.generate("hi")
    failed = [r for r in caplog.records if r.getMessage() == "llm_call_failed"]
    assert [r.attempt for r in failed] == [1, 2, 3]
    assert all(r.detail == "ollama: HTTP 503" for r in failed)

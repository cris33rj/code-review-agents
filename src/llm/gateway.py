"""
LLM Gateway - Unified interface for multiple LLM providers.
Supports Ollama (local), Claude, OpenAI and Gemini.

Retries happen in ONE place (LLMGateway.generate); every SDK has its own retries
turned off, so a "2 retries" setting means exactly 3 attempts for every provider.
"""

import logging
import time
from abc import ABC, abstractmethod
from typing import Optional

import anthropic
import httpx
import openai
from google import genai
from google.genai import types
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
    wait_random_exponential,
)

from src.config import LLMProvider, settings
from src.llm.errors import LLMError, LLMNotConfigured, translate_error

logger = logging.getLogger("llm")

# Module-level so tests can swap it for tenacity.wait_none()
RETRY_WAIT = wait_random_exponential(
    multiplier=1, max=10
)  # "full jitter" exponential backoff


def _is_retryable(exc: BaseException) -> bool:
    return isinstance(exc, LLMError) and exc.retryable


def provider_config_error(provider: Optional[LLMProvider]) -> Optional[str]:
    """Why `provider` cannot be used, or None. Never does network I/O."""
    if provider is None:
        return "LLM_PROVIDER is not set"
    required = {
        LLMProvider.OLLAMA: ("OLLAMA_BASE_URL", settings.ollama_base_url),
        LLMProvider.CLAUDE: ("CLAUDE_API_KEY", settings.claude_api_key),
        LLMProvider.OPENAI: ("OPENAI_API_KEY", settings.openai_api_key),
        LLMProvider.GEMINI: ("GEMINI_API_KEY", settings.gemini_api_key),
    }.get(provider)
    if required and not required[1]:
        return f"{required[0]} is required for the {provider.value} provider"
    return None


class BaseLLMClient(ABC):
    """Abstract base class for LLM clients."""

    @abstractmethod
    async def generate(self, prompt: str, system_prompt: Optional[str] = None) -> str:
        """Generate a response from the LLM."""
        pass


class OllamaClient(BaseLLMClient):
    """Client for Ollama (local LLM)."""

    def __init__(self, base_url: str, model: str):
        self.base_url = base_url.rstrip("/")
        self.model = model

    async def generate(self, prompt: str, system_prompt: Optional[str] = None) -> str:
        async with httpx.AsyncClient(timeout=settings.request_timeout) as client:
            payload = {
                "model": self.model,
                "prompt": prompt,
                "stream": False,
            }

            if system_prompt:
                payload["system"] = system_prompt

            response = await client.post(f"{self.base_url}/api/generate", json=payload)
            response.raise_for_status()
            data = response.json()
            return data.get("response", "")


class ClaudeClient(BaseLLMClient):
    """Client for Anthropic Claude API."""

    def __init__(self, api_key: str, model: str):
        self.client = anthropic.AsyncAnthropic(
            api_key=api_key, timeout=settings.request_timeout, max_retries=0
        )
        self.model = model

    async def generate(self, prompt: str, system_prompt: Optional[str] = None) -> str:
        kwargs = {
            "model": self.model,
            "max_tokens": 4096,
            "messages": [{"role": "user", "content": prompt}],
        }

        if system_prompt:
            kwargs["system"] = system_prompt

        message = await self.client.messages.create(**kwargs)
        return message.content[0].text


class OpenAIClient(BaseLLMClient):
    """Client for OpenAI API."""

    def __init__(self, api_key: str, model: str):
        self.client = openai.AsyncOpenAI(
            api_key=api_key, timeout=settings.request_timeout, max_retries=0
        )
        self.model = model

    async def generate(self, prompt: str, system_prompt: Optional[str] = None) -> str:
        messages = []

        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})

        messages.append({"role": "user", "content": prompt})

        response = await self.client.chat.completions.create(
            model=self.model, messages=messages, max_tokens=4096
        )
        return response.choices[0].message.content


class GeminiClient(BaseLLMClient):
    """Client for Google Gemini API."""

    def __init__(self, api_key: str, model: str):
        # google-genai takes the timeout in MILLISECONDS
        self.client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                timeout=int(settings.request_timeout * 1000)
            ),
        )
        self.model = model

    async def generate(self, prompt: str, system_prompt: Optional[str] = None) -> str:
        contents = prompt
        config = {"max_output_tokens": 4096}
        if system_prompt:
            config["system_instruction"] = system_prompt

        response = await self.client.aio.models.generate_content(
            model=self.model,
            contents=contents,
            config=config,
        )
        return response.text


class LLMGateway:
    """
    Unified gateway for LLM access.
    Automatically selects the appropriate client based on configuration.
    """

    def __init__(self, provider: Optional[LLMProvider] = None):
        self.provider = provider or settings.llm_provider
        self.client = self._create_client()

    def _create_client(self) -> BaseLLMClient:
        problem = provider_config_error(self.provider)
        if problem:
            raise LLMNotConfigured(problem)
        if self.provider == LLMProvider.OLLAMA:
            return OllamaClient(
                base_url=settings.ollama_base_url, model=settings.ollama_model
            )
        if self.provider == LLMProvider.CLAUDE:
            return ClaudeClient(
                api_key=settings.claude_api_key, model=settings.claude_model
            )
        if self.provider == LLMProvider.OPENAI:
            return OpenAIClient(
                api_key=settings.openai_api_key, model=settings.openai_model
            )
        if self.provider == LLMProvider.GEMINI:
            return GeminiClient(
                api_key=settings.gemini_api_key, model=settings.gemini_model
            )
        raise LLMNotConfigured(f"Unknown LLM provider: {self.provider}")

    async def generate(self, prompt: str, system_prompt: Optional[str] = None) -> str:
        """Generate a response, retrying retryable errors with jittered backoff.

        Every failure is translated to an LLMError. Logs carry metadata only
        (provider, model, attempt, duration), never the prompt or the output.
        """
        info = self.get_provider_info()
        async for attempt in AsyncRetrying(
            retry=retry_if_exception(_is_retryable),
            stop=stop_after_attempt(settings.llm_max_retries + 1),
            wait=RETRY_WAIT,
            reraise=True,
        ):
            with attempt:
                fields = {
                    "provider": info["provider"],
                    "model": info.get("model"),
                    "attempt": attempt.retry_state.attempt_number,
                }
                started = time.perf_counter()
                try:
                    text = await self.client.generate(prompt, system_prompt)
                except Exception as exc:
                    error = translate_error(info["provider"], exc)
                    logger.warning(
                        "llm_call_failed",
                        extra={
                            **fields,
                            "error": type(error).__name__,
                            # str(error) is built by translate_error: provider + HTTP status
                            # or exception class only, never the provider's message text
                            "detail": str(error),
                            "retryable": error.retryable,
                            "duration_ms": round(
                                (time.perf_counter() - started) * 1000, 1
                            ),
                        },
                    )
                    raise error from exc
                logger.info(
                    "llm_call_ok",
                    extra={
                        **fields,
                        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                    },
                )
                return text

    def get_provider_info(self) -> dict:
        """Return information about the current provider."""
        info = {"provider": self.provider.value}

        if self.provider == LLMProvider.OLLAMA:
            info["model"] = settings.ollama_model
            info["base_url"] = settings.ollama_base_url
        elif self.provider == LLMProvider.CLAUDE:
            info["model"] = settings.claude_model
        elif self.provider == LLMProvider.OPENAI:
            info["model"] = settings.openai_model
        elif self.provider == LLMProvider.GEMINI:
            info["model"] = settings.gemini_model

        return info


# Convenience function
async def generate_response(prompt: str, system_prompt: Optional[str] = None) -> str:
    """Quick helper to generate a response using default settings."""
    gateway = LLMGateway()
    return await gateway.generate(prompt, system_prompt)

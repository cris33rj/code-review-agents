"""Provider-neutral LLM errors. The gateway translates every SDK exception into one of these."""

import anthropic
import httpx
import openai
from google.genai import errors as genai_errors


class LLMError(Exception):
    retryable = False
    http_status = 502  # the upstream dependency failed
    public_message = (
        "LLM provider error"  # safe to return to clients; str(exc) is for logs only
    )


class LLMNotConfigured(LLMError):
    http_status = 503
    public_message = "LLM provider is not configured"


class LLMTimeout(LLMError):
    retryable = True
    http_status = 504
    public_message = "LLM provider timed out"


class LLMUnavailable(LLMError):
    retryable = True
    http_status = 503
    public_message = "LLM provider is unavailable"


class LLMRateLimited(LLMError):
    retryable = True
    http_status = 503
    public_message = "LLM provider rate limit reached, retry later"


class LLMAuthError(LLMError):
    public_message = "LLM provider rejected the credentials"


class LLMBadRequest(LLMError):
    public_message = "LLM provider rejected the request"


# Order matters: timeout classes are subclasses of the connection-error classes.
_TIMEOUTS = (httpx.TimeoutException, anthropic.APITimeoutError, openai.APITimeoutError)
_CONNECTION = (
    httpx.TransportError,
    anthropic.APIConnectionError,
    openai.APIConnectionError,
)


def _status_of(exc: Exception) -> int | None:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code
    if isinstance(exc, (anthropic.APIStatusError, openai.APIStatusError)):
        return exc.status_code
    if isinstance(exc, genai_errors.APIError):
        return exc.code
    return None


def translate_error(provider: str, exc: Exception) -> LLMError:
    if isinstance(exc, LLMError):
        return exc
    if isinstance(exc, _TIMEOUTS):
        return LLMTimeout(f"{provider}: timeout")
    if isinstance(exc, _CONNECTION):
        return LLMUnavailable(f"{provider}: connection error ({type(exc).__name__})")
    status = _status_of(exc)
    if status == 429:
        return LLMRateLimited(f"{provider}: HTTP 429")
    if status == 408:  # provider-side request timeout
        return LLMTimeout(f"{provider}: HTTP 408")
    if status == 409:  # transient conflict/lock; the SDKs retry it too
        return LLMUnavailable(f"{provider}: HTTP 409")
    if status in (401, 403):
        return LLMAuthError(f"{provider}: HTTP {status}")
    if status is not None and status >= 500:
        return LLMUnavailable(f"{provider}: HTTP {status}")
    if status is not None:
        return LLMBadRequest(f"{provider}: HTTP {status}")
    return LLMError(f"{provider}: unexpected {type(exc).__name__}")

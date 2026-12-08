import anthropic
import httpx
import openai
import pytest
from google.genai import errors as genai_errors

from src.llm.errors import (
    LLMAuthError,
    LLMRateLimited,
    LLMTimeout,
    LLMUnavailable,
    translate_error,
)

REQ = httpx.Request("POST", "https://llm.test/v1")


def _resp(code: int) -> httpx.Response:
    return httpx.Response(code, request=REQ)


@pytest.mark.parametrize(
    "exc, expected",
    [
        (
            anthropic.AuthenticationError("x", response=_resp(401), body=None),
            LLMAuthError,
        ),
        (anthropic.RateLimitError("x", response=_resp(429), body=None), LLMRateLimited),
        (anthropic.APITimeoutError(request=REQ), LLMTimeout),
        (
            openai.InternalServerError("x", response=_resp(500), body=None),
            LLMUnavailable,
        ),
        (openai.APIConnectionError(request=REQ), LLMUnavailable),
        (openai.APITimeoutError(request=REQ), LLMTimeout),
        (
            genai_errors.ClientError(429, {"error": {"message": "quota"}}),
            LLMRateLimited,
        ),
        (genai_errors.ClientError(403, {"error": {"message": "denied"}}), LLMAuthError),
        (
            genai_errors.ServerError(503, {"error": {"message": "overloaded"}}),
            LLMUnavailable,
        ),
        (httpx.HTTPStatusError("x", request=REQ, response=_resp(408)), LLMTimeout),
        (httpx.HTTPStatusError("x", request=REQ, response=_resp(409)), LLMUnavailable),
    ],
)
def test_translate_error(exc, expected):
    assert type(translate_error("test", exc)) is expected

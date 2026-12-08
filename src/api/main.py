"""
FastAPI application for Code Review Agents.
Provides REST API endpoints for code review functionality.

Only this layer turns exceptions into HTTP responses. Agents and the
orchestrator let errors propagate; here they are mapped to status codes with
safe, generic messages (never the provider's raw error text).
"""

import asyncio
import logging
import time
import uuid
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from src.agents.orchestrator import Orchestrator
from src.config import LLMProvider, settings
from src.llm.errors import LLMError, LLMNotConfigured, LLMRateLimited
from src.llm.gateway import LLMGateway, provider_config_error

logger = logging.getLogger("app")
PROBE_PATHS = {
    "/",
    "/health",
    "/ready",
}  # probes every 10 s would drown the useful lines


# Pydantic models for API
class CodeReviewRequest(BaseModel):
    """Request model for code review."""

    code: str = Field(
        ...,
        max_length=settings.max_code_length,
        description="Source code to review (limit: MAX_CODE_LENGTH)",
    )
    language: Optional[str] = Field(None, description="Programming language (optional)")
    parallel: bool = Field(True, description="Run reviews in parallel")
    provider: Optional[str] = Field(
        None, description="LLM provider override (ollama, claude, openai, gemini)"
    )

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "code": "def hello():\n    print('Hello World')",
                    "language": "python",
                    "parallel": True,
                }
            ]
        }
    }


class HealthResponse(BaseModel):
    """Health check response."""

    status: str
    version: str


class ReviewResponse(BaseModel):
    """Response model for code review."""

    status: str
    security_review: Optional[dict] = None
    style_review: Optional[dict] = None
    summary: Optional[dict] = None
    llm_provider: Optional[dict] = None
    error: Optional[str] = None


# Create FastAPI app
app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="AI-powered code review system using multiple specialized agents",
    docs_url="/docs",
    redoc_url="/redoc",
)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def access_log(request: Request, call_next):
    """One JSON access-log line per request, carrying a request ID. Metadata only."""
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
    started = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        response.headers["x-request-id"] = request_id
        return response
    finally:
        if request.url.path not in PROBE_PATHS:
            logger.info(
                "request",
                extra={
                    "request_id": request_id,
                    "method": request.method,
                    "path": request.url.path,
                    "status": status,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                },
            )


@app.get("/", response_model=HealthResponse)
@app.get("/health", response_model=HealthResponse)
async def health_check():
    """Liveness: the process is up. No config checks, no network I/O."""
    return HealthResponse(status="alive", version=settings.app_version)


@app.get("/ready")
async def readiness_check():
    """Readiness: config is valid enough to serve /review. Never calls the LLM."""
    problem = provider_config_error(settings.llm_provider)
    if problem:
        raise HTTPException(status_code=503, detail=problem)
    return {"status": "ready", "llm_provider": settings.llm_provider.value}


@app.post("/review", response_model=ReviewResponse)
async def review_code(request: CodeReviewRequest):
    """
    Submit code for review by AI agents.

    The code will be analyzed by:
    - Security Reviewer: Checks for vulnerabilities
    - Style Reviewer: Checks for best practices
    - Summarizer: Consolidates findings
    """
    try:
        # Create gateway with optional provider override
        llm_gateway = None
        if request.provider:
            try:
                provider = LLMProvider(request.provider.lower())
            except ValueError:
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid provider: {request.provider}. "
                    "Use 'ollama', 'claude', 'openai', or 'gemini'",
                )
            try:
                llm_gateway = LLMGateway(provider=provider)
            except LLMNotConfigured as e:
                raise HTTPException(
                    status_code=400, detail=str(e)
                )  # the client asked for it

        # If the DEFAULT provider is not configured, this raises LLMNotConfigured → 503
        orchestrator = Orchestrator(llm_gateway=llm_gateway)
        run = orchestrator.review_parallel if request.parallel else orchestrator.review
        # Hard cap for the whole review: cancels in-flight LLM calls when it expires
        async with asyncio.timeout(settings.review_deadline):
            result = await run(code=request.code, language=request.language)
        return ReviewResponse(**result)

    except HTTPException:
        raise
    except TimeoutError:  # raised by asyncio.timeout above
        logger.warning(
            "review_deadline_exceeded", extra={"deadline_s": settings.review_deadline}
        )
        raise HTTPException(
            status_code=504, detail="Review took too long and was stopped"
        )
    except LLMError as e:
        # str(e) is our own translated text ("gemini: HTTP 401"), never the provider's body
        logger.warning(
            "review_failed", extra={"error": type(e).__name__, "detail": str(e)}
        )
        headers = {"Retry-After": "30"} if isinstance(e, LLMRateLimited) else None
        raise HTTPException(
            status_code=e.http_status, detail=e.public_message, headers=headers
        )
    except Exception as e:
        # The traceback can carry raw exception text, so log it only when DEBUG=true
        logger.error(
            "review_failed_unexpected",
            extra={"error": type(e).__name__},
            exc_info=settings.debug,
        )
        raise HTTPException(
            status_code=500, detail="Internal error"
        )  # no str(e) to clients


@app.get("/providers")
async def list_providers():
    """List available LLM providers and their configuration. Never does network I/O."""
    models = {
        LLMProvider.OLLAMA: settings.ollama_model,
        LLMProvider.CLAUDE: settings.claude_model,
        LLMProvider.OPENAI: settings.openai_model,
        LLMProvider.GEMINI: settings.gemini_model,
    }
    available = {
        p.value: {"configured": provider_config_error(p) is None, "model": model}
        for p, model in models.items()
    }
    available[LLMProvider.OLLAMA.value]["base_url"] = settings.ollama_base_url
    return {
        "current_provider": (
            settings.llm_provider.value if settings.llm_provider else None
        ),
        "available_providers": available,
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000, log_config="src/logging.json")

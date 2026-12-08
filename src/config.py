"""
Configuration settings for Code Review Agents.
Supports both local (Ollama) and remote (Claude, OpenAI, Gemini) LLM providers.

In containers, configuration comes only from environment variables. The `.env`
file is a local development convenience and never enters the image.
"""

from enum import Enum
from typing import Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class LLMProvider(str, Enum):
    OLLAMA = "ollama"
    CLAUDE = "claude"
    OPENAI = "openai"
    GEMINI = "gemini"


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    # API Settings
    app_name: str = "Code Review Agents"
    app_version: str = "0.1.0"
    debug: bool = Field(default=False, alias="DEBUG")

    # LLM Provider Configuration: no default; must be set per environment (ConfigMap / values file)
    llm_provider: Optional[LLMProvider] = Field(default=None, alias="LLM_PROVIDER")

    @field_validator("llm_provider", mode="before")
    @classmethod
    def _empty_provider_is_unset(cls, value):
        # "LLM_PROVIDER=" (empty, e.g. a blank ConfigMap value) must mean "not set" (/ready 503).
        # Without this, pydantic rejects "" at import and the pod crash-loops instead.
        if isinstance(value, str) and not value.strip():
            return None
        return value

    # Ollama Configuration (opt-in; no default host: host.docker.internal does not exist in the cluster)
    ollama_base_url: str = Field(default="", alias="OLLAMA_BASE_URL")
    ollama_model: str = Field(default="qwen2.5-coder:7b", alias="OLLAMA_MODEL")

    # Claude Configuration (remote)
    claude_api_key: str = Field(default="", alias="CLAUDE_API_KEY")
    claude_model: str = Field(default="claude-sonnet-4-20250514", alias="CLAUDE_MODEL")

    # OpenAI Configuration (remote)
    openai_api_key: str = Field(default="", alias="OPENAI_API_KEY")
    openai_model: str = Field(default="gpt-4o-mini", alias="OPENAI_MODEL")

    # Gemini Configuration (remote)
    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    gemini_model: str = Field(default="gemini-2.5-flash", alias="GEMINI_MODEL")

    # Agent Settings
    max_code_length: int = Field(default=10000, alias="MAX_CODE_LENGTH")
    # Timeout for ONE LLM attempt, in seconds (retries come on top; see the latency budget)
    request_timeout: float = Field(default=45, alias="REQUEST_TIMEOUT")
    # Extra attempts after the first one, for retryable errors only (timeouts, 429, 5xx, connection)
    llm_max_retries: int = Field(default=2, ge=0, le=5, alias="LLM_MAX_RETRIES")
    # Hard cap on one whole /review, in seconds, whatever the mode and the retries.
    # Must stay below nginx's proxy_read_timeout (360 s).
    review_deadline: float = Field(default=300, gt=0, alias="REVIEW_DEADLINE")

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")


# Global settings instance
settings = Settings()

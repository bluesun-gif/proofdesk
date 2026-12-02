"""Application configuration loaded strictly from environment variables."""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ExtractionMode = Literal["rules_only", "gemini", "ollama", "openai_compatible"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "ProofDesk"
    app_version: str = "0.1.0"
    proofdesk_env: str = Field(default="development", alias="PROOFDESK_ENV")

    # Security
    api_key: str = Field(default="proofdesk-dev-key-change-me", alias="PROOFDESK_API_KEY")
    jwt_secret: str = Field(
        default="change-me-to-a-32-byte-random-secret",
        alias="PROOFDESK_JWT_SECRET",
    )
    jwt_algorithm: str = "HS256"
    cors_origins_raw: str = Field(
        default="http://localhost:3000,http://127.0.0.1:3000",
        alias="PROOFDESK_CORS_ORIGINS",
    )
    max_upload_mb: int = Field(default=50, alias="PROOFDESK_MAX_UPLOAD_MB")
    storage_dir: str = Field(default="./data/storage", alias="PROOFDESK_STORAGE_DIR")

    # Database & Broker
    database_url: str = Field(
        default="sqlite:///./data/proofdesk_dev.db",
        alias="DATABASE_URL",
    )
    redis_url: str = Field(default="redis://localhost:6379/0", alias="REDIS_URL")
    celery_broker_url: str = Field(default="redis://localhost:6379/0", alias="CELERY_BROKER_URL")
    celery_result_backend: str = Field(
        default="redis://localhost:6379/1",
        alias="CELERY_RESULT_BACKEND",
    )
    force_async_dispatch: bool = Field(default=False, alias="PROOFDESK_FORCE_ASYNC_DISPATCH")

    # Outgoing Webhooks (n8n / Make / Zapier / ERP automation)
    webhook_url: str = Field(default="", alias="PROOFDESK_WEBHOOK_URL")
    webhook_secret: str = Field(default="", alias="PROOFDESK_WEBHOOK_SECRET")
    webhook_timeout_seconds: float = Field(default=8.0, alias="PROOFDESK_WEBHOOK_TIMEOUT_SECONDS")
    webhook_max_attempts: int = Field(default=3, alias="PROOFDESK_WEBHOOK_MAX_ATTEMPTS")
    webhook_allow_private_urls: bool = Field(default=True, alias="PROOFDESK_WEBHOOK_ALLOW_PRIVATE_URLS")
    frontend_public_url: str = Field(default="http://localhost:3000", alias="PROOFDESK_FRONTEND_URL")

    # Optional pluggable LLM providers (zero keys => rules_only mode)
    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    gemini_model: str = Field(default="gemini-3.1-flash-lite", alias="GEMINI_MODEL")
    ollama_base_url: str = Field(default="", alias="OLLAMA_BASE_URL")
    ollama_model: str = Field(default="qwen2.5:7b", alias="OLLAMA_MODEL")
    openai_compat_base_url: str = Field(default="", alias="OPENAI_COMPAT_BASE_URL")
    openai_compat_api_key: str = Field(default="", alias="OPENAI_COMPAT_API_KEY")
    openai_compat_model: str = Field(default="", alias="OPENAI_COMPAT_MODEL")

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.cors_origins_raw.split(",") if o.strip()]

    @property
    def active_extraction_mode(self) -> ExtractionMode:
        if self.gemini_api_key.strip():
            return "gemini"
        if self.ollama_base_url.strip():
            return "ollama"
        if self.openai_compat_base_url.strip() and self.openai_compat_api_key.strip():
            return "openai_compatible"
        return "rules_only"

    @property
    def active_llm_model(self) -> str | None:
        mode = self.active_extraction_mode
        if mode == "gemini":
            return self.gemini_model
        if mode == "ollama":
            return self.ollama_model
        if mode == "openai_compatible":
            return self.openai_compat_model or "custom"
        return None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()

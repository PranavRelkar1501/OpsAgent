"""Typed configuration from OPSAGENT_* environment variables (and .env)."""

from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="OPSAGENT_", extra="ignore")

    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-flash-latest"

    # Live mode: the AegisScale API (read-only endpoints) and DocuMind search.
    aegis_url: str = "http://127.0.0.1:8000"
    aegis_api_key: SecretStr | None = None
    documind_url: str | None = "http://127.0.0.1:8002"

    # Where reports go. An *author* account: it can submit, not publish.
    cms_url: str = "http://127.0.0.1:8001"
    cms_email: str | None = None
    cms_password: SecretStr | None = None
    cms_space: str = "opsagent"

    max_steps: int = Field(default=6, ge=1, le=20)
    max_tool_calls: int = Field(default=10, ge=1, le=50)


@lru_cache
def get_settings() -> Settings:
    return Settings()

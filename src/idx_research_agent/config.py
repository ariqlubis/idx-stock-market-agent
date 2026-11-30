from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="IDX_AGENT_", env_file=".env", extra="ignore")

    app_name: str = "IDX Stock Market Research Agent"
    environment: Literal["development", "test", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["text", "json"] = "text"
    timezone: str = "Asia/Jakarta"  # for user-facing timestamps; stored times are UTC
    # Disclosure documents saved by hand, one folder per share code (data/ is not in Git).
    disclosure_dir: Path = Path("data/disclosures")

    # Any OpenAI-compatible chat-completions API. Default: OpenRouter's free tier, where
    # "openrouter/free" routes each request to a free model that supports tool calling.
    # For DeepSeek's own paid API: https://api.deepseek.com with model deepseek-flash.
    llm_base_url: str = "https://openrouter.ai/api/v1"
    llm_model: str = "openrouter/free"
    llm_api_key: SecretStr | None = None  # SecretStr keeps the key out of logs and reprs

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        ZoneInfo(value)  # raises ZoneInfoNotFoundError for unknown names
        return value

    @property
    def timezone_info(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

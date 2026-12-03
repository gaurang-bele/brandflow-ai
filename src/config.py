"""Application configuration and OpenRouter LLM client factory."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import re

from langchain_openai import ChatOpenAI
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
OUTPUTS_DIR = ROOT_DIR / "outputs"


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=ROOT_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # OpenRouter
    openrouter_api_key: str = Field(default="", alias="OPENROUTER_API_KEY")
    openrouter_model: str = Field(default="openai/gpt-4o-mini", alias="OPENROUTER_MODEL")
    openrouter_fallback_model: str = Field(
        default="anthropic/claude-3.5-haiku", alias="OPENROUTER_FALLBACK_MODEL"
    )
    openrouter_base_url: str = Field(
        default="https://openrouter.ai/api/v1", alias="OPENROUTER_BASE_URL"
    )

    # Google Sheets
    google_sheet_id: str = Field(default="", alias="GOOGLE_SHEET_ID")
    google_service_account_file: str = Field(
        default="service_account.json", alias="GOOGLE_SERVICE_ACCOUNT_FILE"
    )

    @field_validator("google_sheet_id", mode="before")
    @classmethod
    def _extract_sheet_id_from_url(cls, value: str) -> str:
        """Accept either a bare Sheet ID or a full Google Sheets URL."""
        raw = str(value or "").strip()
        match = re.search(r"/spreadsheets/d/([a-zA-Z0-9-_]+)", raw)
        return match.group(1) if match else raw

    # Pipeline tuning
    max_revisions: int = Field(default=2, alias="MAX_REVISIONS")
    min_brand_score: int = Field(default=7, alias="MIN_BRAND_SCORE")
    request_timeout_seconds: int = Field(default=45, alias="REQUEST_TIMEOUT_SECONDS")
    enable_live_url_scrape: bool = Field(default=True, alias="ENABLE_LIVE_URL_SCRAPE")

    @property
    def service_account_path(self) -> Path:
        path = Path(self.google_service_account_file)
        if not path.is_absolute():
            return ROOT_DIR / path
        return path


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()


def build_openrouter_llm(
    model_name: str | None = None,
    temperature: float = 0.7,
    settings: Settings | None = None,
) -> ChatOpenAI:
    """Create a ChatOpenAI instance configured for OpenRouter."""
    cfg = settings or get_settings()
    if not cfg.openrouter_api_key:
        raise ValueError(
            "OPENROUTER_API_KEY is not set. Add it to your .env file before running the LLM pipeline."
        )
    chosen_model = model_name or cfg.openrouter_model
    return ChatOpenAI(
        model=chosen_model,
        api_key=cfg.openrouter_api_key,
        base_url=cfg.openrouter_base_url,
        temperature=temperature,
        timeout=cfg.request_timeout_seconds,
        max_retries=2,
        default_headers={
            "HTTP-Referer": "https://github.com/gaurang-bele/brandflow-ai",
            "X-Title": "BrandFlow AI - boAt Content Pipeline",
        },
    )

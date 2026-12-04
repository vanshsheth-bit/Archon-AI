from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./archon.db"
    # When set, every API request must send a matching X-API-Key header.
    api_key: str | None = None

    # LiteLLM model string; point llm_api_base at a LiteLLM proxy to hot-swap models at runtime.
    finance_model: str = "groq/openai/gpt-oss-120b"
    marketing_model: str = "groq/openai/gpt-oss-120b"
    # Key for the provider in finance_model / marketing_model (a Groq key by default).
    llm_api_key: str | None = None
    llm_api_base: str | None = None

    approval_ttl_minutes: int = 30
    # Months of average expenses the affordability check keeps aside as a cash reserve.
    cash_reserve_months: int = 2

    pdf_dir: Path = Path("var/invoices")
    email_backend: Literal["outbox", "smtp", "gmail"] = "outbox"
    outbox_dir: Path = Path("var/outbox")
    marketing_outbox_dir: Path = Path("var/marketing_outbox")
    email_from: str = "accounts@example.com"
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    gmail_client_id: str | None = None
    gmail_client_secret: str | None = None
    gmail_refresh_token: str | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()

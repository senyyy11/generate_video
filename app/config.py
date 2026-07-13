from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

from app.paths import workspace_path


class Settings(BaseSettings):
    openrouter_api_key: str = ""
    openrouter_model: str = "x-ai/grok-4.5"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    alphasignal_from: str = "alphasignal"
    match_confidence_threshold: float = 0.72
    match_margin_threshold: float = 0.08
    database_path: Path = workspace_path("data", "app.db")
    qq_mail_address: str = ""
    qq_mail_app_password: str = ""
    qq_mail_imap_host: str = "imap.qq.com"
    qq_mail_imap_port: int = 993
    gmail_address: str = ""
    gmail_app_password: str = ""
    gmail_imap_host: str = "imap.gmail.com"
    gmail_imap_port: int = 993

    model_config = SettingsConfigDict(
        env_file=str(workspace_path("secrets", ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()

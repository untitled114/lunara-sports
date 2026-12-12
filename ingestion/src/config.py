"""Application configuration loaded from environment variables."""

from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Central configuration for the ingestion service.

    Values are read from environment variables (case-insensitive) and can be
    overridden via a `.env` file placed next to the running process.
    """

    # Postgres DSN the PostgresSink writes games/plays to - required.
    database_url: str

    # ESPN's site API. site.web.api.espn.com serves the same data as site.api.espn.com (2026-12-07: of
    # ten paths, eight answered identical bytes, two equal content).
    espn_base_url: str = "https://site.web.api.espn.com/apis/site/v2/sports/basketball/nba"
    espn_poll_interval_seconds: int = 5
    # ESPN's push service (see src/push): off, shadow (listens and measures, stores nothing), on.
    push_mode: Literal["off", "shadow", "on"] = "off"
    espn_date: str | None = None  # Override date: YYYYMMDD format, None = ESPN's current slate

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

"""Runtime configuration, read from FEEDHUB_* environment variables."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FEEDHUB_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://feedhub:feedhub@localhost:5435/feedhub"
    redis_url: str = "redis://localhost:6380/0"

    # note: the default only exists so local dev works out of the box; deployments must override it
    jwt_secret: str = Field(default="dev-insecure-change-me-0123456789abcdef", min_length=32)
    jwt_algorithm: str = "HS256"
    access_token_ttl_seconds: int = 60 * 60 * 24

    allow_registration: bool = True

    # note: off by default so users cannot make the fetcher probe the internal network
    allow_private_networks: bool = False

    fetch_timeout_seconds: float = 20.0
    fetch_max_bytes: int = 10 * 1024 * 1024
    fetch_user_agent: str = "feedhub/0.1 (+https://github.com/feedhub/feedhub)"

    poll_interval_seconds: int = 30 * 60
    min_poll_interval_seconds: int = 5 * 60
    max_backoff_seconds: int = 24 * 60 * 60
    max_errors_before_disable: int = 50

    worker_concurrency: int = 8
    scheduler_tick_seconds: float = 15.0
    scheduler_batch_size: int = 200

    entries_retention_days: int = 180


@lru_cache
def get_settings() -> Settings:
    return Settings()

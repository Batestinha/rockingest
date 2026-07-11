from __future__ import annotations

from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class WorkerConfig(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = Field(alias="DATABASE_URL")
    storage_dir: Path = Field(default=Path("./storage"), alias="STORAGE_DIR")
    poll_interval_seconds: float = Field(default=3.0, alias="WORKER_POLL_INTERVAL_SECONDS")
    run_once: bool = Field(default=False, alias="WORKER_RUN_ONCE")


def get_config() -> WorkerConfig:
    return WorkerConfig()


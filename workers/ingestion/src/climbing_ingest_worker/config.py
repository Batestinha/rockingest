from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class WorkerConfig(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = Field(alias="DATABASE_URL")
    storage_dir: Path = Field(default=Path("./storage"), alias="STORAGE_DIR")
    poll_interval_seconds: float = Field(default=3.0, alias="WORKER_POLL_INTERVAL_SECONDS")
    run_once: bool = Field(default=False, alias="WORKER_RUN_ONCE")
    api_base_url: str = Field(default="http://localhost:4100", alias="API_BASE_URL")
    llm_assist_mode: Literal["disabled", "selective", "all_pages"] = Field(
        default="disabled",
        alias="LLM_ASSIST_MODE",
    )
    llm_max_pages_per_run: int = Field(default=20, ge=0, alias="LLM_MAX_PAGES_PER_RUN")
    llm_min_deterministic_confidence: float = Field(
        default=0.72,
        ge=0,
        le=1,
        alias="LLM_MIN_DETERMINISTIC_CONFIDENCE",
    )
    llm_request_timeout_seconds: float = Field(default=120.0, gt=0, alias="LLM_REQUEST_TIMEOUT_SECONDS")
    llm_include_images: bool = Field(default=True, alias="LLM_INCLUDE_IMAGES")


def get_config() -> WorkerConfig:
    return WorkerConfig()

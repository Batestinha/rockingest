from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class WorkerConfig(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = Field(alias="DATABASE_URL")
    storage_dir: Path = Field(default=Path("./storage"), alias="STORAGE_DIR")
    poll_interval_seconds: float = Field(default=3.0, alias="WORKER_POLL_INTERVAL_SECONDS")
    run_once: bool = Field(default=False, alias="WORKER_RUN_ONCE")
    work_class: str = Field(default="background", alias="TOPOMARE_WORK_CLASS", pattern="^(foreground|background)$")
    work_quantum_seconds: int = Field(default=780, alias="TOPOMARE_WORK_QUANTUM_SECONDS", ge=30, le=3600)
    work_job: str = Field(default="all", alias="TOPOMARE_WORK_JOB",
        pattern="^(all|rockingest-ingestion|rockingest-preparation|rockingest-web-extraction|rockingest-evidence)$")


@dataclass(frozen=True)
class WorkerRuntimeSettings:
    automation_safe_mode_enabled: bool = False
    automation_safe_mode_reason: str | None = None
    automation_max_host_load_1m: float = 6.0
    automation_min_available_memory_mb: int = 1536
    codex_review_include_images: bool = True
    codex_review_min_candidate_confidence: float = 0.82
    rendered_table_extraction_enabled: bool = True
    rendered_table_max_rotations_per_page: int = 4
    rendered_table_sparse_text_line_threshold: int = 24


def resolve_worker_runtime_settings(values: Mapping[str, Any] | None = None) -> WorkerRuntimeSettings:
    settings = values or {}
    return WorkerRuntimeSettings(
        automation_safe_mode_enabled=_boolean(settings.get("automation.safeModeEnabled"), False),
        automation_safe_mode_reason=_optional_string(settings.get("automation.safeModeReason")),
        # Admission thresholds are release-owned host-protection bounds.
        automation_max_host_load_1m=6.0,
        automation_min_available_memory_mb=1536,
        codex_review_include_images=True,
        codex_review_min_candidate_confidence=0.82,
        rendered_table_extraction_enabled=_boolean(settings.get("worker.renderedTableExtractionEnabled"), True),
        rendered_table_max_rotations_per_page=max(
            1,
            min(4, int(_number(settings.get("worker.renderedTableMaxRotationsPerPage"), 4))),
        ),
        rendered_table_sparse_text_line_threshold=max(
            0,
            int(_number(settings.get("worker.renderedTableSparseTextLineThreshold"), 24)),
        ),
    )


def _number(value: Any, fallback: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed == parsed and parsed not in (float("inf"), float("-inf")) else fallback


def _optional_string(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _boolean(value: Any, fallback: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.lower() in {"1", "true", "yes", "on"}
    return fallback


def get_config() -> WorkerConfig:
    return WorkerConfig()

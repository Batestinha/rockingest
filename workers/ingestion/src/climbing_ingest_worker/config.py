from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Mapping

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _configured(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


class WorkerConfig(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = Field(alias="DATABASE_URL")
    storage_dir: Path = Field(default=Path("./storage"), alias="STORAGE_DIR")
    poll_interval_seconds: float = Field(default=3.0, alias="WORKER_POLL_INTERVAL_SECONDS")
    run_once: bool = Field(default=False, alias="WORKER_RUN_ONCE")
    api_base_url: str = Field(default="http://localhost:4100", alias="API_BASE_URL")


@dataclass(frozen=True)
class WorkerRuntimeSettings:
    automation_safe_mode_enabled: bool = False
    automation_safe_mode_reason: str | None = None
    automation_max_host_load_1m: float = 6.0
    automation_min_available_memory_mb: int = 1024
    llm_monthly_budget_eur: float = 25.0
    llm_daily_budget_eur: float = 5.0
    llm_assist_mode: Literal["disabled", "selective", "all_pages"] = "disabled"
    llm_max_pages_per_run: int = 20
    llm_max_tasks_per_run: int = 12
    llm_min_deterministic_confidence: float = 0.72
    llm_request_timeout_seconds: float = 120.0
    llm_include_images: bool = True
    llm_review_mode: Literal["disabled", "selective", "all_pages"] = "disabled"
    llm_review_max_pages_per_run: int = 10
    llm_review_include_images: bool = True
    llm_review_min_candidate_confidence: float = 0.82
    llm_review_min_finding_severity: Literal["low", "medium", "high"] = "medium"
    llm_max_spend_per_run_eur: float = 2.0
    llm_max_spend_per_document_eur: float = 1.5
    llm_max_spend_per_text_page_eur: float = 0.03
    llm_max_spend_per_image_page_eur: float = 0.10
    llm_estimated_text_task_cost_eur: float = 0.03
    llm_estimated_image_task_cost_eur: float = 0.10
    rendered_table_extraction_enabled: bool = True
    rendered_table_max_pages_per_run: int = 8
    rendered_table_max_rotations_per_page: int = 4
    rendered_table_sparse_text_line_threshold: int = 24


def resolve_worker_runtime_settings(values: Mapping[str, Any] | None = None) -> WorkerRuntimeSettings:
    settings = values or {}
    mode = _assist_mode(settings.get("worker.llmAssistMode"))
    has_api_key = any(_configured(settings.get(key)) for key in (
        "llm.openai.apiKey",
        "llm.gemini.apiKey",
        "llm.anthropic.apiKey",
    ))
    if has_api_key and mode is None:
        mode = "selective"
    review_setting = settings.get("worker.llmReviewMode")
    review_mode = _assist_mode(review_setting)
    if has_api_key and review_setting is None:
        review_mode = "selective"

    return WorkerRuntimeSettings(
        automation_safe_mode_enabled=_boolean(settings.get("automation.safeModeEnabled"), False),
        automation_safe_mode_reason=_optional_string(settings.get("automation.safeModeReason")),
        automation_max_host_load_1m=max(0, _number(settings.get("automation.maxHostLoad1m"), 6.0)),
        automation_min_available_memory_mb=max(0, int(_number(settings.get("automation.minAvailableMemoryMb"), 1024))),
        llm_monthly_budget_eur=max(0, _number(settings.get("llm.monthlyBudgetEur"), 25.0)),
        llm_daily_budget_eur=max(0, _number(settings.get("llm.dailyBudgetEur"), 5.0)),
        llm_assist_mode=mode or "disabled",
        llm_max_pages_per_run=max(0, int(_number(settings.get("worker.llmMaxPagesPerRun"), 20))),
        llm_max_tasks_per_run=max(0, int(_number(settings.get("worker.llmMaxTasksPerRun"), 12))),
        llm_min_deterministic_confidence=min(
            1,
            max(0, _number(settings.get("worker.llmMinDeterministicConfidence"), 0.72)),
        ),
        llm_request_timeout_seconds=max(1, _number(settings.get("worker.llmRequestTimeoutSeconds"), 120.0)),
        llm_include_images=_boolean(settings.get("worker.llmIncludeImages"), True),
        llm_review_mode=review_mode or "disabled",
        llm_review_max_pages_per_run=max(0, int(_number(settings.get("worker.llmReviewMaxPagesPerRun"), 10))),
        llm_review_include_images=_boolean(settings.get("worker.llmReviewIncludeImages"), True),
        llm_review_min_candidate_confidence=min(
            1,
            max(0, _number(settings.get("worker.llmReviewMinCandidateConfidence"), 0.82)),
        ),
        llm_review_min_finding_severity=_severity(settings.get("worker.llmReviewMinFindingSeverity"), "medium"),
        llm_max_spend_per_run_eur=max(0, _number(settings.get("worker.llmMaxSpendPerRunEur"), 2.0)),
        llm_max_spend_per_document_eur=max(0, _number(settings.get("worker.llmMaxSpendPerDocumentEur"), 1.5)),
        llm_max_spend_per_text_page_eur=max(0, _number(settings.get("worker.llmMaxSpendPerTextPageEur"), 0.03)),
        llm_max_spend_per_image_page_eur=max(0, _number(settings.get("worker.llmMaxSpendPerImagePageEur"), 0.10)),
        llm_estimated_text_task_cost_eur=max(0, _number(settings.get("worker.llmEstimatedTextTaskCostEur"), 0.03)),
        llm_estimated_image_task_cost_eur=max(0, _number(settings.get("worker.llmEstimatedImageTaskCostEur"), 0.10)),
        rendered_table_extraction_enabled=_boolean(settings.get("worker.renderedTableExtractionEnabled"), True),
        rendered_table_max_pages_per_run=max(0, int(_number(settings.get("worker.renderedTableMaxPagesPerRun"), 8))),
        rendered_table_max_rotations_per_page=max(1, min(4, int(_number(settings.get("worker.renderedTableMaxRotationsPerPage"), 4)))),
        rendered_table_sparse_text_line_threshold=max(0, int(_number(settings.get("worker.renderedTableSparseTextLineThreshold"), 24))),
    )


def _assist_mode(value: Any) -> Literal["disabled", "selective", "all_pages"] | None:
    if value in ("disabled", "selective", "all_pages"):
        return value
    return None


def _severity(value: Any, fallback: Literal["low", "medium", "high"]) -> Literal["low", "medium", "high"]:
    if value in ("low", "medium", "high"):
        return value
    return fallback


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

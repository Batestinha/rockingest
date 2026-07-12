from __future__ import annotations

from dataclasses import dataclass

from .config import WorkerRuntimeSettings


@dataclass(frozen=True)
class LlmSpendSnapshot:
    run_eur: float = 0.0
    document_eur: float = 0.0
    day_eur: float = 0.0
    month_eur: float = 0.0


@dataclass(frozen=True)
class LlmBudgetDecision:
    allowed: bool
    task: str
    estimated_cost_eur: float
    page_budget_eur: float
    projected_run_eur: float
    projected_document_eur: float
    projected_day_eur: float
    projected_month_eur: float
    reason: str | None = None


class LlmBudgetTracker:
    def __init__(self, settings: WorkerRuntimeSettings, snapshot: LlmSpendSnapshot):
        self.settings = settings
        self.run_eur = snapshot.run_eur
        self.document_eur = snapshot.document_eur
        self.day_eur = snapshot.day_eur
        self.month_eur = snapshot.month_eur
        self.page_eur_by_id: dict[str, float] = {}

    def set_page_spend(self, source_page_id: str, spend_eur: float) -> None:
        self.page_eur_by_id[source_page_id] = max(0.0, spend_eur)

    def estimated_task_cost(self, *, include_image: bool) -> float:
        return (
            self.settings.llm_estimated_image_task_cost_eur
            if include_image
            else self.settings.llm_estimated_text_task_cost_eur
        )

    def page_budget(self, *, include_image: bool) -> float:
        return (
            self.settings.llm_max_spend_per_image_page_eur
            if include_image
            else self.settings.llm_max_spend_per_text_page_eur
        )

    def check(self, *, source_page_id: str, task: str, include_image: bool) -> LlmBudgetDecision:
        cost = self.estimated_task_cost(include_image=include_image)
        page_budget = self.page_budget(include_image=include_image)
        page_eur = self.page_eur_by_id.get(source_page_id, 0.0)
        projected_page = page_eur + cost
        projected_run = self.run_eur + cost
        projected_document = self.document_eur + cost
        projected_day = self.day_eur + cost
        projected_month = self.month_eur + cost

        reason = first_budget_block_reason(
            projected_page_eur=projected_page,
            page_budget_eur=page_budget,
            projected_run_eur=projected_run,
            run_budget_eur=self.settings.llm_max_spend_per_run_eur,
            projected_document_eur=projected_document,
            document_budget_eur=self.settings.llm_max_spend_per_document_eur,
            projected_day_eur=projected_day,
            day_budget_eur=self.settings.llm_daily_budget_eur,
            projected_month_eur=projected_month,
            month_budget_eur=self.settings.llm_monthly_budget_eur,
        )
        return LlmBudgetDecision(
            allowed=reason is None,
            task=task,
            estimated_cost_eur=cost,
            page_budget_eur=page_budget,
            projected_run_eur=projected_run,
            projected_document_eur=projected_document,
            projected_day_eur=projected_day,
            projected_month_eur=projected_month,
            reason=reason,
        )

    def reserve(self, *, source_page_id: str, decision: LlmBudgetDecision) -> None:
        if not decision.allowed:
            return
        self.page_eur_by_id[source_page_id] = self.page_eur_by_id.get(source_page_id, 0.0) + decision.estimated_cost_eur
        self.run_eur = decision.projected_run_eur
        self.document_eur = decision.projected_document_eur
        self.day_eur = decision.projected_day_eur
        self.month_eur = decision.projected_month_eur


def first_budget_block_reason(
    *,
    projected_page_eur: float,
    page_budget_eur: float,
    projected_run_eur: float,
    run_budget_eur: float,
    projected_document_eur: float,
    document_budget_eur: float,
    projected_day_eur: float,
    day_budget_eur: float,
    projected_month_eur: float,
    month_budget_eur: float,
) -> str | None:
    checks = (
        ("worker.llmMaxSpendPerTextPageEur/worker.llmMaxSpendPerImagePageEur", projected_page_eur, page_budget_eur),
        ("worker.llmMaxSpendPerRunEur", projected_run_eur, run_budget_eur),
        ("worker.llmMaxSpendPerDocumentEur", projected_document_eur, document_budget_eur),
        ("llm.dailyBudgetEur", projected_day_eur, day_budget_eur),
        ("llm.monthlyBudgetEur", projected_month_eur, month_budget_eur),
    )
    for setting_key, projected, budget in checks:
        if projected > budget + 1e-9:
            return f"LLM budget blocked {setting_key}: projected {projected:.4f} EUR exceeds {budget:.4f} EUR"
    return None

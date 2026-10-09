"""The automatic reviewer returns evidence; the controller owns provenance.

Keep this strict boundary separate from the legacy manual import adapter. A
missing field, foreign fact or discarded OCR action is a failed model attempt,
never a replacement review that can unlock a source.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError


class ReviewResponseError(ValueError):
    error_code = "codex_invalid_output"

    def __init__(self, message: str, *, rule: str = "review_contract", field_path: str | None = None):
        super().__init__(message)
        self.rule = rule
        self.field_path = field_path


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


Severity = Literal["low", "medium", "high"]
Entity = Literal["area", "crag", "sector", "wall", "sport_route", "boulder_problem",
                 "multipitch_route", "pitch", "approach", "parking", "access_note",
                 "hazard_note", "topo_image"]


class Box(Closed):
    x: float
    y: float
    width: float
    height: float


class Column(Closed):
    columnIndex: int
    header: str
    rawValue: str


class Fact(Closed):
    entityType: Entity
    displayName: str
    sourceText: str
    sourceContextText: str | None
    grade: str | None
    sectorName: str | None
    areaName: str | None
    cragName: str | None
    description: str | None
    firstAscent: str | None
    safetyWarnings: list[str] | None
    sourceLabel: str | None
    classification: str | None
    sitStart: bool | None
    sourceNameState: str | None
    sourceBlankNameVerified: bool | None
    sourceSharedLabelVerified: bool | None
    sourceNonRouteAnnotationVerified: bool | None
    tableKey: str | None
    renderedTableRowIndex: int | None
    sourceColumns: list[Column] | None


class Value(Closed):
    expectedFact: Fact | None
    explanation: str | None


class Finding(Closed):
    severity: Severity
    findingType: Literal["missing_candidate", "normalization_error", "wrong_candidate",
                         "citation_error", "duplicate_candidate", "context_gap",
                         "low_confidence", "other"]
    entityType: Entity | None
    evidenceText: str
    currentValue: Value | None
    suggestedValue: Value | None
    reason: str


class Feedback(Closed):
    component: str
    problem: str
    suggestedRule: str
    evidenceText: str
    severity: Severity
    evidenceCount: int


class Cell(Closed):
    rowIndex: int
    columnIndex: int
    text: str
    disposition: Literal["transcribed", "blank", "uncertain"]
    boundingBox: Box


class Action(Closed):
    action: Literal["retain", "suppress", "retry_with_recipe", "select_hypothesis", "ai_transcription", "uncertain"]
    regionId: str
    cropSha256: str
    reason: str
    recipe: str | None
    hypothesisId: str | None
    text: str | None
    boundingBox: Box | None
    role: str | None
    tableCells: list[Cell] | None


class Label(Closed):
    text: str
    boundingBox: Box
    alternatives: list[str]


class Scale(Closed):
    min: float
    max: float
    direction: Literal["higher_is_more", "higher_is_less", "nominal"]


class Symbol(Closed):
    shape: str
    colours: list[str]
    label: str
    meaning: str
    category: str
    state: Literal["active", "inactive", "unknown"]
    unit: str | None
    scale: Scale | None
    truthValue: Literal["true", "false", "unknown"] | None


class Labels(Closed):
    labels: list[Label]


class Legend(Closed):
    symbols: list[Symbol]
    section: str | None


class Pictogram(Closed):
    criterion: str
    observedState: Literal["active", "inactive", "absent", "unknown"]
    shape: str
    colours: list[str]


class Rating(Closed):
    criterion: str
    filled: list[float]
    direction: Literal["higher_is_more", "higher_is_less", "nominal"]
    declaredScale: str


class Category(Closed):
    category: str
    value: float
    basis: Literal["explicit", "estimated"]
    uncertainty: float


class Chart(Closed):
    title: str
    scope: str
    horizontalAxis: str
    verticalAxis: str
    unit: str
    categories: list[Category]
    statedTotal: float | None
    gradeSystem: str | None


class Attribute(Closed):
    attribute: Literal["walking_duration", "aspect", "elevation", "rock", "landing", "facilities", "access", "hazard", "other"]
    value: str | float | bool | None
    unit: str | None
    startingPoint: str | None


class Reading(Closed):
    kind: Literal["topo_labels", "map_labels", "legend", "pictogram", "rating", "chart", "attribute"]
    regionId: str
    cropSha256: str
    boundingBox: Box
    sourceWording: str
    subjectName: str | None
    data: Labels | Legend | Pictogram | Rating | Chart | Attribute


class Audit(Closed):
    reviewedCandidateCount: int
    acceptedCandidateCount: int
    suspectCandidateCount: int
    rejectedCandidateCount: int


class Checklist(Closed):
    checkedEveryCandidate: bool
    checkedPageImage: bool
    checkedFalsePositiveRoutes: bool
    checkedWrongGrades: bool
    checkedMalformedOcr: bool
    checkedMissingRows: bool
    checkedPlaceholderRows: bool
    notes: list[str]


class Summary(Closed):
    overallAssessment: str


class AutomaticReview(Closed):
    summary: Summary
    findings: list[Finding]
    deterministicFeedback: list[Feedback]
    warnings: list[str]
    passRecommendation: Literal["pass", "pass_with_manual_review", "fail"]
    candidateAudit: Audit
    checklist: Checklist
    mustReviewCandidateIds: list[str]
    confidence: float | None
    ocrActions: list[Action]
    visualReadings: list[Reading]


def response_schema() -> dict:
    return AutomaticReview.model_json_schema()


def _without_nulls(value):
    if isinstance(value, dict):
        return {key: _without_nulls(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [_without_nulls(item) for item in value]
    return value


def validate_response(payload: object, context: dict) -> dict:
    try:
        response = AutomaticReview.model_validate(payload)
    except ValidationError as error:
        # Only field locations, never model text or credentials, enter diagnostics.
        location = ".".join(str(part) for part in error.errors()[0]["loc"])
        raise ReviewResponseError(f"Invalid review response field: {location}",
                                  rule=error.errors(include_input=False)[0]["type"],
                                  field_path=location) from error
    result = _without_nulls(response.model_dump())
    if not result["summary"]["overallAssessment"].strip():
        raise ReviewResponseError("summary.overallAssessment is empty")
    if result.get("confidence") is not None and not 0 <= result["confidence"] <= 1:
        raise ReviewResponseError("confidence must be between zero and one")
    if result["passRecommendation"] != "pass" and not result["findings"]:
        raise ReviewResponseError("A negative assessment needs an explicit source-bound finding")
    for finding in result["findings"]:
        if not finding["evidenceText"].strip() or not finding["reason"].strip():
            raise ReviewResponseError("A finding requires source evidence and a reason")
        key = "currentValue" if finding["findingType"] == "wrong_candidate" else "suggestedValue"
        if finding["findingType"] in {"missing_candidate", "wrong_candidate"} and not (finding.get(key) or {}).get("expectedFact"):
            raise ReviewResponseError(f"{finding['findingType']} needs {key}.expectedFact")
    count = context["deterministicCandidateCount"]
    audit = result["candidateAudit"]
    if any(value < 0 for value in audit.values()) or audit["reviewedCandidateCount"] != count:
        raise ReviewResponseError("candidateAudit must cover every selected candidate")
    if sum(audit[key] for key in ("acceptedCandidateCount", "suspectCandidateCount", "rejectedCandidateCount")) != count:
        raise ReviewResponseError("candidateAudit counts do not match the selected candidates")
    if not all(value for key, value in result["checklist"].items() if key != "notes"):
        raise ReviewResponseError("The review did not inspect every candidate and its page image")
    ids = {str(item["id"]) for item in context.get("deterministicCandidates", [])}
    if not set(result["mustReviewCandidateIds"]).issubset(ids):
        raise ReviewResponseError("mustReviewCandidateIds includes an unselected candidate")
    audit["deterministicCandidateCount"] = count
    return result

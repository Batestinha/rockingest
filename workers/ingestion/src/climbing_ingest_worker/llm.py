from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Literal
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .db import IngestionJob
from .parsers import PageArtifact
from .parser_version import DETERMINISTIC_PARSER_VERSION

StructuredTask = Literal[
    "extract_page_candidates",
    "classify_page_regions",
    "extract_route_candidates",
    "extract_access_and_hazards",
    "extract_approach_and_parking",
    "match_topo_labels",
]
LlmAssistMode = Literal["disabled", "selective", "all_pages"]
LlmReviewMode = Literal["disabled", "selective", "all_pages"]

TASK_ORDER: tuple[StructuredTask, ...] = (
    "extract_page_candidates",
    "extract_route_candidates",
    "match_topo_labels",
    "extract_access_and_hazards",
    "extract_approach_and_parking",
    "classify_page_regions",
)
MAX_CONSECUTIVE_LLM_PROVIDER_FAILURES = 3
CANDIDATE_ENTITY_TYPES = {
    "area",
    "crag",
    "sector",
    "wall",
    "sport_route",
    "boulder_problem",
    "multipitch_route",
    "pitch",
    "approach",
    "parking",
    "access_note",
    "hazard_note",
    "topo_image",
}

GRADE_TOKEN_RE = re.compile(
    r"\b(?:proj\.?|[1-9][abcABC](?:\+)?|[1-9]\+?|VIII|VII|VI|IV|V)\b",
    re.IGNORECASE,
)
NUMBERED_LABEL_RE = re.compile(r"^\s*(?:\d{1,3}|[A-Z])[\).:-]?\s+\S+", re.MULTILINE)
ACCESS_RE = re.compile(
    r"\b(?:access|acesso|closed|ban|banned|restricted|restrito|interdito|proibido|privado|privada|nesting)\b",
    re.IGNORECASE,
)
HAZARD_RE = re.compile(
    r"\b(?:hazard|rockfall|loose|danger|perigo|queda|desorientar|alerta|obstruid)\b",
    re.IGNORECASE,
)
APPROACH_RE = re.compile(
    r"\b(?:approach|aproxima|trilho|trilhos|trail|caminho|seguir|desde|direccao|direcao|estrada)\b",
    re.IGNORECASE,
)
PARKING_RE = re.compile(
    r"\b(?:parking|park at|trailhead|estacionar|estacionamento|parar o carro|parque)\b",
    re.IGNORECASE,
)
TOPO_RE = re.compile(r"\b(?:topo|croqui|sketch|line|route labels?|vias?)\b", re.IGNORECASE)
TABLE_HEADER_TERMS = ("nome", "grau", "cotacao", "proteccao", "protecao", "class", "descri", "sector", "setor")
REVERSED_COMMON_TERMS = (
    "blocos",
    "bloco",
    "sector",
    "setor",
    "nome",
    "grau",
    "acesso",
    "croqui",
    "vias",
    "descri",
    "class",
    "praia",
    "cavalo",
)
MAX_RUNTIME_REVIEW_TEXT_CHARS = 12000
MAX_RUNTIME_REVIEW_TABLES = 4
MAX_RUNTIME_REVIEW_TABLE_ROWS = 80
MAX_RUNTIME_REVIEW_ROW_TEXT_CHARS = 700


@dataclass(frozen=True)
class LlmTriageDecision:
    task: StructuredTask
    reasons: tuple[str, ...]
    include_image: bool = True


@dataclass(frozen=True)
class RuntimeReviewDecision:
    reasons: tuple[str, ...]
    include_image: bool = True


class StructuredExtractionClient:
    def __init__(self, api_base_url: str, timeout_seconds: float):
        self.api_base_url = api_base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    def extract(self, request_body: dict[str, Any]) -> dict[str, Any]:
        request = Request(
            f"{self.api_base_url}/api/internal/extraction/structured",
            data=json.dumps(request_body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                response_body = response.read().decode("utf-8")
        except HTTPError as error:
            body = error.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Structured extraction failed: {error.code} {error.reason}: {body}") from error
        except URLError as error:
            raise RuntimeError(f"Structured extraction service is unavailable: {error.reason}") from error

        parsed = json.loads(response_body)
        return validate_structured_extraction_result(parsed)


class RuntimeReviewClient:
    def __init__(self, api_base_url: str, timeout_seconds: float):
        self.api_base_url = api_base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    def review(self, request_body: dict[str, Any]) -> dict[str, Any]:
        request = Request(
            f"{self.api_base_url}/api/internal/extraction/runtime-review",
            data=json.dumps(request_body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                response_body = response.read().decode("utf-8")
        except HTTPError as error:
            body = error.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Runtime review failed: {error.code} {error.reason}: {body}") from error
        except URLError as error:
            raise RuntimeError(f"Runtime review service is unavailable: {error.reason}") from error

        parsed = json.loads(response_body)
        return validate_runtime_review_result(parsed)


def validate_structured_extraction_result(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("Structured extraction response was not a JSON object.")
    if not isinstance(value.get("provider"), str):
        raise ValueError("Structured extraction response is missing provider.")
    if not isinstance(value.get("promptVersion"), str):
        raise ValueError("Structured extraction response is missing promptVersion.")
    if not isinstance(value.get("candidates"), list):
        raise ValueError("Structured extraction response is missing candidates.")
    if not isinstance(value.get("warnings"), list):
        raise ValueError("Structured extraction response is missing warnings.")
    return value


def validate_runtime_review_result(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("Runtime review response was not a JSON object.")
    if not isinstance(value.get("provider"), str):
        raise ValueError("Runtime review response is missing provider.")
    if not isinstance(value.get("promptVersion"), str):
        raise ValueError("Runtime review response is missing promptVersion.")
    if not isinstance(value.get("summary"), dict):
        raise ValueError("Runtime review response is missing summary.")
    if not isinstance(value.get("findings"), list):
        raise ValueError("Runtime review response is missing findings.")
    if not isinstance(value.get("deterministicFeedback"), list):
        raise ValueError("Runtime review response is missing deterministicFeedback.")
    if not isinstance(value.get("warnings"), list):
        raise ValueError("Runtime review response is missing warnings.")
    return value


def _numeric(value: Any) -> float | None:
    return value if isinstance(value, int | float) and not isinstance(value, bool) else None


def _candidate_confidence(candidate: dict[str, Any]) -> float | None:
    return _numeric(candidate.get("confidence"))


def _truncate_text(value: Any, max_chars: int) -> str:
    text = value if isinstance(value, str) else ""
    if len(text) <= max_chars:
        return text
    return text[:max_chars].rstrip() + "\n[truncated]"


def _compact_cells_text(cells: Any) -> str:
    if not isinstance(cells, list):
        return ""
    values = [
        str(cell.get("text")).strip()
        for cell in cells
        if isinstance(cell, dict) and str(cell.get("text") or "").strip()
    ]
    return " | ".join(values)


def _compact_table_rows(rows: Any) -> list[dict[str, Any]]:
    if not isinstance(rows, list):
        return []
    compacted: list[dict[str, Any]] = []
    for row in rows[:MAX_RUNTIME_REVIEW_TABLE_ROWS]:
        if not isinstance(row, dict):
            continue
        text = row.get("text") if isinstance(row.get("text"), str) else _compact_cells_text(row.get("cells"))
        compacted.append(
            {
                "rowIndex": row.get("rowIndex"),
                "text": _truncate_text(text, MAX_RUNTIME_REVIEW_ROW_TEXT_CHARS),
                "boundingBox": row.get("boundingBox") if isinstance(row.get("boundingBox"), dict) else None,
                "domPath": row.get("domPath") if isinstance(row.get("domPath"), str) else None,
            }
        )
    return compacted


def compact_runtime_review_artifact(artifact: Any) -> dict[str, Any]:
    if not isinstance(artifact, dict):
        return {}

    compacted: dict[str, Any] = {}
    for key in ("confidence", "mode", "parser", "mediaType", "warnings"):
        if key in artifact:
            compacted[key] = artifact[key]

    source = artifact.get("source")
    if isinstance(source, dict):
        compacted["source"] = {
            key: source.get(key)
            for key in (
                "kind",
                "pageKey",
                "rootSourceUrl",
                "sourceUrl",
                "requestedUrl",
                "normalizedUrl",
                "finalUrl",
                "canonicalUrl",
                "sourceTitle",
                "capturedAt",
                "snapshotSha256",
                "contentSha256",
                "semanticSha256",
                "rawHtmlSha256",
                "normalizedHtmlSha256",
                "locale",
                "statusCode",
                "contentType",
                "captureRenderer",
            )
            if source.get(key) is not None
        }

    web_snapshot = artifact.get("webSnapshot")
    if isinstance(web_snapshot, dict):
        compacted["webSnapshot"] = {
            key: web_snapshot.get(key)
            for key in (
                "schemaVersion",
                "snapshotSha256",
                "pageKey",
                "pageIndex",
                "pageCount",
                "discoveryArtifactCount",
                "contentSegments",
                "hreflang",
                "nextLinks",
            )
            if web_snapshot.get(key) is not None
        }
        capture = web_snapshot.get("capture")
        if isinstance(capture, dict):
            compacted["webSnapshot"]["capture"] = {
                key: capture.get(key)
                for key in ("renderer", "discoveryMode", "followNext", "captureAssets")
                if capture.get(key) is not None
            }

    rendered = artifact.get("renderedTableExtraction")
    if isinstance(rendered, dict):
        compacted["renderedTableExtraction"] = {
            key: rendered.get(key)
            for key in (
                "attempted",
                "extractor",
                "extractorVersion",
                "selectedOrientationDegrees",
                "tableCount",
                "confidence",
            )
            if key in rendered
        }

    tables = artifact.get("tables")
    if isinstance(tables, list):
        compacted["tables"] = [
            {
                "kind": table.get("kind"),
                "tableKey": table.get("tableKey") or table.get("renderedTableKey"),
                "renderedTableKey": table.get("renderedTableKey"),
                "orientationDegrees": table.get("orientationDegrees"),
                "tableIndex": table.get("tableIndex"),
                "title": table.get("title"),
                "headers": table.get("headers") if isinstance(table.get("headers"), list) else [],
                "domPath": table.get("domPath") if isinstance(table.get("domPath"), str) else None,
                "boundingBox": table.get("boundingBox") if isinstance(table.get("boundingBox"), dict) else None,
                "warnings": table.get("warnings") if isinstance(table.get("warnings"), list) else [],
                "rows": _compact_table_rows(table.get("rows")),
            }
            for table in tables[:MAX_RUNTIME_REVIEW_TABLES]
            if isinstance(table, dict)
        ]

    return compacted


def llm_provider_circuit_reason(error_message: str, *, consecutive_failures: int) -> str | None:
    lowered = error_message.lower()
    if "insufficient_quota" in lowered or "current quota" in lowered or "billing" in lowered:
        return "LLM provider quota or billing limit reached"
    if "429" in lowered or "too many requests" in lowered or "rate_limit" in lowered or "rate limit" in lowered:
        return "LLM provider rate limit reached"
    if consecutive_failures >= MAX_CONSECUTIVE_LLM_PROVIDER_FAILURES:
        return f"LLM provider failed {consecutive_failures} consecutive times"
    return None


def _search_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text)
    ascii_text = "".join(character for character in normalized if not unicodedata.combining(character))
    return ascii_text.lower()


def _table_header_hit_count(text: str) -> int:
    searchable = _search_text(text)
    return sum(1 for term in TABLE_HEADER_TERMS if re.search(rf"\b{re.escape(term)}\b", searchable))


def _has_reversed_common_terms(text: str) -> bool:
    searchable = _search_text(text)
    hits = sum(1 for term in REVERSED_COMMON_TERMS if term[::-1] in searchable)
    return hits >= 2


def _add_decision(
    decisions: dict[StructuredTask, list[str]],
    task: StructuredTask,
    reason: str,
) -> None:
    reasons = decisions.setdefault(task, [])
    if reason not in reasons:
        reasons.append(reason)


def triage_page_for_llm(
    page: PageArtifact,
    deterministic_candidates: list[dict[str, Any]],
    *,
    mode: LlmAssistMode,
    min_deterministic_confidence: float,
    include_images: bool,
) -> list[LlmTriageDecision]:
    if mode == "disabled":
        return []

    text = page.text_content or ""
    has_image = bool(page.image_storage_path)
    page_confidence = _numeric(page.artifact.get("confidence")) if isinstance(page.artifact, dict) else None
    grade_token_count = len(GRADE_TOKEN_RE.findall(text))
    route_candidate_count = sum(
        1
        for candidate in deterministic_candidates
        if candidate.get("entity_type") in {"sport_route", "boulder_problem", "multipitch_route"}
    )
    low_candidate_count = sum(
        1
        for candidate in deterministic_candidates
        if (_candidate_confidence(candidate) or 1.0) < min_deterministic_confidence
    )
    line_count = len([line for line in text.splitlines() if line.strip()])
    numbered_label_count = len(NUMBERED_LABEL_RE.findall(text))
    reversed_text = has_image and _has_reversed_common_terms(text)
    table_header_hits = _table_header_hit_count(text)
    visual_table_without_routes = has_image and not route_candidate_count and (
        table_header_hits >= 2 or numbered_label_count >= 8
    )

    decisions: dict[StructuredTask, list[str]] = {}

    if mode == "all_pages":
        _add_decision(decisions, "extract_route_candidates", "LLM_ASSIST_MODE=all_pages")

    if page_confidence is not None and page_confidence < min_deterministic_confidence:
        _add_decision(decisions, "classify_page_regions", f"page artifact confidence {page_confidence:.2f} is low")
        if grade_token_count:
            _add_decision(decisions, "extract_route_candidates", "low-confidence page contains grade-like tokens")

    if grade_token_count and not route_candidate_count:
        _add_decision(decisions, "extract_route_candidates", "grade-like tokens produced no deterministic route candidates")
    elif grade_token_count >= route_candidate_count + 2 and grade_token_count >= 2:
        _add_decision(decisions, "extract_route_candidates", "more grade-like tokens than deterministic route candidates")

    if low_candidate_count:
        _add_decision(decisions, "extract_route_candidates", "deterministic extraction produced low-confidence route candidates")

    if reversed_text:
        _add_decision(decisions, "classify_page_regions", "page text appears reversed or rotated; use rendered page image")
        _add_decision(decisions, "extract_route_candidates", "page text appears reversed or rotated; use rendered page image")
        _add_decision(decisions, "match_topo_labels", "page text appears reversed or rotated; use rendered page image")

    if visual_table_without_routes:
        reason = "visual table or topo-like page produced no deterministic route candidates"
        _add_decision(decisions, "classify_page_regions", reason)
        _add_decision(decisions, "extract_route_candidates", reason)
        _add_decision(decisions, "match_topo_labels", reason)

    if ACCESS_RE.search(text) or HAZARD_RE.search(text):
        _add_decision(decisions, "extract_access_and_hazards", "page contains access or hazard language")

    if APPROACH_RE.search(text) or PARKING_RE.search(text):
        _add_decision(decisions, "extract_approach_and_parking", "page contains approach or parking language")

    sparse_topo_like_text = has_image and line_count <= 25 and numbered_label_count >= 3
    if TOPO_RE.search(text) or sparse_topo_like_text:
        _add_decision(decisions, "match_topo_labels", "page appears to contain topo labels or sparse numbered image annotations")

    if not decisions:
        return []

    covered_tasks = [task for task in TASK_ORDER if task != "extract_page_candidates" and task in decisions]
    combined_reasons: list[str] = []
    if covered_tasks:
        combined_reasons.append("combined extraction covers: " + ", ".join(covered_tasks))
    for task in covered_tasks:
        for reason in decisions[task]:
            if reason not in combined_reasons:
                combined_reasons.append(reason)

    return [
        LlmTriageDecision(
            task="extract_page_candidates",
            reasons=tuple(combined_reasons),
            include_image=include_images and has_image,
        )
    ]


def triage_page_for_runtime_review(
    page: PageArtifact,
    deterministic_candidates: list[dict[str, Any]],
    *,
    mode: LlmReviewMode,
    min_candidate_confidence: float,
    include_images: bool,
) -> RuntimeReviewDecision | None:
    if mode == "disabled":
        return None

    text = page.text_content or ""
    has_image = bool(page.image_storage_path)
    page_confidence = _numeric(page.artifact.get("confidence")) if isinstance(page.artifact, dict) else None
    grade_token_count = len(GRADE_TOKEN_RE.findall(text))
    route_candidate_count = sum(
        1
        for candidate in deterministic_candidates
        if candidate.get("entity_type") in {"sport_route", "boulder_problem", "multipitch_route"}
    )
    low_candidate_count = sum(
        1
        for candidate in deterministic_candidates
        if (_candidate_confidence(candidate) or 1.0) < min_candidate_confidence
    )
    line_count = len([line for line in text.splitlines() if line.strip()])
    warnings = page.artifact.get("warnings") if isinstance(page.artifact, dict) else None
    numbered_label_count = len(NUMBERED_LABEL_RE.findall(text))
    reversed_text = has_image and _has_reversed_common_terms(text)
    table_header_hits = _table_header_hit_count(text)
    visual_table_without_routes = has_image and not route_candidate_count and (
        table_header_hits >= 2 or numbered_label_count >= 8
    )

    reasons: list[str] = []
    if mode == "all_pages":
        reasons.append("worker.llmReviewMode=all_pages")

    if page_confidence is not None and page_confidence < min_candidate_confidence:
        reasons.append(f"page artifact confidence {page_confidence:.2f} is below review threshold")
    if low_candidate_count:
        reasons.append(f"{low_candidate_count} deterministic candidate(s) are below review confidence threshold")
    if grade_token_count and not route_candidate_count:
        reasons.append("grade-like tokens produced no deterministic route candidates")
    elif grade_token_count >= route_candidate_count + 2 and grade_token_count >= 2:
        reasons.append("more grade-like tokens than deterministic route candidates")
    if not deterministic_candidates and line_count >= 8:
        reasons.append("source page has dense text but no deterministic candidates")
    if isinstance(warnings, list) and warnings:
        reasons.append("page parser emitted warnings")
    if reversed_text:
        reasons.append("page text appears reversed or rotated; rendered image should drive extraction")
    if visual_table_without_routes:
        reasons.append("visual table or topo-like page produced no deterministic route candidates")

    if not reasons:
        return None
    return RuntimeReviewDecision(reasons=tuple(dict.fromkeys(reasons)), include_image=include_images and has_image)


def build_runtime_review_request(
    *,
    job: IngestionJob,
    page_id: str,
    page: PageArtifact,
    deterministic_candidates: list[dict[str, Any]],
    reasons: tuple[str, ...],
    include_image: bool,
) -> dict[str, Any]:
    candidate_summary = [
        {
            "id": candidate.get("id"),
            "entityType": candidate.get("entity_type"),
            "displayName": candidate.get("display_name"),
            "confidence": candidate.get("confidence"),
            "rawPayload": candidate.get("raw_payload"),
            "normalizedPayload": candidate.get("normalized_payload"),
            "sourceCitations": candidate.get("source_citations") or [],
        }
        for candidate in deterministic_candidates
    ]
    request: dict[str, Any] = {
        "schemaVersion": "runtime-review-v1",
        "deterministicParserVersion": DETERMINISTIC_PARSER_VERSION,
        "sourceDocumentId": job.source_document_id,
        "sourcePageId": page_id,
        "pageNumber": page.page_number,
        "text": _truncate_text(page.text_content or "", MAX_RUNTIME_REVIEW_TEXT_CHARS),
        "pageArtifact": compact_runtime_review_artifact(page.artifact),
        "deterministicCandidates": candidate_summary,
        "reviewReasons": list(reasons),
    }
    if include_image and page.image_storage_path:
        request["imageStoragePath"] = page.image_storage_path
    return request


def filter_runtime_review_result(result: dict[str, Any], *, min_severity: str) -> dict[str, Any]:
    severity_rank = {"low": 0, "medium": 1, "high": 2}
    minimum = severity_rank.get(min_severity, 1)
    filtered = dict(result)
    filtered["findings"] = [
        finding
        for finding in result.get("findings", [])
        if isinstance(finding, dict) and severity_rank.get(str(finding.get("severity")), -1) >= minimum
    ]
    filtered["deterministicFeedback"] = [
        item
        for item in result.get("deterministicFeedback", [])
        if isinstance(item, dict) and severity_rank.get(str(item.get("severity", "medium")), 1) >= minimum
    ]
    return filtered


def build_structured_extraction_request(
    *,
    job: IngestionJob,
    page_id: str,
    page: PageArtifact,
    task: StructuredTask,
    deterministic_candidates: list[dict[str, Any]],
    reasons: tuple[str, ...],
    include_image: bool,
) -> dict[str, Any]:
    candidate_summary = [
        {
            "entityType": candidate.get("entity_type"),
            "displayName": candidate.get("display_name"),
            "confidence": candidate.get("confidence"),
            "rawPayload": candidate.get("raw_payload"),
        }
        for candidate in deterministic_candidates[:12]
    ]
    parts = [
        f"Requested extraction task: {task}",
        "Triage reasons:\n" + "\n".join(f"- {reason}" for reason in reasons),
    ]
    if candidate_summary:
        parts.append("Deterministic candidates already found:\n" + json.dumps(candidate_summary, indent=2))
    parts.append("Page text:\n" + (page.text_content or "No page text was available."))

    request: dict[str, Any] = {
        "task": task,
        "schemaVersion": "candidate-payload-v1",
        "sourceDocumentId": job.source_document_id,
        "sourcePageId": page_id,
        "pageNumber": page.page_number,
        "text": "\n\n".join(parts),
    }
    if include_image and page.image_storage_path:
        request["imageStoragePath"] = page.image_storage_path
    return request


def field_value(payload: dict[str, Any], key: str) -> Any:
    field = payload.get(key)
    if isinstance(field, dict) and "value" in field:
        return field.get("value")
    return field


def candidate_display_name(payload: dict[str, Any]) -> str | None:
    for key in ("name", "title", "description", "note", "sourceLabel", "targetName"):
        value = field_value(payload, key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:120]
    return None


def _normalize_fingerprint_part(value: Any, *, max_length: int = 80) -> str:
    text = str(value or "").lower()
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"[^a-z0-9+ ./_-]+", "", text)
    return text.strip()[:max_length]


def candidate_fingerprint(
    *,
    entity_type: str,
    payload: dict[str, Any],
    display_name: str | None,
    page_number: int,
) -> str:
    primary = display_name or candidate_display_name(payload) or ""
    grade = field_value(payload, "grade")
    source_text = ""
    citations = collect_citations(payload)
    if citations:
        source_text = citations[0].get("sourceText") or ""
    return "|".join(
        [
            entity_type,
            str(page_number),
            _normalize_fingerprint_part(primary),
            _normalize_fingerprint_part(grade, max_length=24),
            _normalize_fingerprint_part(source_text, max_length=80),
        ]
    )


def collect_citations(value: Any, citations: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    if citations is None:
        citations = []
    if not isinstance(value, dict):
        return citations

    citation = value.get("citation")
    if isinstance(citation, dict):
        citations.append(citation)

    for child in value.values():
        if isinstance(child, list):
            for item in child:
                collect_citations(item, citations)
        elif isinstance(child, dict):
            collect_citations(child, citations)

    return citations


def _normalized_locator_text(value: Any) -> str:
    return " ".join(str(value or "").casefold().split())


def _web_source_locator(page: PageArtifact, source_text: Any) -> dict[str, Any] | None:
    artifact = page.artifact if isinstance(page.artifact, dict) else {}
    source = artifact.get("source") if isinstance(artifact.get("source"), dict) else {}
    if source.get("kind") != "web_snapshot":
        return None

    normalized_source_text = _normalized_locator_text(source_text)
    if normalized_source_text:
        text_blocks = artifact.get("textBlocks") if isinstance(artifact.get("textBlocks"), list) else []
        for block in text_blocks:
            if not isinstance(block, dict):
                continue
            normalized_block_text = _normalized_locator_text(block.get("text"))
            if not normalized_block_text or (
                normalized_source_text not in normalized_block_text
                and normalized_block_text not in normalized_source_text
            ):
                continue
            locator = {
                key: block[key]
                for key in ("kind", "blockKey", "domPath", "cssSelector", "xpath", "role", "elementId")
                if block.get(key) is not None
            }
            if locator:
                return locator

        tables = artifact.get("tables") if isinstance(artifact.get("tables"), list) else []
        for table in tables:
            if not isinstance(table, dict):
                continue
            rows = table.get("rows") if isinstance(table.get("rows"), list) else []
            for row_index, row in enumerate(rows):
                if not isinstance(row, dict):
                    continue
                normalized_row_text = _normalized_locator_text(row.get("text"))
                if not normalized_row_text or (
                    normalized_source_text not in normalized_row_text
                    and normalized_row_text not in normalized_source_text
                ):
                    continue
                return {
                    key: value
                    for key, value in {
                        "kind": table.get("kind") or "html_table",
                        "tableKey": table.get("tableKey") or table.get("renderedTableKey"),
                        "rowIndex": row.get("rowIndex", row_index),
                        "domPath": row.get("domPath") or table.get("domPath"),
                        "cssSelector": row.get("cssSelector") or table.get("cssSelector"),
                        "xpath": row.get("xpath") or table.get("xpath"),
                    }.items()
                    if value is not None
                }

        page_text = page.text_content or ""
        character_start = page_text.casefold().find(str(source_text or "").casefold())
        if character_start >= 0:
            return {
                "kind": "web_page_text",
                "pageKey": source.get("pageKey"),
                "characterStart": character_start,
                "characterEnd": character_start + len(str(source_text or "")),
            }

    source_url = source.get("sourceUrl") or source.get("finalUrl") or source.get("normalizedUrl") or source.get("canonicalUrl")
    locator = {
        "kind": "web_page",
        "pageKey": source.get("pageKey"),
        "sourceUrl": source_url,
    }
    return {key: value for key, value in locator.items() if value is not None}


def _enrich_page_citation(
    citation: dict[str, Any],
    *,
    job: IngestionJob,
    page_id: str,
    page: PageArtifact,
) -> dict[str, Any]:
    enriched = dict(citation)
    enriched.setdefault("sourceDocumentId", job.source_document_id)
    enriched.setdefault("sourcePageId", page_id)
    enriched.setdefault("pageNumber", page.page_number)
    artifact = page.artifact if isinstance(page.artifact, dict) else {}
    source = artifact.get("source") if isinstance(artifact.get("source"), dict) else {}
    source_url = source.get("sourceUrl") or source.get("finalUrl") or source.get("normalizedUrl") or source.get("canonicalUrl")
    if isinstance(source_url, str) and source_url.strip():
        enriched.setdefault("sourceUrl", source_url)
    for source_key, citation_key in (
        ("capturedAt", "capturedAt"),
        ("snapshotSha256", "snapshotSha256"),
        ("contentSha256", "contentSha256"),
        ("semanticSha256", "semanticSha256"),
    ):
        value = source.get(source_key)
        if isinstance(value, str) and value.strip():
            enriched.setdefault(citation_key, value)
    if not isinstance(enriched.get("sourceLocator"), dict):
        locator = _web_source_locator(page, enriched.get("sourceText"))
        if locator:
            enriched["sourceLocator"] = locator
    return enriched


def with_deterministic_provenance(candidate: dict[str, Any], page: PageArtifact) -> dict[str, Any]:
    payload = candidate.get("raw_payload") if isinstance(candidate.get("raw_payload"), dict) else {}
    entity_type = str(candidate.get("entity_type") or payload.get("entityType") or "unknown")
    display_name = candidate.get("display_name") if isinstance(candidate.get("display_name"), str) else None
    fingerprint = candidate_fingerprint(
        entity_type=entity_type,
        payload=payload,
        display_name=display_name,
        page_number=page.page_number,
    )
    enriched = dict(candidate)
    normalized_payload = dict(candidate.get("normalized_payload") or {})
    normalized_payload.setdefault("extractionSource", "deterministic")
    normalized_payload.setdefault("extractor", DETERMINISTIC_PARSER_VERSION)
    normalized_payload.setdefault("parserVersion", DETERMINISTIC_PARSER_VERSION)
    normalized_payload["candidateFingerprint"] = fingerprint
    enriched["normalized_payload"] = normalized_payload
    return enriched


def llm_candidate_to_row(
    *,
    job: IngestionJob,
    page_id: str,
    page: PageArtifact,
    result: dict[str, Any],
    candidate_payload: dict[str, Any],
    task: StructuredTask,
    reasons: tuple[str, ...],
) -> dict[str, Any]:
    entity_type = candidate_payload.get("entityType")
    if not isinstance(entity_type, str):
        raise ValueError("LLM candidate is missing entityType.")
    if entity_type not in CANDIDATE_ENTITY_TYPES:
        raise ValueError(f"LLM candidate entityType is not supported: {entity_type}")

    display_name = candidate_display_name(candidate_payload)
    citations = collect_citations(candidate_payload)
    if not citations:
        citations = [
            {
                "sourceDocumentId": job.source_document_id,
                "sourcePageId": page_id,
                "pageNumber": page.page_number,
                "sourceText": (page.text_content or "")[:500] or None,
                "confidence": result.get("confidence"),
            }
        ]
    citations = [
        _enrich_page_citation(citation, job=job, page_id=page_id, page=page)
        for citation in citations
        if isinstance(citation, dict)
    ]

    fingerprint = candidate_fingerprint(
        entity_type=entity_type,
        payload=candidate_payload,
        display_name=display_name,
        page_number=page.page_number,
    )
    warnings = [warning for warning in result.get("warnings", []) if isinstance(warning, str)]
    confidence = _numeric(result.get("confidence"))

    return {
        "entity_type": entity_type,
        "display_name": display_name,
        "raw_payload": candidate_payload,
        "normalized_payload": {
            "extractionSource": "llm_assisted",
            "provider": result.get("provider"),
            "model": result.get("model"),
            "promptVersion": result.get("promptVersion"),
            "task": task,
            "triageReasons": list(reasons),
            "warnings": warnings,
            "candidateFingerprint": fingerprint,
        },
        "source_citations": citations,
        "confidence": confidence,
        "candidate_fingerprint": fingerprint,
    }

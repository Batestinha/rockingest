from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Literal

from .db import IngestionJob
from .parser_version import DETERMINISTIC_PARSER_VERSION
from .parsers import PageArtifact

ReviewMode = Literal["disabled", "selective", "all_pages"]

GRADE_TOKEN_RE = re.compile(
    r"\b(?:proj\.?|[1-9][abcABC](?:\+)?|[1-9]\+?|VIII|VII|VI|IV|V)\b",
    re.IGNORECASE,
)
NUMBERED_LABEL_RE = re.compile(r"^\s*(?:\d{1,3}|[A-Z])[\).:-]?\s+\S+", re.MULTILINE)
TABLE_HEADER_TERMS = (
    "nome", "grau", "cotacao", "proteccao", "protecao", "class", "descri", "sector", "setor",
)
REVERSED_COMMON_TERMS = (
    "blocos", "bloco", "sector", "setor", "nome", "grau", "acesso", "croqui", "vias",
    "descri", "class", "praia", "cavalo",
)
MAX_RUNTIME_REVIEW_TEXT_CHARS = 12_000
MAX_RUNTIME_REVIEW_TABLES = 4
MAX_RUNTIME_REVIEW_TABLE_ROWS = 80
MAX_RUNTIME_REVIEW_ROW_TEXT_CHARS = 700


@dataclass(frozen=True)
class RuntimeReviewDecision:
    reasons: tuple[str, ...]
    include_image: bool = True


def validate_runtime_review_result(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("Runtime review response was not a JSON object.")
    for key, expected_type in (
        ("provider", str),
        ("promptVersion", str),
        ("summary", dict),
        ("findings", list),
        ("deterministicFeedback", list),
        ("warnings", list),
    ):
        if not isinstance(value.get(key), expected_type):
            raise ValueError(f"Runtime review response is missing {key}.")
    if "ocrActions" in value:
        from .ocr_regions import validate_action
        if not isinstance(value["ocrActions"], list) or len(value["ocrActions"]) > 256:
            raise ValueError("Runtime OCR actions exceed the region bound")
        value["ocrActions"] = [validate_action(action) for action in value["ocrActions"]]
    if "visualReadings" in value:
        from .visual_observations import validate_visual_reading
        if not isinstance(value["visualReadings"], list) or len(value["visualReadings"]) > 250:
            raise ValueError("Runtime visual readings exceed the source feature bound")
        value["visualReadings"] = [validate_visual_reading(reading) for reading in value["visualReadings"]]
    return value


def _numeric(value: Any) -> float | None:
    return value if isinstance(value, int | float) and not isinstance(value, bool) else None


def _candidate_confidence(candidate: dict[str, Any]) -> float | None:
    return _numeric(candidate.get("confidence"))


def _truncate_text(value: Any, max_chars: int) -> str:
    text = value if isinstance(value, str) else ""
    return text if len(text) <= max_chars else text[:max_chars].rstrip() + "\n[truncated]"


def _compact_cells_text(cells: Any) -> str:
    if not isinstance(cells, list):
        return ""
    return " | ".join(
        str(cell.get("text")).strip()
        for cell in cells
        if isinstance(cell, dict) and str(cell.get("text") or "").strip()
    )


def _compact_table_rows(rows: Any, *, full_coverage: bool = False) -> list[dict[str, Any]]:
    if not isinstance(rows, list):
        return []
    compacted: list[dict[str, Any]] = []
    for row in rows if full_coverage else rows[:MAX_RUNTIME_REVIEW_TABLE_ROWS]:
        if not isinstance(row, dict):
            continue
        text = row.get("text") if isinstance(row.get("text"), str) else _compact_cells_text(row.get("cells"))
        compacted.append(
            {
                "rowIndex": row.get("rowIndex"),
                "text": text if full_coverage else _truncate_text(text, MAX_RUNTIME_REVIEW_ROW_TEXT_CHARS),
                "cells": [
                    {"columnIndex": cell.get("columnIndex"), "text": cell.get("text") if full_coverage else _truncate_text(cell.get("text"), 500)}
                    for cell in (row.get("cells", []) if full_coverage else row.get("cells", [])[:32]) if isinstance(cell, dict)
                ] if isinstance(row.get("cells"), list) else [],
                "boundingBox": row.get("boundingBox") if isinstance(row.get("boundingBox"), dict) else None,
                "domPath": row.get("domPath") if isinstance(row.get("domPath"), str) else None,
            }
        )
    return compacted


def source_route_table_audit(artifact: Any, candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Deterministic hints for Codex; the agent must verify them against the source."""
    if not isinstance(artifact, dict) or (artifact.get("source") or {}).get("kind") != "web_snapshot":
        return None
    issues: list[dict[str, Any]] = []
    source_rows = 0
    route_types = {"sport_route", "boulder_problem", "multipitch_route"}
    table_candidate_ids: set[str] = set()
    source_url = str((artifact.get("source") or {}).get("sourceUrl") or "")
    sector_heading = ""
    if re.search(r"/(?:en/)?sectores/[^/?]+", source_url, re.IGNORECASE):
        sector_heading = next((str(block.get("text") or "").strip()
                               for block in (artifact.get("textBlocks") or [])
                               if isinstance(block, dict) and block.get("tag") == "h1"
                               and str(block.get("text") or "").strip()), "")
    routes_missing_sector_name = 0
    sector_name_samples: list[dict[str, Any]] = []
    for table in artifact.get("tables", []):
        if not isinstance(table, dict):
            continue
        headers = [str(value.get("text") or "") if isinstance(value, dict) else str(value)
                   for value in table.get("headers", [])]
        keys = [value.casefold().strip() for value in headers]
        name_indexes = [index for index, value in enumerate(keys) if value in {"name", "route name", "nome", "nome da via", "via"}]
        if len(name_indexes) != 1 or not any(value in {"grade", "grau", "difficulty", "dificuldade", "cotacao", "cotação"} for value in keys):
            continue
        table_key = table.get("tableKey") or table.get("renderedTableKey")
        if not isinstance(table_key, str):
            continue
        for row in table.get("rows", []):
            if not isinstance(row, dict) or not isinstance(row.get("cells"), list):
                continue
            cells = {cell.get("columnIndex"): str(cell.get("text") or "").strip()
                     for cell in row["cells"] if isinstance(cell, dict)}
            if any(cell.get("header") or cell.get("columnHeader") for cell in row["cells"] if isinstance(cell, dict)):
                continue
            name = cells.get(name_indexes[0], "")
            if not name:
                continue
            source_rows += 1
            row_index = row.get("rowIndex")
            matching = [candidate for candidate in candidates
                        if candidate.get("entity_type") in route_types
                        and isinstance(candidate.get("normalized_payload"), dict)
                        and candidate["normalized_payload"].get("tableKey") == table_key
                        and candidate["normalized_payload"].get("renderedTableRowIndex") == row_index]
            table_candidate_ids.update(str(candidate.get("id") or "") for candidate in matching)
            reasons = ["missing_route"] if not matching else ["duplicate_route"] if len(matching) != 1 else []
            if len(matching) == 1:
                candidate = matching[0]
                payload = candidate.get("raw_payload") or {}
                if sector_heading:
                    value = payload.get("sectorName") if isinstance(payload, dict) else None
                    actual_sector = str(value.get("value") or "") if isinstance(value, dict) else str(value or "")
                    if " ".join(actual_sector.casefold().split()) != " ".join(sector_heading.casefold().split()):
                        routes_missing_sector_name += 1
                        if len(sector_name_samples) < 8:
                            sector_name_samples.append({"tableKey": table_key, "rowIndex": row_index,
                                                        "name": name, "sourceText": _truncate_text(row.get("text"), 700),
                                                        "candidateId": str(candidate.get("id") or "")})
                context = payload.get("tableContext") or {}
                columns = context.get("sourceColumns") if isinstance(context, dict) else None
                expected = [{"columnIndex": index, "header": header, "rawValue": cells.get(index, "")}
                            for index, header in enumerate(headers)]
                if columns != expected:
                    reasons.append("source_columns_missing_or_changed")
                grade_index = next((index for index, key in enumerate(keys)
                                    if key in {"grade", "grau", "difficulty", "dificuldade", "cotacao", "cotação"}), None)
                if grade_index is not None and cells.get(grade_index):
                    grade = payload.get("grade") if isinstance(payload, dict) else None
                    actual_grade = str(grade.get("value") or "") if isinstance(grade, dict) else ""
                    raw_grade = str(grade.get("raw") or "") if isinstance(grade, dict) else ""
                    source_grade = cells[grade_index].casefold().strip()
                    variants = context.get("gradeVariants") if isinstance(context, dict) else []
                    if (source_grade not in {actual_grade.casefold().strip(), raw_grade.casefold().strip()}
                        and not any(source_grade == str(value.get("rawValue") or "").casefold().strip()
                                    for value in variants or [] if isinstance(value, dict))):
                        reasons.append("source_grade_changed")
                kind = " ".join(cells.get(index, "") for index, key in enumerate(keys)
                                if key in {"style", "estilo", "climbing style", "type", "tipo", "route type",
                                           "single/multipitch", "single/multipitch/boulder"})
                expected_kind = ("boulder_problem" if re.search(r"\b(?:boulder|bloco)\b", kind, re.I)
                                 else "multipitch_route" if re.search(r"\bmultipitch\b", kind, re.I)
                                 else "sport_route" if re.search(r"\b(?:single|sport|traditional|trad|adventure)\b", kind, re.I)
                                 else "boulder_problem" if re.search(r"/(?:en/)?boulder/?(?:[?#]|$)",
                                     str((artifact.get("source") or {}).get("sourceUrl") or ""), re.I) else None)
                if expected_kind and candidate.get("entity_type") != expected_kind:
                    reasons.append("source_route_kind_changed")
            for reason in reasons:
                issues.append({"tableKey": table_key, "rowIndex": row_index, "name": name,
                               "sourceText": _truncate_text(row.get("text"), 700),
                               "candidateIds": [str(candidate.get("id") or "") for candidate in matching], "reason": reason})
    unmatched = [candidate for candidate in candidates
                 if candidate.get("entity_type") in route_types
                 and str(candidate.get("id") or "") not in table_candidate_ids]
    unmatched_hints = []
    for candidate in unmatched[:100]:
        citations = candidate.get("source_citations") or []
        first_citation = citations[0] if isinstance(citations, list) and citations and isinstance(citations[0], dict) else {}
        unmatched_hints.append({"candidateId": str(candidate.get("id") or ""),
                                "displayName": str(candidate.get("display_name") or ""),
                                "entityType": candidate.get("entity_type"),
                                "sourceText": _truncate_text(first_citation.get("sourceText"), 500)})
    return {"sourceRouteRows": source_rows, "issueCount": len(issues), "issues": issues[:100],
            "issuesTruncated": len(issues) > 100,
            "pageSectorHeading": sector_heading or None,
            "routesMissingPageSectorName": routes_missing_sector_name,
            "sectorNameSamples": sector_name_samples,
            "unmatchedRouteCandidates": unmatched_hints,
            "unmatchedRouteCandidatesTruncated": len(unmatched) > 100}


def pdf_route_label_audit(artifact: Any, candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Point the reviewer at missing PDF labels; only the page image can settle them."""
    if not isinstance(artifact, dict) or (artifact.get("source") or {}).get("kind") == "web_snapshot":
        return None
    missing = []
    for candidate in candidates:
        if candidate.get("entity_type") not in {"boulder_problem", "sport_route", "multipitch_route"}:
            continue
        raw = candidate.get("raw_payload") or {}
        label = raw.get("sourceLabel") if isinstance(raw, dict) else None
        label_value = label.get("value") if isinstance(label, dict) else label
        if label_value is not None and str(label_value).strip():
            continue
        citations = candidate.get("source_citations") or []
        citation = citations[0] if citations and isinstance(citations[0], dict) else {}
        missing.append({"candidateId": str(candidate.get("id") or ""),
                        "displayName": str(candidate.get("display_name") or ""),
                        "sourceText": _truncate_text(citation.get("sourceText"), 700)})
    return {"candidatesMissingSourceLabel": missing[:25], "truncated": len(missing) > 25}


def compact_runtime_review_artifact(artifact: Any, *, full_coverage: bool = False) -> dict[str, Any]:
    if not isinstance(artifact, dict):
        return {}
    compacted: dict[str, Any] = {
        key: artifact[key]
        for key in ("confidence", "mode", "parser", "mediaType", "warnings")
        if key in artifact
    }
    if isinstance(artifact.get("ocrRegionSet"), dict):
        compacted["ocrRegionSet"] = artifact["ocrRegionSet"]
    if isinstance(artifact.get("nativeLayoutText"), str):
        compacted["nativeLayoutText"] = _truncate_text(artifact["nativeLayoutText"], 30000)
    source = artifact.get("source")
    if isinstance(source, dict):
        compacted["source"] = {
            key: source[key]
            for key in (
                "kind", "pageKey", "rootSourceUrl", "sourceUrl", "requestedUrl", "normalizedUrl",
                "finalUrl", "canonicalUrl", "sourceTitle", "capturedAt", "snapshotSha256",
                "contentSha256", "semanticSha256", "rawHtmlSha256", "normalizedHtmlSha256",
                "locale", "statusCode", "contentType", "captureRenderer",
            )
            if source.get(key) is not None
        }
    web_snapshot = artifact.get("webSnapshot")
    if isinstance(web_snapshot, dict):
        compacted["webSnapshot"] = {
            key: web_snapshot[key]
            for key in (
                "schemaVersion", "snapshotSha256", "pageKey", "pageIndex", "pageCount",
                "discoveryArtifactCount", "contentSegments", "hreflang", "nextLinks",
            )
            if web_snapshot.get(key) is not None
        }
        capture = web_snapshot.get("capture")
        if isinstance(capture, dict):
            compacted["webSnapshot"]["capture"] = {
                key: capture[key]
                for key in ("renderer", "discoveryMode", "followNext", "captureAssets")
                if capture.get(key) is not None
            }
    rendered = artifact.get("renderedTableExtraction")
    if isinstance(rendered, dict):
        compacted["renderedTableExtraction"] = {
            key: rendered[key]
            for key in (
                "attempted", "extractor", "extractorVersion", "selectedOrientationDegrees",
                "tableCount", "confidence",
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
                "rows": _compact_table_rows(table.get("rows"), full_coverage=full_coverage),
            }
            for table in (tables if full_coverage else tables[:MAX_RUNTIME_REVIEW_TABLES])
            if isinstance(table, dict)
        ]
    return compacted


def _search_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(character for character in normalized if not unicodedata.combining(character)).lower()


def _table_header_hit_count(text: str) -> int:
    searchable = _search_text(text)
    return sum(1 for term in TABLE_HEADER_TERMS if re.search(rf"\b{re.escape(term)}\b", searchable))


def _has_reversed_common_terms(text: str) -> bool:
    searchable = _search_text(text)
    return sum(1 for term in REVERSED_COMMON_TERMS if term[::-1] in searchable) >= 2


def triage_page_for_runtime_review(
    page: PageArtifact,
    deterministic_candidates: list[dict[str, Any]],
    *,
    mode: ReviewMode,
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
        1 for candidate in deterministic_candidates
        if candidate.get("entity_type") in {"sport_route", "boulder_problem", "multipitch_route"}
    )
    low_candidate_count = sum(
        1 for candidate in deterministic_candidates
        if (_candidate_confidence(candidate) or 1.0) < min_candidate_confidence
    )
    line_count = len([line for line in text.splitlines() if line.strip()])
    warnings = page.artifact.get("warnings") if isinstance(page.artifact, dict) else None
    numbered_label_count = len(NUMBERED_LABEL_RE.findall(text))
    reversed_text = has_image and _has_reversed_common_terms(text)
    visual_table_without_routes = has_image and not route_candidate_count and (
        _table_header_hit_count(text) >= 2 or numbered_label_count >= 8
    )

    reasons: list[str] = []
    if mode == "all_pages":
        reasons.append("all eligible pages require Codex review")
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
    return RuntimeReviewDecision(
        reasons=tuple(dict.fromkeys(reasons)),
        include_image=include_images and has_image,
    )


def build_runtime_review_request(
    *,
    job: IngestionJob,
    page_id: str,
    page: PageArtifact,
    deterministic_candidates: list[dict[str, Any]],
    reasons: tuple[str, ...],
    include_image: bool,
    full_coverage: bool = False,
) -> dict[str, Any]:
    request: dict[str, Any] = {
        "schemaVersion": "runtime-review-v1",
        "deterministicParserVersion": DETERMINISTIC_PARSER_VERSION,
        "sourceDocumentId": job.source_document_id,
        "sourcePageId": page_id,
        "pageNumber": page.page_number,
        "text": _truncate_text(page.text_content or "", MAX_RUNTIME_REVIEW_TEXT_CHARS),
        "pageArtifact": compact_runtime_review_artifact(page.artifact, full_coverage=full_coverage),
        "deterministicCandidates": [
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
        ],
        "reviewReasons": list(reasons),
    }
    audit = source_route_table_audit(page.artifact, deterministic_candidates)
    if audit is not None:
        request["sourceRouteTableAudit"] = audit
    label_audit = pdf_route_label_audit(page.artifact, deterministic_candidates)
    if label_audit is not None:
        request["sourcePdfRouteLabelAudit"] = label_audit
    if include_image and page.image_storage_path:
        request["imageStoragePath"] = page.image_storage_path
    return request


def filter_runtime_review_result(result: dict[str, Any], *, min_severity: str) -> dict[str, Any]:
    severity_rank = {"low": 0, "medium": 1, "high": 2}
    minimum = severity_rank.get(min_severity, 1)
    filtered = dict(result)
    filtered["findings"] = [
        finding for finding in result.get("findings", [])
        if isinstance(finding, dict) and severity_rank.get(str(finding.get("severity")), -1) >= minimum
    ]
    filtered["deterministicFeedback"] = [
        item for item in result.get("deterministicFeedback", [])
        if isinstance(item, dict) and severity_rank.get(str(item.get("severity", "medium")), 1) >= minimum
    ]
    return filtered


def field_value(payload: dict[str, Any], key: str) -> Any:
    field = payload.get(key)
    return field.get("value") if isinstance(field, dict) and "value" in field else field


def candidate_display_name(payload: dict[str, Any]) -> str | None:
    for key in ("name", "title", "description", "note", "sourceLabel", "targetName"):
        value = field_value(payload, key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:120]
    return None


def collect_citations(value: Any, citations: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    citations = [] if citations is None else citations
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


def _normalize_fingerprint_part(value: Any, *, max_length: int = 80) -> str:
    text = re.sub(r"\s+", " ", str(value or "").lower())
    return re.sub(r"[^a-z0-9+ ./_-]+", "", text).strip()[:max_length]


def candidate_fingerprint(
    *,
    entity_type: str,
    payload: dict[str, Any],
    display_name: str | None,
    page_number: int,
) -> str:
    citations = collect_citations(payload)
    source_text = citations[0].get("sourceText") if citations else ""
    base = "|".join(
        (
            entity_type,
            str(page_number),
            _normalize_fingerprint_part(display_name or candidate_display_name(payload) or ""),
            _normalize_fingerprint_part(field_value(payload, "grade"), max_length=24),
            _normalize_fingerprint_part(source_text, max_length=80),
        )
    )
    locator = citations[0].get("sourceLocator") if citations else None
    if isinstance(locator, dict):
        table_key = locator.get("tableKey")
        row_index = locator.get("rowIndex")
        if isinstance(table_key, str) and table_key and isinstance(row_index, int) and row_index >= 0:
            return f"{base}|table:{table_key}:{row_index}"
    return base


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

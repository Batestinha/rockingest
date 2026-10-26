from __future__ import annotations

import re
import unicodedata
from typing import Any

from .parser_types import IngestionJob, PageArtifact


ORDINAL_SPORT_GRADE_RE = r"[1-9][º°]\+?"
FRENCH_SPORT_GRADE_RE = rf"(?:proj\.?|[1-9][abc](?:\+)?(?:/[1-9]?[abc]?(?:\+)?)?\??|{ORDINAL_SPORT_GRADE_RE}|[1-9]\+?)"
FONT_GRADE_RE = rf"(?:proj\.?|[1-9][a-cA-C](?:\+)?(?:/[1-9]?[a-cA-C]?(?:\+)?)?\??|{ORDINAL_SPORT_GRADE_RE}|[1-9]\+?|(?:VIII|VII|VI|IV|V)\+?)"
HUECO_GRADE_RE = r"V(?:B|1[0-7]|[0-9])[+-]?"
AID_GRADE_RE = r"[AC][0-5][+-]?"
LENGTH_RE = r"(?P<length>\d+(?:[.,]\d+)?)\s*(?:m|meter|meters|metre|metres)\b"


def citation(job: IngestionJob, page: PageArtifact, source_text: str, confidence: float) -> dict[str, Any]:
    value: dict[str, Any] = {
        "sourceDocumentId": job.source_document_id,
        "pageNumber": page.page_number,
        "sourceText": source_text,
        "confidence": confidence,
    }
    if page.source_page_id:
        value["sourcePageId"] = page.source_page_id
    _apply_citation_visual_provenance(page, value, source_text)
    return value


def _normalize_note_display_name(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().rstrip(".")


def _normalize_provenance_match_text(value: str) -> str:
    return _normalize_note_display_name(value).casefold()


def _matching_text_block_provenance(page: PageArtifact, source_text: str) -> dict[str, Any] | None:
    artifact = page.artifact if isinstance(page.artifact, dict) else {}
    text_blocks = artifact.get("textBlocks") if isinstance(artifact.get("textBlocks"), list) else []
    normalized_source = _normalize_provenance_match_text(source_text)
    if not normalized_source:
        return None

    best_match: tuple[tuple[int, int, int], dict[str, Any], str] | None = None
    for block in text_blocks:
        if not isinstance(block, dict):
            continue
        block_text = str(block.get("text") or "")
        normalized_block = _normalize_provenance_match_text(block_text)
        if not normalized_block:
            continue
        if normalized_block == normalized_source:
            score = (3, 0, len(normalized_block))
        elif normalized_source in normalized_block:
            score = (2, -abs(len(normalized_block) - len(normalized_source)), len(normalized_block))
        elif normalized_block in normalized_source:
            score = (1, len(normalized_block), -abs(len(normalized_block) - len(normalized_source)))
        else:
            continue
        if best_match is None or score > best_match[0]:
            best_match = (score, block, block_text)

    if best_match is None:
        return None

    _score, block, block_text = best_match
    provenance: dict[str, Any] = {}
    for source_key, output_key in [
        ("kind", "kind"),
        ("blockKey", "blockKey"),
        ("label", "label"),
        ("doclingType", "doclingType"),
        ("selfRef", "selfRef"),
        ("domPath", "domPath"),
        ("normalizedHtmlDomPath", "normalizedHtmlDomPath"),
        ("normalizedHtmlSha256", "normalizedHtmlSha256"),
        ("normalizedHtmlStoragePath", "normalizedHtmlStoragePath"),
        ("derivedFrom", "derivedFrom"),
        ("sectionKey", "sectionKey"),
        ("sectionHeading", "sectionHeading"),
        ("cssSelector", "cssSelector"),
        ("xpath", "xpath"),
        ("role", "role"),
        ("elementId", "elementId"),
        ("boundingBox", "boundingBox"),
        ("confidence", "confidence"),
    ]:
        value = block.get(source_key)
        if value is not None:
            provenance[output_key] = value

    source_start = block_text.casefold().find(source_text.casefold())
    if source_start >= 0:
        provenance["textStartCharacter"] = source_start
        provenance["textEndCharacter"] = source_start + len(source_text)
    return provenance or None


def _apply_citation_visual_provenance(page: PageArtifact, citation_value: dict[str, Any], source_text: str) -> None:
    citation_value.setdefault("pageWidth", page.width)
    citation_value.setdefault("pageHeight", page.height)
    if page.image_storage_path:
        citation_value.setdefault("imageStoragePath", page.image_storage_path)

    source_page_id = page.source_page_id or getattr(page, "sourcePageId", None)
    if source_page_id:
        citation_value.setdefault("sourcePageId", source_page_id)

    artifact = page.artifact if isinstance(page.artifact, dict) else {}
    source = artifact.get("source") if isinstance(artifact.get("source"), dict) else {}
    source_url = source.get("sourceUrl") or source.get("finalUrl") or source.get("normalizedUrl") or source.get("canonicalUrl")
    if isinstance(source_url, str) and source_url.strip():
        citation_value.setdefault("sourceUrl", source_url)
    for source_key, citation_key in (
        ("capturedAt", "capturedAt"),
        ("snapshotSha256", "snapshotSha256"),
        ("contentSha256", "contentSha256"),
        ("semanticSha256", "semanticSha256"),
    ):
        value = source.get(source_key)
        if isinstance(value, str) and value.strip():
            citation_value.setdefault(citation_key, value)

    text_block = _matching_text_block_provenance(page, source_text)
    if text_block:
        citation_value.setdefault("textBlock", text_block)
        if isinstance(text_block.get("boundingBox"), dict):
            citation_value.setdefault("boundingBox", text_block["boundingBox"])
        locator = {
            key: text_block[key]
            for key in (
                "kind",
                "blockKey",
                "domPath",
                "normalizedHtmlDomPath",
                "normalizedHtmlSha256",
                "normalizedHtmlStoragePath",
                "textStartCharacter",
                "textEndCharacter",
                "sectionKey",
                "sectionHeading",
                "cssSelector",
                "xpath",
                "role",
                "elementId",
            )
            if text_block.get(key) is not None
        }
        if locator:
            citation_value.setdefault("sourceLocator", locator)
    if source.get("kind") == "web_snapshot" and not isinstance(citation_value.get("sourceLocator"), dict):
        page_locator = {
            key: value
            for key, value in {
                "kind": "web_page",
                "pageKey": source.get("pageKey"),
                "sourceUrl": source_url,
            }.items()
            if value is not None
        }
        if page_locator:
            citation_value["sourceLocator"] = page_locator


def _apply_payload_citation_visual_provenance(page: PageArtifact, value: Any) -> None:
    if isinstance(value, dict):
        citation_value = value.get("citation")
        if isinstance(citation_value, dict) and isinstance(citation_value.get("sourceText"), str):
            _apply_citation_visual_provenance(page, citation_value, citation_value["sourceText"])
        for child in value.values():
            _apply_payload_citation_visual_provenance(page, child)
    elif isinstance(value, list):
        for child in value:
            _apply_payload_citation_visual_provenance(page, child)


def _apply_note_candidate_provenance(job: IngestionJob, page: PageArtifact, candidate: dict[str, Any]) -> None:
    if candidate.get("entity_type") != "access_note":
        return

    display_name = candidate.get("display_name")
    if isinstance(display_name, str):
        normalized_display_name = _normalize_note_display_name(display_name)
        if normalized_display_name:
            candidate["display_name"] = normalized_display_name
            candidate["dedupe_key"] = candidate_key("access_note", normalized_display_name, page.page_number)

    source_citations = candidate.get("source_citations")
    if not isinstance(source_citations, list):
        source_citations = []
        candidate["source_citations"] = source_citations

    confidence = candidate.get("confidence")
    citation_confidence = float(confidence) if isinstance(confidence, (int, float)) else 0.7
    existing_source_texts = {
        citation_value.get("sourceText")
        for citation_value in source_citations
        if isinstance(citation_value, dict) and isinstance(citation_value.get("sourceText"), str)
    }
    source_texts = _citation_source_texts(candidate.get("raw_payload"))
    if isinstance(display_name, str):
        source_texts.append(display_name)

    for source_text in source_texts:
        if source_text and source_text not in existing_source_texts:
            source_citations.append(citation(job, page, source_text, citation_confidence))
            existing_source_texts.add(source_text)

    for citation_value in source_citations:
        if isinstance(citation_value, dict) and isinstance(citation_value.get("sourceText"), str):
            _apply_citation_visual_provenance(page, citation_value, citation_value["sourceText"])
    _apply_payload_citation_visual_provenance(page, candidate.get("raw_payload"))


def field(job: IngestionJob, page: PageArtifact, value: Any, source_text: str, confidence: float, raw: Any | None = None) -> dict[str, Any]:
    return {
        "raw": raw if raw is not None else value,
        "value": value,
        "citation": citation(job, page, source_text, confidence),
        "confidence": confidence,
    }


def normalize_length(raw: str | None) -> float | None:
    if raw is None:
        return None
    try:
        return round(float(raw.replace(",", ".")), 2)
    except ValueError:
        return None


def candidate_key(entity_type: str, name: str, page_number: int) -> str:
    return f"{entity_type}:{page_number}:{name.lower().strip()}"


ROUTE_PROSE_RE = re.compile(
    r"^\s*(?:material|dificuldade|difficulty|gps|rock climbing guides|class\.|nome\s+grau)\b|"
    r"\b(?:caminhad(?:a|adura)?|acesso|estrada|trilho|trilhos|parar o carro|cerca\s*de\s*\d+|cercade\s*\d+|minutos?)\b",
    re.IGNORECASE,
)

ROUTE_TABLE_LINE_RE = re.compile(
    rf"^\s*\d{{1,3}}\s+.+\b(?:CS\s+)?(?:proj\.?|[1-9][abc](?:\+)?|[1-9]\+|VIII|VII|VI|IV|V)\b",
    re.IGNORECASE,
)

ROUTE_SAFETY_WARNING_RE = re.compile(r"\bEXPO\b!?", re.IGNORECASE)


def has_letters(value: str, minimum: int = 3) -> bool:
    return len(re.findall(r"[^\W\d_]", value, re.UNICODE)) >= minimum


def is_obscured_route_name(value: str) -> bool:
    return bool(re.fullmatch(r"[\s?*∗./$%\"'_-]+", value) or re.fullmatch(r"\?+\s*\((?:trav\.?|traverse|travessia)\)",value,re.IGNORECASE))


def is_unknown_route_name_marker(value: str) -> bool:
    return bool(re.fullmatch(r"\?+", value.strip()))


def normalize_route_name_text(value: str) -> str:
    # PDF font ligatures are presentation glyphs. Expand only these explicit
    # Latin ligatures; retain accents, punctuation and other source symbols.
    value = value.translate(str.maketrans({"ﬀ":"ff", "ﬁ":"fi", "ﬂ":"fl", "ﬃ":"ffi", "ﬄ":"ffl", "ﬅ":"st", "ﬆ":"st"}))
    return re.sub(r"(?<=[^\W\d_])(?=\d+(?:º)?L\.?$)", " ", value, flags=re.IGNORECASE)


def normalize_grade(raw: str, *, boulder: bool) -> str:
    cleaned = raw.strip().replace(" ", "")
    # Preserve printed spacing for a separated Roman-grade modifier.
    if not boulder and re.fullmatch(
        r"(?:XII|XI|X|IX|VIII|VII|VI|IV|V|III|II|I)[ \t]+[+-]", raw.strip(), re.IGNORECASE
    ):
        return raw.strip().upper()
    ordinal_match = re.fullmatch(r"(?P<number>[1-9])[º°](?P<plus>\+?)", cleaned)
    if ordinal_match:
        cleaned = f"{ordinal_match.group('number')}{ordinal_match.group('plus')}"
    return cleaned.upper() if boulder or re.fullmatch(AID_GRADE_RE, cleaned, re.IGNORECASE) else cleaned.lower()


def is_project_grade(raw: str) -> bool:
    return bool(re.fullmatch(r"proj\.?", raw.strip(), re.IGNORECASE))


def is_unknown_grade_marker(raw: str) -> bool:
    return bool(re.fullmatch(r"\?+", raw.strip()))


def page_has_boulder_context(text: str) -> bool:
    lowered = text.lower()
    return any(keyword in lowered for keyword in ["bloco", "blocos", "boulder", "bloc", "sit start", "assis"]) or bool(re.search(r"\bcs\b", lowered))


def _table_cell_text(cell: Any) -> str:
    if not isinstance(cell, dict):
        return ""
    return re.sub(r"\s+", " ", str(cell.get("text") or "").replace("\n", " ")).strip()


def _table_row_text(row: dict[str, Any]) -> str:
    text = str(row.get("text") or "").strip()
    if text:
        return re.sub(r"\s+", " ", text)
    cells = row.get("cells") if isinstance(row.get("cells"), list) else []
    return " ".join(text for text in (_table_cell_text(cell) for cell in cells) if text)


def _table_row_full_text(row: dict[str, Any]) -> str:
    row_text = _table_row_text(row)
    cells = row.get("cells") if isinstance(row.get("cells"), list) else []
    cell_text = re.sub(
        r"\s+",
        " ",
        " ".join(text for text in (_table_cell_text(cell) for cell in cells) if text),
    ).strip()
    if not cell_text:
        return row_text
    if not row_text or row_text in cell_text:
        return cell_text
    return re.sub(r"\s+", " ", f"{row_text} {cell_text}").strip()


def _table_row_values(row: dict[str, Any]) -> list[str]:
    cells = row.get("cells") if isinstance(row.get("cells"), list) else []
    values = [_table_cell_text(cell) for cell in cells]
    return values if any(values) else [_table_row_text(row)]


def _is_table_header(values: list[str]) -> bool:
    text = " ".join(values).lower()
    return bool(re.search(r"\b(?:n[.ºo]*|nome|name|grau|grade|cotação|cotacao|class)\b", text)) and not GRADE_TOKEN_IN_TEXT_RE.search(text)


GRADE_TOKEN_IN_TEXT_RE = re.compile(rf"(?<!\w)(?:{FONT_GRADE_RE}|{HUECO_GRADE_RE})(?!\w)", re.IGNORECASE)


def _normalize_table_label(value: str) -> str | None:
    cleaned = value.replace("None", " ").strip()
    match = re.match(r"\s*(?P<label>\d{1,3}|[A-Z])[\).:-]?(?:\s|$)", cleaned)
    if not match:
        return None
    label = match.group("label")
    tail = cleaned[match.end():].strip()
    if re.fullmatch(r"[IVX]+", label, re.IGNORECASE) and (
        not tail or re.fullmatch(r"[*∗\s.,;:()/-]+", tail)
    ):
        return None
    return label


def _is_project_placeholder_route_name(value: str) -> bool:
    return bool(re.fullmatch(r"proj\.?", value.strip(), re.IGNORECASE))


def _ocr_font_grade_letter(value: str) -> str | None:
    if value == "a":
        return "a"
    if value in {"b", "o"}:
        return "b"
    if value in {"c", "e"}:
        return "c"
    return None


def _normalize_ocr_grade_token(value: str) -> str | None:
    token = value.strip(" ,;:()[]{}*")
    token = re.sub(r"\bCS\b", "", token, flags=re.IGNORECASE).strip(" ,;:()[]{}*")
    token = token.replace("∗", "*")
    token = re.sub(r"(?i)^pro[).]?$", "Proj.", token)
    token = re.sub(r"(?i)^projs?\.?$", "Proj.", token)
    token = re.sub(r"(?i)^proj$", "Proj.", token)
    token = re.sub(r"(?i)cs$", "", token).strip(" ,;:()[]{}*")
    if re.fullmatch(r"v{2}", token, re.IGNORECASE):
        return "V"
    ordinal_match = re.fullmatch(r"(?P<number>[1-9])[º°](?P<plus>\+?)", token)
    if ordinal_match:
        return f"{ordinal_match.group('number')}{ordinal_match.group('plus')}"
    percent_match = re.fullmatch(r"(?P<number>[1-9])%", token)
    if percent_match:
        return f"{percent_match.group('number')}b"
    if re.fullmatch(HUECO_GRADE_RE, token, re.IGNORECASE):
        return token.upper()
    if re.fullmatch(FONT_GRADE_RE, token, re.IGNORECASE):
        return token

    compact = token.lower().replace(" ", "").replace("ç", "c")
    compact = compact.replace("(", "").replace(")", "")
    source_font_glyph = compact.replace("l", "1")
    if source_font_glyph in {"$1", "$1%"}:
        return "6a+" if source_font_glyph.endswith("%") else "6a"
    if source_font_glyph in {"/1", "/1%", "a1", "a%"}:
        return "7a+" if source_font_glyph.endswith("%") else "7a"
    if compact == "tv":
        return "V"
    if "/" in compact:
        parts = compact.split("/")
        normalized_parts = [_normalize_ocr_grade_token(part) for part in parts]
        if normalized_parts and all(normalized_parts):
            return "/".join(normalized_parts)
    prefixed_match = re.fullmatch(r"7t(?P<letter>[aocbe])(?P<plus>\+?)", compact)
    if prefixed_match:
        letter = _ocr_font_grade_letter(prefixed_match.group("letter"))
        if letter:
            return f"7{letter}{prefixed_match.group('plus')}"
    six_match = re.fullmatch(r"g(?P<letter>[abc])(?P<plus>\+?)", compact)
    if six_match:
        return f"6{six_match.group('letter')}{six_match.group('plus')}"
    t_match = re.fullmatch(r"t(?P<letter>[aocbe])(?P<tail>t)?(?P<plus>\+?)", compact)
    if t_match:
        letter = _ocr_font_grade_letter(t_match.group("letter"))
        if letter:
            plus = "+" if t_match.group("plus") or t_match.group("tail") else ""
            return f"7{letter}{plus}"
    if re.fullmatch(r"v{1,3}\+?", compact, re.IGNORECASE):
        return compact.upper()
    return None


def _grade_items_from_table_cell(value: str) -> list[dict[str, Any]]:
    cleaned = value.replace("∗", "*")
    tokens = [token.strip(" ,;:()[]{}") for token in cleaned.split() if token.strip(" ,;:()[]{}*")]
    items: list[dict[str, Any]] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token.upper() == "CS":
            index += 1
            continue
        sit_start = index + 1 < len(tokens) and tokens[index + 1].upper() == "CS"
        raw = f"{token} CS" if sit_start else token
        grade = _normalize_ocr_grade_token(token)
        if grade or is_project_grade(token) or is_unknown_grade_marker(token):
            items.append(
                {
                    "raw": raw,
                    "grade": grade or token,
                    "sitStart": sit_start,
                }
            )
            index += 2 if sit_start else 1
            continue
        items.append({"raw": raw, "grade": None, "sitStart": sit_start})
        index += 2 if sit_start else 1
    return items


def _grade_from_table_cell(value: str) -> tuple[str | None, bool]:
    cleaned = value.replace("∗", "*")
    items = _grade_items_from_table_cell(value)
    sit_start = any(bool(item.get("sitStart")) for item in items)
    for item in items:
        grade = item.get("grade")
        if isinstance(grade, str) and grade:
            return grade, sit_start
    grade = _normalize_ocr_grade_token(cleaned.strip(" *"))
    if grade:
        return grade, sit_start
    return None, sit_start


def _clean_table_name(value: str) -> str:
    value = re.sub(r"\bCS\b", " ", value, flags=re.IGNORECASE)
    value = re.sub(r"\bNone\b", " ", value, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", value).strip(" -:;")
    if cleaned.count("(") > cleaned.count(")"):
        cleaned = f"{cleaned})"
    return cleaned


def _is_placeholder_table_name(value: str) -> bool:
    cleaned = _clean_table_name(value)
    if re.fullmatch(r"(?:\?+|\*{2,}|ok(?:\s+ok)?(?:\s+kk)?|eo|ny|none|null)", cleaned, re.IGNORECASE):
        return True
    stripped = re.sub(r"(?:\beo\b|\bny\b|\$1%?|/1%?|/l%?|A%|Al|\s)+", "", cleaned, flags=re.IGNORECASE)
    return not stripped


def _is_unresolved_grade_glyph(value: str) -> bool:
    return bool(re.fullmatch(r"(?:\$1%?|\$l%?|/1%?|/l%?|A%|Al)", value.strip(), re.IGNORECASE))


def _group_source_text(label: str | None, name: str, raw_grade_text: str, raw_protection_text: str | None = None) -> str:
    return re.sub(
        r"\s+",
        " ",
        " ".join(part for part in [label or "", name, raw_grade_text, raw_protection_text or ""] if part),
    ).strip()


def _protection_from_table_cell(value: str) -> tuple[str | None, int | None, str | None]:
    raw = re.sub(r"\s+", " ", value).strip()
    if not raw:
        return None, None, None
    if re.fullmatch(r"\d{1,2}", raw):
        count = int(raw)
        return f"{count} protection points", count, raw
    if re.fullmatch(r"C", raw, re.IGNORECASE):
        return raw.upper(), None, raw
    protection_words_match = re.search(
        r"\b(?P<protection>\d+\s+bolts?|bolts?|anchor|lower-off|lower off|trad|gear)\b",
        raw,
        re.IGNORECASE,
    )
    if protection_words_match:
        return protection_words_match.group("protection"), None, raw
    return None, None, None


def _split_repeated_initial_name(value: str) -> list[str] | None:
    words = value.split()
    if len(words) < 3:
        return None
    initial = re.escape(words[0])
    match = re.search(rf"\s+({initial})\b", value[len(words[0]) :], re.IGNORECASE)
    if not match:
        return None
    split_index = len(words[0]) + match.start()
    return [value[:split_index].strip(), value[split_index:].strip()]


def _split_two_capitalized_names(value: str) -> list[str] | None:
    matches = list(re.finditer(r"\s+(?=[A-ZÁÉÍÓÚÂÊÔÃÕÇ][^\s()]+\s+[A-ZÁÉÍÓÚÂÊÔÃÕÇ][^\s()]+)", value))
    for match in matches:
        prefix = value[: match.start()].strip()
        suffix = value[match.end() :].strip()
        if len(prefix.split()) >= 2 and len(suffix.split()) >= 2:
            return [prefix, suffix]
    return None


def _split_table_name_for_grade_count(value: str, grade_count: int) -> list[str]:
    name = _clean_table_name(value)
    if grade_count <= 1 or not name:
        return [name] if name else []
    repeated = _split_repeated_initial_name(name)
    if repeated and len(repeated) == grade_count:
        return repeated
    capitalized = _split_two_capitalized_names(name)
    if capitalized and len(capitalized) == grade_count:
        return capitalized
    return [name]


def _label_from_row_index(row: dict[str, Any], fallback: str | None = None) -> str | None:
    try:
        row_index = int(row.get("rowIndex"))
    except (TypeError, ValueError):
        return fallback
    return str(row_index) if row_index > 0 else fallback


def _groups_from_table_chunk(
    row: dict[str, Any],
    *,
    label: str | None,
    name_text: str,
    raw_grade_text: str,
    raw_protection_text: str | None = None,
) -> list[dict[str, Any]]:
    grade_items = _grade_items_from_table_cell(raw_grade_text)
    meaningful_grade_items = [item for item in grade_items if item.get("grade") or item.get("raw")]
    grade_count = max(1, len(meaningful_grade_items))
    names = _split_table_name_for_grade_count(name_text, grade_count)
    if len(names) == 1 and grade_count > 1:
        meaningful_grade_items = meaningful_grade_items[:1]

    groups: list[dict[str, Any]] = []
    for index, name in enumerate(names):
        grade_item = meaningful_grade_items[index] if index < len(meaningful_grade_items) else None
        grade = grade_item.get("grade") if isinstance(grade_item, dict) else None
        raw_grade = str(grade_item.get("raw") or "") if isinstance(grade_item, dict) else raw_grade_text.strip()
        sit_start = bool(grade_item.get("sitStart")) if isinstance(grade_item, dict) else False
        project_grade = raw_grade if is_project_grade(raw_grade) else None
        raw_grade_for_source = raw_grade or raw_grade_text.strip()
        protection, protection_count, raw_protection = _protection_from_table_cell(raw_protection_text or "")

        placeholder_name = _is_placeholder_table_name(name)
        if placeholder_name and not project_grade and not (label and grade and is_unknown_route_name_marker(name)):
            continue
        if not name and project_grade:
            name = "?"
        if not name:
            continue
        if not grade and not project_grade and placeholder_name:
            continue
        if not grade and not project_grade and not label and not _is_unresolved_grade_glyph(raw_grade_for_source):
            continue

        groups.append(
            {
                "label": label,
                "name": name,
                "grade": grade or project_grade,
                "sitStart": sit_start,
                "sourceText": _table_row_full_text(row),
                "protection": protection,
                "protectionCount": protection_count,
                "rawProtectionText": raw_protection,
            }
        )

    return groups


def _table_chunk_groups(row: dict[str, Any]) -> list[dict[str, Any]]:
    values = _table_row_values(row)
    groups: list[dict[str, Any]] = []

    if len(values) >= 6:
        chunk_specs = [(0, 1, 2, None), (3, 4, 5, None)]
    elif len(values) >= 4 and _normalize_table_label(values[0]) and _grade_from_table_cell(values[2])[0]:
        chunk_specs = [(0, 1, 2, 3)]
    elif len(values) >= 4:
        chunk_specs = [(None, 0, 1, None), (None, 2, 3, None)]
    elif len(values) >= 3 and _normalize_table_label(values[0]) is None and _grade_from_table_cell(values[1])[0]:
        chunk_specs = [(None, 0, 1, 2)]
    elif len(values) >= 3:
        chunk_specs = [(0, 1, 2, None)]
    elif len(values) >= 2:
        chunk_specs = [(None, 0, 1, None)]
    else:
        return groups

    for label_index, name_index, grade_index, protection_index in chunk_specs:
        if name_index >= len(values) or grade_index >= len(values):
            continue
        raw_label = values[label_index] if label_index is not None and label_index < len(values) else ""
        label = _normalize_table_label(raw_label)
        if label_index == 0 and not label and len(values) >= 6 and _normalize_table_label(values[3]):
            label = _label_from_row_index(row)

        name = _clean_table_name(values[name_index])
        grade, sit_start = _grade_from_table_cell(values[grade_index])
        raw_grade_text = values[grade_index].strip()
        if not name and is_project_grade(raw_grade_text):
            name = "?"
        elif not name:
            continue
        if _is_placeholder_table_name(name) and not is_project_grade(raw_grade_text) and not (label and grade and is_unknown_route_name_marker(name)):
            continue
        if not name and not label:
            continue
        if not grade and not is_project_grade(raw_grade_text) and not label and not _is_unresolved_grade_glyph(raw_grade_text):
            continue

        raw_protection_text = values[protection_index].strip() if protection_index is not None and protection_index < len(values) else None
        split_groups = _groups_from_table_chunk(
            row,
            label=label,
            name_text=name,
            raw_grade_text=raw_grade_text,
            raw_protection_text=raw_protection_text,
        )
        if split_groups:
            groups.extend(split_groups)

    return groups


def _normalized_table_header(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value.casefold())
    ascii_text = "".join(character for character in normalized if not unicodedata.combining(character))
    return re.sub(r"[^a-z0-9#]+", " ", ascii_text).strip()


def _semantic_header_index(headers: list[str], aliases: set[str]) -> int | None:
    normalized_headers = [_normalized_table_header(header) for header in headers]
    for index, header in enumerate(normalized_headers):
        if header in aliases:
            return index
    return None


TABLE_NAME_HEADERS = {"route name", "route", "name", "nome", "nome da via", "nome via", "via",
                      "ref and name", "reference and name", "reference name", "ref nome"}
TABLE_COMBINED_NAME_HEADERS = {"ref and name", "reference and name", "reference name", "ref nome"}
TABLE_GRADE_HEADERS = {"grade", "grau", "difficulty", "dificuldade", "cotacao", "cotation", "grado"}


def _candidate_table_headers(table: dict[str, Any]) -> list[str]:
    # Cell adjudication can correct a header. Prefer its current source cells
    # over an earlier copied string; HTML headers have no such cell row.
    rows = table.get("rows", [])
    header_rows = []
    for row in rows[:8]:
        cells = row.get("cells", [])
        if any(cell.get("columnHeader") for cell in cells):
            header_rows.append(row)
        elif header_rows:
            break
        elif _is_table_header(_table_row_values(row)):
            header_rows.append(row)
            break
        else:
            break
    if header_rows:
        width = max((cell.get("columnIndex", index) for row in header_rows for index,cell in enumerate(row.get("cells", []))), default=-1)+1
        if not 1 <= width <= 256:
            return []
        return ["\n".join(_table_cell_text(cell) for row in header_rows for index,cell in enumerate(row.get("cells", []))
                          if cell.get("columnIndex", index) == column and _table_cell_text(cell)) for column in range(width)]
    headers = table.get("headers")
    if not isinstance(headers, list) or len(headers) > 256:
        return []
    return [str(header.get("text") or "") if isinstance(header, dict) else str(header or "") for header in headers]


def _semantic_table_values(row: dict[str, Any], width: int) -> list[str]:
    # A missing cell retains its column; it must never shift the next grade or
    # protection count into the missing value's place.
    values = [""]*width
    for fallback,cell in enumerate(row.get("cells", [])):
        index = cell.get("columnIndex", fallback)
        if isinstance(index,int) and not isinstance(index,bool) and 0 <= index < width:
            values[index] = _table_cell_text(cell)
    return values


def _table_grade_columns(table: dict[str, Any], headers: list[str]) -> list[int]:
    if sum(_normalized_table_header(header) in TABLE_NAME_HEADERS for header in headers) != 1:
        return []
    columns = []
    for index, header in enumerate(headers):
        normalized = _normalized_table_header(header)
        if not normalized or len(header) > 500:
            continue
        if any(word in TABLE_GRADE_HEADERS for word in normalized.split()):
            columns.append(index)
            continue
        # A named condition can be a grade column without the word "grade".
        # Require multiple explicit grade tokens down that column. Bare counts,
        # stars, prose, blanks and '=' alone cannot establish a grade column.
        if normalized in TABLE_NAME_HEADERS or re.search(r"\b(?:quality|qualidade|length|height|meters|metres|bolts|protection|rating|stars|count|number|numero)\b", normalized):
            continue
        values = [values[index].strip() for row in table.get("rows", [])
                  if not _is_table_header(values := _semantic_table_values(row,len(headers))) and values[index].strip()]
        explicit = sum(bool(re.fullmatch(rf"(?:[1-9][a-c](?:\+)?(?:/[1-9]?[a-c]?(?:\+)?)?\??|{HUECO_GRADE_RE})", value, re.IGNORECASE)) for value in values)
        compatible = sum(value in {"=", "?", "-", "–", "—"} or bool(re.fullmatch(rf"(?:{FONT_GRADE_RE}|{HUECO_GRADE_RE})", value, re.IGNORECASE)) for value in values)
        if explicit >= 2 and compatible >= len(values)*.7:
            columns.append(index)
    return columns if len(columns) <= 16 else []


SEMANTIC_ROMAN_GRADE_RE = re.compile(
    r"^\s*(?P<grade>(?:XII|XI|X|IX|VIII|VII|VI|IV|V|III|II|I)(?:[ \t]*[+-])?)(?=$|[\s(/])",
    re.IGNORECASE,
)


def _semantic_grade_from_table_cell(value: str) -> tuple[str | None, bool]:
    # A named Grade column is stronger evidence than the OCR-oriented grade
    # heuristics. In particular, traditional routes can legitimately use low
    # UIAA/Roman grades (I-III), and a parenthetical variant must not replace
    # the leading/main grade.
    if _annotated_route_grade_variants(value):
        return value.strip(), False
    # An explicit aid grade in a named Grade column is not an OCR glyph.
    aid_match = re.fullmatch(AID_GRADE_RE, value.strip(), re.IGNORECASE)
    if aid_match:
        return aid_match.group(0).upper(), False
    roman_match = SEMANTIC_ROMAN_GRADE_RE.match(value)
    if roman_match:
        return roman_match.group("grade"), False
    return _grade_from_table_cell(value)


def _clean_semantic_route_name(value: str) -> str:
    cleaned = _clean_table_name(value)
    # Some rendered data grids include a nested copy-button label in the route
    # name cell's inner text. Preserve the full row in citations, but do not
    # treat that UI affordance as part of the candidate name.
    return re.sub(
        r"\s+(?:copiar|copy)(?:\s+(?:link|liga[cç][aã]o|url))?$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()


def _semantic_route_entity_type(style: str, route_type: str) -> str | None:
    values = [value.strip() for value in (style, route_type) if value.strip()]
    meaningful_values = [
        value
        for value in values
        if _normalized_table_header(value) not in {"", "unknown", "none", "n a", "na"}
        and not re.fullmatch(r"[?\-–—]+", value)
    ]
    if not meaningful_values:
        return None

    context = " ".join(_normalized_table_header(value) for value in meaningful_values)
    if re.search(r"\b(?:boulder|bloc|bloco|blocos|problem|problema)\b", context):
        return "boulder_problem"
    # A populated Style/Type taxonomy explicitly describing something other
    # than a boulder should not be overridden by unrelated prose elsewhere on
    # the page. The current candidate schema represents single-pitch/trad rows
    # with the generic sport_route entity type.
    return "sport_route"


def _semantic_table_row_group(row: dict[str, Any], headers: Any, grade_columns: list[int] | None = None) -> dict[str, Any] | None:
    if not isinstance(headers, list):
        return None
    header_texts = [str(header.get("text") or "") if isinstance(header, dict) else str(header or "") for header in headers]
    if sum(_normalized_table_header(header) in TABLE_NAME_HEADERS for header in header_texts) != 1:
        return None
    name_index = _semantic_header_index(
        header_texts,
        TABLE_NAME_HEADERS,
    )
    grade_index = _semantic_header_index(
        header_texts,
        TABLE_GRADE_HEADERS,
    )
    if grade_columns is None:
        grade_columns = [grade_index] if grade_index is not None else []
    if name_index is None or not grade_columns:
        return None

    values = _semantic_table_values(row, len(header_texts))
    if name_index >= len(values) or max(grade_columns) >= len(values):
        return None
    raw_name = values[name_index]
    inline_label = None
    if _normalized_table_header(header_texts[name_index]) in TABLE_COMBINED_NAME_HEADERS:
        match = re.fullmatch(r"\s*(\d{1,3}|[A-Z])\s*[).:\-–—]\s*(\S.*?)\s*", raw_name)
        if match:
            inline_label, raw_name = match.groups()
    name = _clean_semantic_route_name(raw_name)
    conditional = len(grade_columns) > 1 or _normalized_table_header(header_texts[grade_columns[0]]) not in TABLE_GRADE_HEADERS
    grade_index = grade_columns[0]
    raw_grade = values[grade_index].strip()
    grade, sit_start = _semantic_grade_from_table_cell(raw_grade)
    label_index = _semantic_header_index(header_texts, {"#", "no", "number", "numero", "n"})
    label = _normalize_table_label(values[label_index]) if label_index is not None and label_index < len(values) else inline_label
    if not name or (_is_placeholder_table_name(name) and not (label and grade and is_unknown_route_name_marker(name))):
        return None
    if not conditional and grade is None and not is_project_grade(raw_grade) and not label:
        return None
    protection_index = _semantic_header_index(header_texts, {"protection", "protecao", "proteccao", "proteccoes", "protecoes", "bolts", "chapas", "seguros"})
    raw_protection = values[protection_index] if protection_index is not None else ""
    protection, protection_count, raw_protection = _protection_from_table_cell(raw_protection)
    style_index = _semantic_header_index(header_texts, {"style", "estilo", "climbing style"})
    type_index = _semantic_header_index(header_texts, {"type", "tipo", "route type"})
    if type_index is None:
        # Some type columns enumerate their climbing categories in the header.
        type_index = next(
            (index for index, header in enumerate(header_texts)
             if len(kinds := set(_normalized_table_header(header).split())) >= 2
             and kinds <= {"single", "pitch", "multi", "multipitch", "boulder", "bouldering", "sport", "trad", "traditional"}),
            None,
        )
    subsector_index = _semantic_header_index(
        header_texts,
        {"sub sector", "subsector", "sub setor", "subsetor", "sector", "setor"},
    )
    style = values[style_index].strip() if style_index is not None and style_index < len(values) else ""
    route_type = values[type_index].strip() if type_index is not None and type_index < len(values) else ""
    subsector = values[subsector_index].strip() if subsector_index is not None and subsector_index < len(values) else ""
    route_entity_type = _semantic_route_entity_type(style, route_type)
    return {
        "label": label,
        "name": name,
        "grade": None if conditional else grade or raw_grade,
        "sitStart": False if conditional else sit_start,
        "sourceText": _table_row_full_text(row),
        "routeEntityType": route_entity_type,
        "isBoulder": route_entity_type == "boulder_problem",
        "protection": protection,
        "protectionCount": protection_count,
        "rawProtectionText": raw_protection,
        "tableContext": {
            key: value
            for key, value in {
                "subsector": subsector if 0 < len(subsector) <= 500 else None,
                "style": style if 0 < len(style) <= 500 else None,
                "type": route_type if 0 < len(route_type) <= 500 else None,
                "gradeVariants": [{"columnIndex": index, "header": header_texts[index], "rawValue": values[index],
                    **({"grade": values[index].strip()} if re.fullmatch(rf"(?:{FONT_GRADE_RE}|{HUECO_GRADE_RE})", values[index].strip(), re.IGNORECASE) else {})}
                    for index in grade_columns] if conditional and all(len(values[index]) <= 2000 for index in grade_columns) else None,
            }.items()
            if value is not None
        },
    }


def _table_row_groups(row: dict[str, Any], *, headers: Any = None, grade_columns: list[int] | None = None) -> list[dict[str, Any]]:
    values = _table_row_values(row)
    if _is_table_header(values):
        return []

    semantic_group = _semantic_table_row_group(row, headers, grade_columns)
    if semantic_group is not None:
        return [semantic_group]
    if isinstance(headers, list) and sum(_normalized_table_header(header) in TABLE_NAME_HEADERS for header in headers) == 1:
        # A known name column with missing/unsupported grade evidence cannot be
        # reinterpreted as a different positional panel, length or star rating.
        return []

    chunk_groups = _table_chunk_groups(row)
    if chunk_groups:
        return chunk_groups

    groups: list[dict[str, Any]] = []
    index = 0
    while index < len(values):
        current = values[index]
        label = _normalize_table_label(current)
        if not current or label is None:
            index += 1
            continue

        grade_index: int | None = None
        grade: str | None = None
        sit_start = False
        search_end = min(len(values), index + 6)
        for candidate_index in range(index + 1, search_end):
            candidate_grade, candidate_sit = _grade_from_table_cell(values[candidate_index])
            if candidate_grade:
                grade_index = candidate_index
                grade = candidate_grade
                sit_start = candidate_sit
                break
            sit_start = sit_start or candidate_sit

        if grade_index is None or grade is None:
            index += 1
            continue

        name_values = values[index + 1 : grade_index]
        sit_start = sit_start or any(re.fullmatch(r"\s*CS\s*", value, re.IGNORECASE) for value in name_values)
        name = _clean_table_name(" ".join(name_values))
        if not name and is_project_grade(grade):
            name = "?"
        if name:
            if _is_placeholder_table_name(name) and not is_project_grade(grade):
                index = grade_index + 1
                continue
            raw_protection_text = values[grade_index + 1].strip() if grade_index + 1 < len(values) else None
            protection, protection_count, raw_protection = _protection_from_table_cell(raw_protection_text or "")
            groups.append(
                {
                    "label": label,
                    "name": name,
                    "grade": grade,
                    "sitStart": sit_start,
                    "sourceText": _table_row_full_text(row),
                    "protection": protection,
                    "protectionCount": protection_count,
                    "rawProtectionText": raw_protection,
                }
            )
        index = grade_index + 1

    if groups:
        return groups

    if len(values) >= 3 and len([value for value in values if value]) >= 3:
        return []

    row_text = _table_row_text(row)
    if row_text:
        return [{"line": row_text, "sourceText": row_text}]
    return []


def _table_provenance(table: dict[str, Any], row: dict[str, Any], row_index: int) -> dict[str, Any]:
    extraction_kind = str(table.get("kind") or "rendered_table")
    table_key = table.get("tableKey") or table.get("renderedTableKey")
    resolved_row_index = row.get("rowIndex", row_index)
    provenance: dict[str, Any] = {
        "extractionKind": extraction_kind,
        "tableKey": table_key,
        "renderedTableKey": table.get("renderedTableKey") or table_key,
        "renderedTableRowIndex": resolved_row_index,
        "orientationDegrees": table.get("orientationDegrees"),
        "extractor": table.get("extractor"),
        "extractorVersion": table.get("extractorVersion"),
        "sourceLocator": {
            key: value
            for key, value in {
                "kind": extraction_kind,
                "tableKey": table_key,
                "rowIndex": resolved_row_index,
                "domPath": row.get("domPath") or table.get("domPath"),
                "cssSelector": row.get("cssSelector") or table.get("cssSelector"),
                "xpath": row.get("xpath") or table.get("xpath"),
            }.items()
            if value is not None
        },
    }
    if isinstance(row.get("boundingBox"), dict):
        provenance["boundingBox"] = row["boundingBox"]
    return {key: value for key, value in provenance.items() if value is not None}


def _with_table_provenance(candidate: dict[str, Any], provenance: dict[str, Any]) -> dict[str, Any]:
    for citation_item in candidate.get("source_citations", []):
        if isinstance(citation_item, dict):
            citation_item.update(provenance)
    _apply_table_provenance_to_payload(candidate.get("raw_payload"), provenance)
    normalized_payload = dict(candidate.get("normalized_payload") or {})
    normalized_payload["extractionSubsource"] = provenance.get("extractionKind") or "rendered_table"
    normalized_payload["tableKey"] = provenance.get("tableKey")
    normalized_payload["renderedTableKey"] = provenance.get("renderedTableKey")
    normalized_payload["renderedTableRowIndex"] = provenance.get("renderedTableRowIndex")
    normalized_payload["orientationDegrees"] = provenance.get("orientationDegrees")
    candidate["normalized_payload"] = normalized_payload
    return candidate


def _apply_table_provenance_to_payload(value: Any, provenance: dict[str, Any]) -> None:
    if isinstance(value, dict):
        citation_value = value.get("citation")
        if isinstance(citation_value, dict):
            citation_value.update(provenance)
        for child in value.values():
            _apply_table_provenance_to_payload(child, provenance)
    elif isinstance(value, list):
        for child in value:
            _apply_table_provenance_to_payload(child, provenance)


def make_route_candidate(
    job: IngestionJob,
    page: PageArtifact,
    *,
    entity_type: str,
    name: str,
    grade: str | None,
    source_text: str,
    confidence: float,
    length: float | None = None,
    length_raw: str | None = None,
    protection: str | None = None,
    protection_count: int | None = None,
    raw_protection_text: str | None = None,
    source_label: str | None = None,
    sit_start: bool | None = None,
) -> dict[str, Any] | None:
    name = name.strip(" -:;\u2010\u2011\u2012\u2013\u2014\u2015\u2212")
    raw_name = name
    source_name_state: str | None = None
    name = normalize_route_name_text(name)
    if source_label and is_obscured_route_name(name):
        if entity_type == "boulder_problem":
            name = f"Unnamed boulder {source_label}"
        elif entity_type == "sport_route" and is_unknown_route_name_marker(name):
            name = f"Unnamed route {source_label}"
        source_name_state = "source_placeholder"
    if not name or len(name) > 120 or not (has_letters(name) or re.fullmatch(r"\d+[º°]", name)):
        return None
    if name.upper() in {"CS", "GPS", "N", "P"}:
        return None
    if re.fullmatch(r"[\d\s*./$%\"'_-]+", name):
        return None

    is_hueco=bool(grade and re.fullmatch(HUECO_GRADE_RE,grade,re.IGNORECASE))
    if is_hueco:
        entity_type="boulder_problem"
    is_boulder = entity_type == "boulder_problem"
    grade_system="hueco_boulder" if is_hueco else "font_boulder" if is_boulder else "french_sport"
    name_value = None if source_name_state == "source_placeholder" else name
    payload: dict[str, Any] = {
        "entityType": entity_type,
        "name": field(job, page, name_value, source_text, confidence, raw=raw_name if raw_name != name or source_name_state else None),
        "gradeSystem": grade_system,
    }
    if grade and not is_project_grade(grade):
        payload["grade"] = field(job, page, normalize_grade(grade, boulder=is_boulder), source_text, 0.82, raw=grade)
    elif grade and is_project_grade(grade):
        payload["description"] = field(job, page, "Project listed without a completed grade.", source_text, 0.62, raw=grade)
    if source_label:
        payload["sourceLabel"] = field(job, page, source_label, source_text, 0.8)
    if is_boulder and sit_start is not None:
        payload["sitStart"]=field(job,page,sit_start,source_text,confidence)
    if length is not None:
        payload["lengthMeters"] = field(job, page, length, source_text, 0.65, raw=length_raw)
    parsed_protection, parsed_protection_count, parsed_raw_protection = _protection_from_table_cell(raw_protection_text or protection or "")
    protection = protection or parsed_protection
    protection_count = protection_count if protection_count is not None else parsed_protection_count
    raw_protection_text = raw_protection_text or parsed_raw_protection
    if protection:
        payload["protection"] = field(job, page, protection.strip(), source_text, 0.55)
    if protection_count is not None:
        payload["protectionCount"] = field(job, page, protection_count, source_text, 0.68, raw=raw_protection_text)
    elif raw_protection_text:
        payload["rawProtectionText"] = field(job, page, raw_protection_text, source_text, 0.62)

    normalized_payload = {
        "gradeSystem": grade_system,
        "lengthMeters": length,
    }
    if source_name_state:
        normalized_payload["sourceNameState"] = source_name_state
        normalized_payload["displayNameGeneratedFromSourceLabel"] = True
    if protection_count is not None:
        normalized_payload["protectionCount"] = protection_count
    elif raw_protection_text:
        normalized_payload["rawProtectionText"] = raw_protection_text

    source_citations = [citation(job, page, source_text, confidence)]
    if not source_name_state and _normalize_provenance_match_text(raw_name) not in _normalize_provenance_match_text(source_text):
        # Supplement incomplete evidence only with a printed name found on this
        # page; retain the original quote and its grade/context as well.
        artifact = page.artifact if isinstance(page.artifact, dict) else {}
        blocks = artifact.get("textBlocks") if isinstance(artifact.get("textBlocks"), list) else []
        evidence_texts = [page.text_content or ""] + [str(block.get("text") or "") for block in blocks if isinstance(block, dict)]
        tables = artifact.get("tables") if isinstance(artifact.get("tables"), list) else []
        evidence_texts.extend(
            _table_row_full_text(row)
            for table in tables if isinstance(table, dict)
            for row in (table.get("rows") if isinstance(table.get("rows"), list) else [])
            if isinstance(row, dict)
        )
        name_pattern = r"(?<!\w)" + r"\s+".join(re.escape(part) for part in raw_name.split()) + r"(?!\w)"
        for evidence_text in evidence_texts:
            match = re.search(name_pattern, evidence_text, re.IGNORECASE)
            if match:
                start = evidence_text.rfind("\n", 0, match.start()) + 1
                end = evidence_text.find("\n", match.end())
                printed_text = evidence_text[start:end if end >= 0 else len(evidence_text)].strip()
                printed_citation = citation(job, page, printed_text, confidence)
                source_citations.append(printed_citation)
                payload["name"]["citation"] = dict(printed_citation)
                break

    return {
        "entity_type": entity_type,
        "display_name": name,
        "raw_payload": payload,
        "normalized_payload": normalized_payload,
        "source_citations": source_citations,
        "confidence": confidence,
        "dedupe_key": candidate_key(entity_type, name, page.page_number),
    }


def _bbox_float(bbox: dict[str, Any], key: str) -> float | None:
    try:
        return float(bbox.get(key))
    except (TypeError, ValueError):
        return None


def _word_bbox(word: dict[str, Any]) -> dict[str, float] | None:
    bbox = word.get("boundingBox")
    if not isinstance(bbox, dict):
        return None
    x = _bbox_float(bbox, "x")
    y = _bbox_float(bbox, "y")
    width = _bbox_float(bbox, "width")
    height = _bbox_float(bbox, "height")
    if x is None or y is None or width is None or height is None:
        return None
    return {"x": x, "y": y, "width": width, "height": height}


def _pdf_text_words(page: PageArtifact) -> list[dict[str, Any]]:
    artifact = page.artifact if isinstance(page.artifact, dict) else {}
    text_blocks = artifact.get("textBlocks") if isinstance(artifact.get("textBlocks"), list) else []
    words: list[dict[str, Any]] = []
    for block in text_blocks:
        if not isinstance(block, dict) or not isinstance(block.get("words"), list):
            continue
        for word in block["words"]:
            if not isinstance(word, dict):
                continue
            text = str(word.get("text") or "").strip()
            bbox = _word_bbox(word)
            if not text or bbox is None:
                continue
            words.append(
                {
                    "text": text,
                    "boundingBox": bbox,
                    "upright": word.get("upright"),
                    "direction": word.get("direction"),
                }
            )
    return words


def _reverse_pdf_word_text(value: str) -> str:
    return re.sub(r"\s+", " ", value[::-1]).strip()


def _is_vertical_reversed_pdf_word(word: dict[str, Any]) -> bool:
    return word.get("upright") is False or str(word.get("direction") or "").lower() in {"ttb", "btt"}


def _word_center_x(word: dict[str, Any]) -> float:
    bbox = word["boundingBox"]
    return float(bbox["x"]) + float(bbox["width"]) / 2


def _word_top(word: dict[str, Any]) -> float:
    return float(word["boundingBox"]["y"])


def _word_bottom(word: dict[str, Any]) -> float:
    bbox = word["boundingBox"]
    return float(bbox["y"]) + float(bbox["height"])


def _merge_word_bboxes(words: list[dict[str, Any]]) -> dict[str, float] | None:
    boxes = [word.get("boundingBox") for word in words if isinstance(word.get("boundingBox"), dict)]
    if not boxes:
        return None
    left = min(float(box.get("x") or 0) for box in boxes)
    top = min(float(box.get("y") or 0) for box in boxes)
    right = max(float(box.get("x") or 0) + float(box.get("width") or 0) for box in boxes)
    bottom = max(float(box.get("y") or 0) + float(box.get("height") or 0) for box in boxes)
    return {
        "x": max(0, min(1, left)),
        "y": max(0, min(1, top)),
        "width": max(0, min(1, right - left)),
        "height": max(0, min(1, bottom - top)),
    }


def _group_pdf_words_by_x(words: list[dict[str, Any]], *, tolerance: float = 0.012) -> list[list[dict[str, Any]]]:
    groups: list[dict[str, Any]] = []
    for word in sorted(words, key=_word_center_x):
        center_x = _word_center_x(word)
        match = next((group for group in groups if abs(float(group["centerX"]) - center_x) <= tolerance), None)
        if match is None:
            groups.append({"centerX": center_x, "words": [word]})
            continue
        match["words"].append(word)
        match["centerX"] = sum(_word_center_x(item) for item in match["words"]) / len(match["words"])
    return [group["words"] for group in groups]


def _reversed_pdf_column_group(column_words: list[dict[str, Any]]) -> dict[str, Any] | None:
    labeled_words = [
        (word, _reverse_pdf_word_text(str(word.get("text") or "")))
        for word in column_words
        if _word_top(word) >= 0.74 and _normalize_table_label(_reverse_pdf_word_text(str(word.get("text") or "")))
    ]
    if not labeled_words:
        return None
    label_word, label_text = max(labeled_words, key=lambda item: _word_top(item[0]))
    label = _normalize_table_label(label_text)
    if label is None:
        return None
    label_top = _word_top(label_word)

    grade_options: list[tuple[dict[str, Any], str]] = []
    for word in column_words:
        top = _word_top(word)
        if top < 0.5 or top >= label_top - 0.08:
            continue
        grade = _normalize_ocr_grade_token(_reverse_pdf_word_text(str(word.get("text") or "")))
        if grade:
            grade_options.append((word, grade))
    if not grade_options:
        return None
    grade_word, grade = max(grade_options, key=lambda item: _word_top(item[0]))
    grade_top = _word_top(grade_word)

    name_words: list[tuple[dict[str, Any], str]] = []
    for word in column_words:
        top = _word_top(word)
        if top <= grade_top + 0.04 or top >= label_top - 0.005:
            continue
        text = _clean_table_name(_reverse_pdf_word_text(str(word.get("text") or "")))
        if not has_letters(text):
            continue
        if re.fullmatch(r"(?i)(?:nome|grau|class|descricao|descrição)", text):
            continue
        name_words.append((word, text))

    name = " ".join(text for _, text in sorted(name_words, key=lambda item: _word_top(item[0]), reverse=True))
    if not name and is_project_grade(grade):
        name = "?"
    if not name:
        return None

    evidence_words = [label_word, grade_word, *(word for word, _ in name_words)]
    # Quote the source words in reading order, retaining original grade glyphs
    # and name punctuation rather than reconstructing normalized evidence.
    source_text = " ".join(
        _reverse_pdf_word_text(str(word.get("text") or ""))
        for word in sorted(evidence_words, key=_word_top, reverse=True)
    )
    return {
        "label": label,
        "name": name,
        "grade": grade,
        "sourceText": source_text,
        "boundingBox": _merge_word_bboxes(evidence_words),
        "columnX": round(_word_center_x(label_word), 4),
    }


def _with_reversed_pdf_table_provenance(candidate: dict[str, Any], group: dict[str, Any]) -> dict[str, Any]:
    provenance: dict[str, Any] = {
        "extractionKind": "reversed_pdf_text_table",
        "pdfTextColumnX": group.get("columnX"),
    }
    if isinstance(group.get("boundingBox"), dict):
        provenance["boundingBox"] = group["boundingBox"]
    for citation_item in candidate.get("source_citations", []):
        if isinstance(citation_item, dict):
            citation_item.update(provenance)
    normalized_payload = dict(candidate.get("normalized_payload") or {})
    normalized_payload["extractionSubsource"] = "reversed_pdf_text_table"
    normalized_payload["pdfTextColumnX"] = group.get("columnX")
    candidate["normalized_payload"] = normalized_payload
    return candidate


def extract_reversed_pdf_table_candidates(job: IngestionJob, page: PageArtifact) -> list[dict[str, Any]]:
    words = [word for word in _pdf_text_words(page) if _is_vertical_reversed_pdf_word(word)]
    if len(words) < 12:
        return []

    groups: list[dict[str, Any]] = []
    for column_words in _group_pdf_words_by_x(words):
        group = _reversed_pdf_column_group(column_words)
        if group:
            groups.append(group)

    if len(groups) < 3:
        return []

    candidates: list[dict[str, Any]] = []
    for group in groups:
        candidate = make_route_candidate(
            job,
            page,
            entity_type="boulder_problem",
            name=str(group.get("name") or ""),
            grade=str(group.get("grade") or ""),
            source_text=str(group.get("sourceText") or ""),
            confidence=0.68,
            source_label=str(group.get("label")) if group.get("label") is not None else None,
        )
        if candidate:
            candidates.append(_with_reversed_pdf_table_provenance(candidate, group))
    return candidates


def extract_sector_candidate(job: IngestionJob, page: PageArtifact, line: str) -> dict[str, Any] | None:
    cleaned = line.strip()
    match = re.search(r"^(?:sector\s+\d+|setor\s+\d+|sector|setor)\s*:?\s*(?P<name>.+)$", cleaned, re.IGNORECASE)
    if not match:
        return None
    name = match.group("name").strip(" -:;")
    if not has_letters(name) or len(name) > 90:
        return None
    payload = {
        "entityType": "sector",
        "name": field(job, page, name, cleaned, 0.75),
    }
    return {
        "entity_type": "sector",
        "display_name": name,
        "raw_payload": payload,
        "normalized_payload": {},
        "source_citations": [citation(job, page, cleaned, 0.75)],
        "confidence": 0.75,
        "dedupe_key": candidate_key("sector", name, page.page_number),
    }


def page_has_sector_list_context(text: str) -> bool:
    return bool(re.search(r"\b(?:fal[eé]sias?|zona\s+de\s+sesimbra|sectores?|setores?)\b", text, re.IGNORECASE))


def sector_list_header_crag_name(text: str) -> str | None:
    for line in text.splitlines():
        cleaned = line.strip(" -:;")
        match = re.search(r"\bfal[eé]sias?\s+da\s+(?P<name>.+)$", cleaned, re.IGNORECASE)
        if match:
            name = match.group("name").strip(" -:;")
            if has_letters(name) and len(name) <= 90:
                return name
        match = re.search(r"\b(?P<name>Zona\s+de\s+Sesimbra(?:\s+\w+)*)\b", cleaned, re.IGNORECASE)
        if match:
            name = match.group("name").strip(" -:;")
            if has_letters(name) and len(name) <= 90:
                return name
    return None


def _looks_like_sector_parent_heading(line: str) -> bool:
    cleaned = line.strip(" -:;")
    if not has_letters(cleaned) or len(cleaned) > 90:
        return False
    if re.fullmatch(r"(?:sectores?|setores?)", cleaned, re.IGNORECASE):
        return False
    if re.match(r"^[A-Z]\s*[:.-]\s*", cleaned):
        return False
    if re.search(
        r"\b(?:acesso|acessos|apresenta[cç][aã]o|carro|corda|fal[eé]sia|gps|informa[cç][oõ]es|rocha|topo)\b",
        cleaned,
        re.IGNORECASE,
    ):
        return False
    return True


def previous_sector_parent_heading(lines: list[str], index: int) -> str | None:
    for previous in reversed(lines[max(0, index - 5):index]):
        if _looks_like_sector_parent_heading(previous):
            return previous.strip(" -:;")
    return None


def normalize_labeled_sector_name(name: str) -> str:
    repaired = re.sub(r"\s*-\s*", " - ", name.strip())
    repaired = re.sub(
        r"^(?P<prefix>[A-Z]{2,6})\s+(?P<sector>sectores?|setores?)(?=\b)",
        lambda match: f"{match.group('prefix')} - {match.group('sector')}",
        repaired,
        flags=re.IGNORECASE,
    )
    return re.sub(r"\s{2,}", " ", repaired).strip()


def extract_labeled_sector_candidate(
    job: IngestionJob,
    page: PageArtifact,
    line: str,
    *,
    sector_list_context: bool,
    crag_name: str | None = None,
) -> dict[str, Any] | None:
    if not sector_list_context:
        return None
    cleaned = line.strip()
    match = re.search(r"^(?P<label>[A-Z])\s*[:.-]\s*(?P<name>.+)$", cleaned)
    if not match:
        return None
    name = normalize_labeled_sector_name(match.group("name").strip(" -:;"))
    if not has_letters(name) or len(name) > 90:
        return None
    label = match.group("label")
    payload = {
        "entityType": "sector",
        "name": field(job, page, name, cleaned, 0.74),
        "sourceLabel": field(job, page, label, cleaned, 0.78),
    }
    normalized_payload = {"sourceLabel": label}
    if crag_name:
        payload["cragName"] = field(job, page, crag_name, crag_name, 0.7)
        normalized_payload["cragName"] = crag_name
    return {
        "entity_type": "sector",
        "display_name": name,
        "raw_payload": payload,
        "normalized_payload": normalized_payload,
        "source_citations": [citation(job, page, cleaned, 0.74)],
        "confidence": 0.74,
        "dedupe_key": candidate_key("sector", f"{label}:{name}", page.page_number),
    }


def extract_route_candidate(job: IngestionJob, page: PageArtifact, line: str, *, boulder_context: bool) -> dict[str, Any] | None:
    cleaned = line.strip()
    if len(cleaned) < 4:
        return None
    if ROUTE_PROSE_RE.search(cleaned):
        return None

    hueco=re.fullmatch(rf"\s*(?:(?P<label>\d{{1,3}})(?:\s*[).:\-–—]\s*|\s+))?"
        rf"(?P<name>.+?)\s+(?:(?P<sit>CS)\s+)?(?:\((?P<parenthesized>{HUECO_GRADE_RE})\)|(?P<bare>{HUECO_GRADE_RE}))[.]?"
        rf"(?:\s+(?P<descriptor>Trav[.]?|traverse|travessia))?\s*[*∗]*\s*",
        cleaned,re.IGNORECASE)
    if hueco and (hueco["label"] or boulder_context):
        candidate=make_route_candidate(job,page,entity_type="boulder_problem",name=hueco["name"].rstrip(" ,"),
            grade=hueco["parenthesized"] or hueco["bare"],source_text=cleaned,confidence=.76,
            source_label=hueco["label"],sit_start=True if hueco["sit"] else None)
        if candidate is not None and hueco["descriptor"]:
            candidate["raw_payload"]["description"]=field(job,page,hueco["descriptor"],cleaned,.76,raw=hueco["descriptor"])
        return candidate

    has_leading_label = bool(re.match(r"^\s*(?:\d{1,3}|[A-Z])[\).:-]?\s+", cleaned))
    numbered = re.sub(r"^\s*(?:\d+|[A-Z])[\).:-]\s*", "", cleaned)
    project_only_match = re.search(
        r"^\s*(?P<label>\d{1,3})[\).:-]?\s+(?:(?P<sit>CS)\s+)?(?P<grade>proj\.?)(?=\s|$)(?P<tail>.*)$",
        cleaned,
        re.IGNORECASE,
    )
    if project_only_match and boulder_context:
        route_number = project_only_match.group("label")
        return make_route_candidate(
            job,
            page,
            entity_type="boulder_problem",
            name="?",
            grade=project_only_match.group("grade"),
            source_text=cleaned,
            confidence=0.68,
            source_label=route_number,
        )

    font_grade_re = rf"(?:{FONT_GRADE_RE}|I{{1,3}}[+-]?)" if boulder_context else FONT_GRADE_RE
    table_match = re.search(
        rf"^\s*(?:(?P<label>\d{{1,3}}|[A-Z])['’‘′´`ʹʼ＇]?[\).:-]?\s+)?(?P<name>.+?)\s+(?:(?P<sit>CS)\s+)?(?P<grade>{font_grade_re})(?=\s|$)(?P<tail>.*)$",
        cleaned,
        re.IGNORECASE,
    )
    if table_match and not re.search(r"\b(?:class|descri|cotação|cotacao|grau|prote)\b", cleaned, re.IGNORECASE):
        route_number = table_match.groupdict().get("label")
        name = table_match.group("name").strip(" -:;,")
        grade = table_match.group("grade")
        if is_project_grade(name) and re.fullmatch(r"[1-9]", grade):
            return None
        tail = table_match.groupdict().get("tail") or ""
        length_match = re.search(LENGTH_RE, tail, re.IGNORECASE)
        length = normalize_length(length_match.group("length") if length_match else None)
        protection_count_match = re.search(r"^\s*(?P<count>\d{1,2})\s*$", tail)
        protection_words_match = re.search(r"\b(?P<protection>\d+\s+bolts?|bolts?|anchor|lower-off|lower off|trad|gear)\b", tail, re.IGNORECASE)
        protection_count = protection_count_match.group("count") if protection_count_match else None
        sit_start = bool(table_match.groupdict().get("sit"))
        is_boulder = boulder_context or sit_start
        source_label = route_number
        if not has_leading_label and not is_boulder and re.fullmatch(r"[1-9]\+?", grade):
            return None
        if re.fullmatch(r"(?:VIII|VII|VI|IV|V)\+?", grade, re.IGNORECASE) and not is_boulder:
            return None
        protection = None
        if not is_boulder:
            if protection_count:
                protection = f"{protection_count} protection points"
            elif protection_words_match:
                protection = protection_words_match.group("protection")
        return make_route_candidate(
            job,
            page,
            entity_type="boulder_problem" if is_boulder else "sport_route",
            name=name,
            grade=grade,
            source_text=cleaned,
            confidence=0.76 if is_boulder else 0.74,
            length=length,
            length_raw=length_match.group("length") if length_match else None,
            protection=protection,
            protection_count=int(protection_count) if protection_count is not None else None,
            raw_protection_text=protection_count,
            source_label=source_label,
            sit_start=True if sit_start else None,
        )

    sport_match = re.search(
        rf"^(?P<name>.+?)\s+(?P<grade>{FRENCH_SPORT_GRADE_RE})(?=\s|$)(?:\s+{LENGTH_RE})?(?:\s+(?P<protection>.*(?:bolt|bolts|anchor|lower-off|lower off|trad|gear).*))?$",
        numbered,
        re.IGNORECASE,
    )
    font_match = re.search(
        rf"^(?P<name>.+?)\s+(?P<grade>{font_grade_re})(?=\s|$)(?:\s+{LENGTH_RE})?",
        numbered,
    )

    if font_match and (boulder_context or re.search(r"\b(?:bloco|bloc|boulder|sit start|assis|traverse|travessia|cs)\b", cleaned, re.IGNORECASE)):
        name = font_match.group("name").strip(" -:;,")
        length = normalize_length(font_match.groupdict().get("length"))
        return make_route_candidate(
            job,
            page,
            entity_type="boulder_problem",
            name=name,
            grade=font_match.group("grade"),
            source_text=cleaned,
            confidence=0.72,
            length=length,
            length_raw=font_match.groupdict().get("length"),
        )

    if sport_match:
        name = sport_match.group("name").strip(" -:;,")
        length = normalize_length(sport_match.groupdict().get("length"))
        protection = sport_match.groupdict().get("protection")
        if not has_leading_label and re.fullmatch(r"[1-9]\+?", sport_match.group("grade")):
            return None
        return make_route_candidate(
            job,
            page,
            entity_type="sport_route",
            name=name,
            grade=sport_match.group("grade"),
            source_text=cleaned,
            confidence=0.7,
            length=length,
            length_raw=sport_match.groupdict().get("length"),
            protection=protection,
        )

    return None


def extract_named_prose_route_candidates(job: IngestionJob, page: PageArtifact) -> list[dict[str, Any]]:
    pattern = re.compile(
        rf"\b(?:via|route)\s+"
        rf"(?P<name>[^\r\n.!?;:()]{{1,120}}?)\s*"
        rf"\(\s*(?P<grade>{FRENCH_SPORT_GRADE_RE})\s*\)",
        re.IGNORECASE,
    )
    candidates: list[dict[str, Any]] = []
    for match in pattern.finditer(page.text_content or ""):
        name = match.group("name").strip().strip("\"'“”‘’«»").strip()
        grade = match.group("grade")
        # A bare number may be a reference rather than a climbing grade;
        # require a letter grade and a printed proper name in narrative prose.
        if not name[:1].isupper() or not re.search(r"[abc]", grade, re.IGNORECASE):
            continue
        candidate = make_route_candidate(
            job, page,
            entity_type="sport_route",
            name=name,
            grade=grade,
            # Preserve the printed name, grade and punctuation as evidence.
            source_text=match.group(0),
            confidence=0.68,
        )
        if candidate:
            candidates.append(candidate)
    return candidates


def extract_named_boulder_variant_candidates(job: IngestionJob, page: PageArtifact) -> list[dict[str, Any]]:
    pattern = re.compile(
        rf"\b(?P<start>stand(?:ing)?|sit(?:ting)?)[ -]+start\b"
        rf"[^.!?;]{{0,400}}?\b(?:is|goes\s+at|graded|rated)\s+"
        rf"(?P<grade>{FONT_GRADE_RE}|{HUECO_GRADE_RE})\s+"
        rf"(?:and\s+)?(?:is\s+)?(?:called|named)\s+"
        rf"(?P<name>[^.!?;]{{1,120}}?)(?=[.!?;]|$)",
        re.IGNORECASE,
    )
    candidates: list[dict[str, Any]] = []
    for match in pattern.finditer(page.text_content or ""):
        name = re.sub(r"\s+", " ", match.group("name")).strip().strip("\"'“”‘’")
        candidate = make_route_candidate(
            job, page,
            entity_type="boulder_problem",
            name=name,
            grade=match.group("grade"),
            source_text=match.group(0),
            confidence=0.68,
            sit_start=match.group("start").lower().startswith("sit"),
        )
        if candidate:
            candidates.append(candidate)
    return candidates


def extract_rendered_table_candidates(job: IngestionJob, page: PageArtifact, *, boulder_context: bool) -> list[dict[str, Any]]:
    tables = page.artifact.get("tables") if isinstance(page.artifact, dict) else None
    if not isinstance(tables, list):
        return []

    candidates: list[dict[str, Any]] = []
    table_text = "\n".join(
        _table_row_text(row)
        for table in tables
        if isinstance(table, dict)
        for row in table.get("rows", [])
        if isinstance(row, dict)
    )
    table_boulder_context = boulder_context or page_has_boulder_context(table_text)

    for table in tables:
        if not isinstance(table, dict):
            continue
        rows = table.get("rows") if isinstance(table.get("rows"), list) else []
        headers = _candidate_table_headers(table)
        grade_columns = _table_grade_columns(table, headers)
        for row_index, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            provenance = _table_provenance(table, row, row_index)
            for group_index, group in enumerate(_table_row_groups(row, headers=headers, grade_columns=grade_columns)):
                source_text = str(group.get("sourceText") or _table_row_text(row))
                if isinstance(group.get("line"), str):
                    candidate = extract_route_candidate(
                        job,
                        page,
                        group["line"],
                        boulder_context=table_boulder_context,
                    )
                else:
                    grade = str(group.get("grade") or "")
                    sit_start = bool(group.get("sitStart"))
                    explicit_entity_type = group.get("routeEntityType")
                    if explicit_entity_type in {"sport_route", "boulder_problem"}:
                        entity_type = str(explicit_entity_type)
                    else:
                        is_boulder = (
                            table_boulder_context
                            or bool(group.get("isBoulder"))
                            or sit_start
                            or bool(re.fullmatch(r"(?:VIII|VII|VI|IV|V)\+?", grade, re.IGNORECASE))
                        )
                        entity_type = "boulder_problem" if is_boulder else "sport_route"
                    is_boulder = entity_type == "boulder_problem"
                    candidate = make_route_candidate(
                        job,
                        page,
                        entity_type=entity_type,
                        name=str(group.get("name") or ""),
                        grade=grade,
                        source_text=source_text,
                        confidence=0.7 if is_boulder else 0.66,
                        protection=str(group.get("protection")) if group.get("protection") is not None else None,
                        protection_count=int(group["protectionCount"]) if isinstance(group.get("protectionCount"), int) else None,
                        raw_protection_text=str(group.get("rawProtectionText")) if group.get("rawProtectionText") is not None else None,
                        source_label=str(group.get("label")) if group.get("label") is not None else None,
                        sit_start=True if sit_start else None,
                    )
                if candidate:
                    if table.get("kind") == "qualified_region_table":
                        identity = {"tableKey": table.get("renderedTableKey"), "rowIndex": row.get("rowIndex", row_index), "groupIndex": group_index}
                        candidate["normalized_payload"]["tableCellIdentity"] = identity
                        candidate["dedupe_key"] += ":table:" + str(identity["tableKey"]) + ":" + str(identity["rowIndex"]) + ":" + str(group_index)
                    if isinstance(group.get("tableContext"), dict) and group["tableContext"]:
                        candidate.setdefault("normalized_payload", {})["tableContext"] = group["tableContext"]
                        candidate["raw_payload"]["tableContext"] = group["tableContext"]
                        sector_name = group["tableContext"].get("subsector")
                        if sector_name:
                            candidate["raw_payload"]["sectorName"] = {"value": sector_name,
                                "citations": candidate["source_citations"]}
                            candidate["normalized_payload"]["sectorName"] = sector_name
                        if group["tableContext"].get("gradeVariants"):
                            candidate["raw_payload"].pop("gradeSystem", None)
                            candidate["normalized_payload"].pop("gradeSystem", None)
                    candidates.append(_with_table_provenance(candidate, provenance))

    return candidates


def extract_multipitch_candidate(job: IngestionJob, page: PageArtifact, lines: list[str], start_index: int) -> dict[str, Any] | None:
    header = lines[start_index].strip()
    header_match = re.search(rf"^(?P<name>.+?)\s+(?P<grade>{FRENCH_SPORT_GRADE_RE})\s+(?P<pitches>\d+)\s*pitches?\b", header, re.IGNORECASE)
    if not header_match:
        return None

    pitch_payloads: list[dict[str, Any]] = []
    for line in lines[start_index + 1 : start_index + 8]:
        pitch_match = re.search(
            rf"^P(?P<number>\d+)\s+(?P<grade>{FRENCH_SPORT_GRADE_RE})(?:\s+{LENGTH_RE})?(?:\s+(?P<description>.+))?$",
            line.strip(),
            re.IGNORECASE,
        )
        if not pitch_match:
            continue
        length = normalize_length(pitch_match.groupdict().get("length"))
        pitch_payload: dict[str, Any] = {
            "pitchNumber": field(job, page, int(pitch_match.group("number")), line, 0.8),
            "grade": field(job, page, pitch_match.group("grade").lower(), line, 0.8),
        }
        if length is not None:
            pitch_payload["lengthMeters"] = field(job, page, length, line, 0.7, raw=pitch_match.group("length"))
        if pitch_match.groupdict().get("description"):
            pitch_payload["description"] = field(job, page, pitch_match.group("description").strip(), line, 0.55)
        pitch_payloads.append(pitch_payload)

    name = header_match.group("name").strip(" -:;")
    payload = {
        "entityType": "multipitch_route",
        "name": field(job, page, name, header, 0.7),
        "grade": field(job, page, header_match.group("grade").lower(), header, 0.8),
        "gradeSystem": "french_sport",
        "pitches": pitch_payloads,
    }
    return {
        "entity_type": "multipitch_route",
        "display_name": name,
        "raw_payload": payload,
        "normalized_payload": {"gradeSystem": "french_sport", "pitchCount": len(pitch_payloads) or int(header_match.group("pitches"))},
        "source_citations": [citation(job, page, header, 0.7)],
        "confidence": 0.68 if pitch_payloads else 0.55,
        "dedupe_key": candidate_key("multipitch_route", name, page.page_number),
    }


ACCESS_OPEN_RE = re.compile(
    r"\b(?:no\s+restrictions?|access\s+(?:is\s+)?open|acesso\s+livre|sem\s+restri(?:ç(?:ão|ões)|c(?:ao|oes)))\b",
    re.IGNORECASE,
)
ACCESS_RESTRICTED_RE = re.compile(
    r"\b(?:closed|banned?|restricted|restrit[oa]s?|interdit[oa]s?|proibid[oa]s?|privad[oa]s?|encerrad[oa]s?)\b",
    re.IGNORECASE,
)
ACCESS_SIGNAL_RE = re.compile(
    r"\b(?:access|accesses|acesso|acessos|gps|coordenad\w*|restri(?:ç(?:ão|ões)|c(?:ao|oes)))\b",
    re.IGNORECASE,
)
HAZARD_SIGNAL_RES = (
    re.compile(r"\b(?:rockfalls?|loose\s+rocks?|danger|dangerous|perigo|queda|alerta|obstruid\w*|desorient\w*)\b", re.IGNORECASE),
    re.compile(r"\bdesmoronamento\w*\b", re.IGNORECASE),
    re.compile(r"\bm[aá]\s+qualidade\s+da\s+rocha\b", re.IGNORECASE),
    re.compile(r"\brocha\b[^.!?]{0,120}\bquebradi[cç][oa]s?\b", re.IGNORECASE),
    re.compile(r"\bprote[cç][aã]o\b[^.!?]{0,180}\b(?:escass[oa]s?|espa[cç]ad[oa]s?)\b", re.IGNORECASE),
    re.compile(r"\bexposi[cç][aã]o\b", re.IGNORECASE),
)
APPROACH_SIGNAL_RE = re.compile(
    r"\b(?:approach|aproxima\w*|trilhos?|trails?|caminho|seguir|desde|dire[cç][aã]o|estrada)\b",
    re.IGNORECASE,
)
PARKING_SIGNAL_RE = re.compile(
    r"\b(?:parking|park\s+at|trailhead|estacionar(?:-se)?|estacionamento|parar\s+o\s+carro|parque)\b",
    re.IGNORECASE,
)
WEB_NOTE_LABEL_SPLIT_RE = re.compile(
    r"\s+(?=(?:Condi[cç][aã]o\s+das\s+ancoragens|Altura\s+das\s+vias|Restri[cç][oõ]es|Outros\s+coment[aá]rios)\b)",
)
WEB_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-ZÀ-ÖØ-Þ0-9])")


def _has_hazard_signal(value: str) -> bool:
    return any(pattern.search(value) for pattern in HAZARD_SIGNAL_RES)


def _candidate_text_lines(page: PageArtifact, text: str) -> list[str]:
    artifact = page.artifact if isinstance(page.artifact, dict) else {}
    region_set = artifact.get("ocrRegionSet")
    if isinstance(region_set, dict):
        # A row spanning two independent table panels is not a prose route
        # heading. Qualified cells have their own column-aware extraction path.
        text = "\n".join(str(region.get("admittedText") or "")
                         for region in region_set.get("regions", [])
                         if region.get("ordinaryProse") and region.get("role") == "text")
    raw_lines = [line.strip() for line in text.splitlines() if line.strip()]
    source = artifact.get("source") if isinstance(artifact.get("source"), dict) else {}
    if source.get("kind") != "web_snapshot":
        return raw_lines

    lines: list[str] = []
    for raw_line in raw_lines:
        labeled_parts = [part.strip() for part in WEB_NOTE_LABEL_SPLIT_RE.split(raw_line) if part.strip()]
        for part in labeled_parts:
            should_split_sentences = len(part) >= 360 or bool(
                re.match(r"Outros\s+coment[aá]rios\b", part, re.IGNORECASE)
            )
            if not should_split_sentences:
                lines.append(part)
                continue
            sentences = [sentence.strip() for sentence in WEB_SENTENCE_SPLIT_RE.split(part) if sentence.strip()]
            lines.extend(sentences if len(sentences) > 1 else [part])
    return lines


def extract_note_candidate(job: IngestionJob, page: PageArtifact, line: str) -> dict[str, Any] | None:
    cleaned = line.strip()
    lowered = cleaned.lower()
    if len(cleaned) < 12:
        return None
    if ROUTE_TABLE_LINE_RE.search(cleaned):
        return None
    if re.search(
        r"\b(?:quem\s+somos|escalador(?:a)?\s+desde\s*\d*|licenciad[oa]|sele[cç][aã]o\s+nacional|competiu|campe[aã]|instagram|youtube)\b",
        lowered,
        re.IGNORECASE,
    ):
        return None

    coordinate_match = re.search(r"\bGPS\b|[-+]?\d{1,2}\.\d{4,}\s*,\s*[-+]?\d{1,3}\.\d{4,}", cleaned, re.IGNORECASE)
    access_signal = bool(ACCESS_SIGNAL_RE.search(cleaned) or ACCESS_OPEN_RE.search(cleaned) or ACCESS_RESTRICTED_RE.search(cleaned))
    hazard_signal = _has_hazard_signal(cleaned)
    approach_signal = bool(APPROACH_SIGNAL_RE.search(cleaned))
    parking_signal = bool(PARKING_SIGNAL_RE.search(cleaned))

    if access_signal or hazard_signal or approach_signal or parking_signal or coordinate_match:
        if access_signal or coordinate_match:
            if ACCESS_OPEN_RE.search(cleaned):
                status = "open"
            elif ACCESS_RESTRICTED_RE.search(cleaned):
                status = "restricted"
            else:
                status = "unknown"
            entity_type = "access_note"
            payload = {
                "entityType": entity_type,
                "status": field(job, page, status, cleaned, 0.7),
                "note": field(job, page, cleaned, cleaned, 0.72),
            }
            if coordinate_match:
                payload["locationText"] = field(job, page, cleaned, cleaned, 0.68)
            confidence = 0.72
        elif hazard_signal:
            entity_type = "hazard_note"
            payload = {
                "entityType": entity_type,
                "severity": field(job, page, "unknown", cleaned, 0.55),
                "note": field(job, page, cleaned, cleaned, 0.72),
            }
            confidence = 0.72
        elif approach_signal:
            entity_type = "approach"
            payload = {
                "entityType": entity_type,
                "description": field(job, page, cleaned, cleaned, 0.65),
            }
            confidence = 0.65
        elif parking_signal:
            entity_type = "parking"
            payload = {
                "entityType": entity_type,
                "description": field(job, page, cleaned, cleaned, 0.65),
            }
            confidence = 0.65
        else:
            entity_type = "approach"
            payload = {
                "entityType": entity_type,
                "description": field(job, page, cleaned, cleaned, 0.65),
            }
            confidence = 0.65

        return {
            "entity_type": entity_type,
            "display_name": cleaned[:80],
            "raw_payload": payload,
            "normalized_payload": {},
            "source_citations": [citation(job, page, cleaned, confidence)],
            "confidence": confidence,
            "dedupe_key": candidate_key(entity_type, cleaned[:80], page.page_number),
        }

    return None


def _safety_warnings_from_text(value: str) -> list[str]:
    warnings: list[str] = []
    for match in ROUTE_SAFETY_WARNING_RE.finditer(value):
        warning = match.group(0).rstrip("!").upper()
        if warning not in warnings:
            warnings.append(warning)
    return warnings


def _citation_source_texts(value: Any) -> list[str]:
    if isinstance(value, dict):
        texts: list[str] = []
        citation_value = value.get("citation")
        if isinstance(citation_value, dict) and isinstance(
            citation_value.get("sourceText"), str
        ):
            texts.append(citation_value["sourceText"])
        for child in value.values():
            texts.extend(_citation_source_texts(child))
        return texts
    if isinstance(value, list):
        texts = []
        for child in value:
            texts.extend(_citation_source_texts(child))
        return texts
    return []


def _append_unique(values: list[str], additions: list[str]) -> list[str]:
    merged = list(values)
    for value in additions:
        if value not in merged:
            merged.append(value)
    return merged


def _candidate_field_texts(candidate: dict[str, Any], field_name: str) -> list[str]:
    raw_payload = candidate.get("raw_payload")
    if not isinstance(raw_payload, dict):
        return []

    field_value = raw_payload.get(field_name)
    values: list[str] = []
    if isinstance(field_value, dict):
        for key in ("value", "raw"):
            value = field_value.get(key)
            if isinstance(value, (str, int, float)):
                text = str(value).strip()
                if text and text not in values:
                    values.append(text)
    elif isinstance(field_value, (str, int, float)):
        text = str(field_value).strip()
        if text:
            values.append(text)
    return values


def _route_candidate_name_texts(candidate: dict[str, Any]) -> list[str]:
    names = _candidate_field_texts(candidate, "name")
    display_name = candidate.get("display_name")
    if isinstance(display_name, str):
        cleaned = display_name.strip()
        if cleaned and cleaned not in names:
            names.append(cleaned)
    return names


def _row_text_has_label(row_text: str, label: str) -> bool:
    if re.fullmatch(r"\d{1,3}", label):
        return bool(re.search(rf"(?<!\d){re.escape(label)}(?!\d)", row_text))
    return label.casefold() in row_text.casefold()


def _row_text_matches_route_candidate(row_text: str, candidate: dict[str, Any]) -> bool:
    row_key = row_text.casefold()
    names = _route_candidate_name_texts(candidate)
    if not names or not any(name.casefold() in row_key for name in names):
        return False

    labels = _candidate_field_texts(candidate, "sourceLabel")
    if labels and not any(_row_text_has_label(row_text, label) for label in labels):
        return False

    grades = _candidate_field_texts(candidate, "grade")
    if grades and not any(grade.casefold() in row_key for grade in grades):
        return False

    return True


def _matching_route_table_rows(candidate: dict[str, Any], page: PageArtifact) -> list[dict[str, Any]]:
    if candidate.get("entity_type") not in {
        "sport_route",
        "boulder_problem",
        "multipitch_route",
    }:
        return []

    artifact = page.artifact if isinstance(page.artifact, dict) else {}
    tables = artifact.get("tables") if isinstance(artifact.get("tables"), list) else []
    rows: list[dict[str, Any]] = []
    for table in tables:
        if not isinstance(table, dict):
            continue
        identity = candidate.get("normalized_payload", {}).get("tableCellIdentity")
        if identity and table.get("renderedTableKey") != identity["tableKey"]:
            continue
        table_rows = table.get("rows") if isinstance(table.get("rows"), list) else []
        for row in table_rows:
            if not isinstance(row, dict):
                continue
            if identity and row.get("rowIndex") != identity["rowIndex"]:
                continue
            row_text = _table_row_full_text(row)
            if row_text and _row_text_matches_route_candidate(row_text, candidate):
                rows.append(row)
    return rows


def _table_row_grade_for_candidate(candidate: dict[str, Any], row: dict[str, Any]) -> str | None:
    labels = _candidate_field_texts(candidate, "sourceLabel")
    names = _route_candidate_name_texts(candidate)

    for value in _table_row_values(row):
        text = value.strip()
        if not text:
            continue
        if any(text.strip(" .):-").casefold() == label.casefold() for label in labels):
            continue

        grade_source = text
        for name in names:
            name_index = grade_source.casefold().find(name.casefold())
            if name_index >= 0:
                grade_source = grade_source[name_index + len(name) :]
                break
        if not grade_source.strip():
            continue

        grade, _sit_start = _grade_from_table_cell(grade_source)
        if grade:
            return grade

    row_text = _table_row_full_text(row)
    for name in names:
        name_index = row_text.casefold().find(name.casefold())
        if name_index < 0:
            continue
        grade, _sit_start = _grade_from_table_cell(row_text[name_index + len(name) :])
        if grade:
            return grade
    return None


def _route_table_row_source_texts(candidate: dict[str, Any], page: PageArtifact) -> list[str]:
    source_texts: list[str] = []
    for row in _matching_route_table_rows(candidate, page):
        source_texts = _append_unique(source_texts, [_table_row_full_text(row)])
    return source_texts


def _apply_boulder_table_grade_from_provenance(job: IngestionJob, page: PageArtifact, candidate: dict[str, Any]) -> None:
    if candidate.get("entity_type") != "boulder_problem":
        return
    if candidate.get("normalized_payload", {}).get("tableCellIdentity") or candidate.get("normalized_payload", {}).get("tableContext", {}).get("gradeVariants"):
        # The qualified group already read its own grade cell. A blank or
        # unsupported value must not borrow a neighboring panel's grade.
        return
    raw_payload = candidate.get("raw_payload")
    if not isinstance(raw_payload, dict) or _candidate_field_texts(candidate, "grade"):
        return

    for row in _matching_route_table_rows(candidate, page):
        raw_grade = _table_row_grade_for_candidate(candidate, row)
        if not raw_grade:
            continue
        source_text = _table_row_full_text(row)
        raw_payload["grade"] = field(job, page, normalize_grade(raw_grade, boulder=True), source_text, 0.72, raw=raw_grade)
        raw_payload["gradeSystem"] = "hueco_boulder" if re.fullmatch(HUECO_GRADE_RE,raw_grade,re.IGNORECASE) else "font_boulder"
        return


def _apply_route_table_row_provenance(job: IngestionJob, page: PageArtifact, candidate: dict[str, Any]) -> None:
    source_texts = _route_table_row_source_texts(candidate, page)
    if not source_texts:
        return

    source_citations = candidate.get("source_citations")
    if not isinstance(source_citations, list):
        source_citations = []
        candidate["source_citations"] = source_citations

    existing_source_texts = [
        citation_value.get("sourceText")
        for citation_value in source_citations
        if isinstance(citation_value, dict) and isinstance(citation_value.get("sourceText"), str)
    ]
    confidence = candidate.get("confidence")
    citation_confidence = float(confidence) if isinstance(confidence, (int, float)) else 0.7
    for source_text in source_texts:
        if source_text not in existing_source_texts:
            source_citations.append(citation(job, page, source_text, citation_confidence))
            existing_source_texts.append(source_text)


def _apply_route_safety_warnings(candidate: dict[str, Any]) -> None:
    if candidate.get("entity_type") not in {
        "sport_route",
        "boulder_problem",
        "multipitch_route",
    }:
        return

    source_texts: list[str] = []
    for citation_value in candidate.get("source_citations") or []:
        if isinstance(citation_value, dict) and isinstance(
            citation_value.get("sourceText"), str
        ):
            source_texts.append(citation_value["sourceText"])
    source_texts.extend(_citation_source_texts(candidate.get("raw_payload")))

    warnings: list[str] = []
    for source_text in source_texts:
        warnings = _append_unique(warnings, _safety_warnings_from_text(source_text))
    if not warnings:
        return

    normalized_payload = candidate.setdefault("normalized_payload", {})
    existing = normalized_payload.get("safetyWarnings")
    existing_warnings = (
        [warning for warning in existing if isinstance(warning, str)]
        if isinstance(existing, list)
        else []
    )
    normalized_payload["safetyWarnings"] = _append_unique(existing_warnings, warnings)


def _project_placeholder_name_from_table_row(row: dict[str, Any]) -> tuple[str, str] | None:
    cells = row.get("cells") if isinstance(row.get("cells"), list) else []
    label: str | None = None
    raw_name: str | None = None

    for cell in cells:
        if not isinstance(cell, dict):
            continue
        text = _table_cell_text(cell)
        if not text:
            continue
        column_index = cell.get("columnIndex")
        if column_index == 0:
            label = _normalize_table_label(text)
        elif column_index == 1 and _is_project_placeholder_route_name(text):
            raw_name = text

    if label and raw_name:
        return label, raw_name

    values = _table_row_values(row)
    if len(values) < 2:
        return None
    fallback_label = _normalize_table_label(values[0])
    if fallback_label and _is_project_placeholder_route_name(values[1]):
        return fallback_label, values[1].strip()
    return None


def extract_project_placeholder_boulder_candidates(job: IngestionJob, page: PageArtifact) -> list[dict[str, Any]]:
    artifact = page.artifact if isinstance(page.artifact, dict) else {}
    tables = artifact.get("tables") if isinstance(artifact.get("tables"), list) else []
    candidates: list[dict[str, Any]] = []

    for table in tables:
        if not isinstance(table, dict):
            continue
        rows = table.get("rows") if isinstance(table.get("rows"), list) else []
        for row in rows:
            if not isinstance(row, dict):
                continue
            placeholder = _project_placeholder_name_from_table_row(row)
            if placeholder is None:
                continue
            source_text = _table_row_full_text(row)
            if not ROUTE_SAFETY_WARNING_RE.search(source_text):
                continue

            label, raw_name = placeholder
            display_name = raw_name.rstrip(".")
            confidence = 0.76
            raw_payload = {
                "name": field(job, page, display_name, source_text, confidence, raw=raw_name),
                "sourceLabel": field(job, page, label, source_text, confidence),
                "gradeSystem": "font_boulder",
            }
            candidates.append(
                {
                    "entity_type": "boulder_problem",
                    "display_name": display_name,
                    "raw_payload": raw_payload,
                    "normalized_payload": {
                        "name": display_name,
                        "safetyWarnings": ["EXPO"],
                        "extractionSubsource": "rendered_table_project_placeholder",
                    },
                    "source_citations": [citation(job, page, source_text, confidence)],
                    "confidence": confidence,
                    "dedupe_key": candidate_key("boulder_problem", display_name, page.page_number),
                }
            )

    return candidates


def _is_reviewable_project_placeholder_candidate(candidate: dict[str, Any]) -> bool:
    normalized_payload = candidate.get("normalized_payload")
    return (
        isinstance(normalized_payload, dict)
        and normalized_payload.get("extractionSubsource") == "rendered_table_project_placeholder"
    )


def extract_labeled_route_candidate(job: IngestionJob, page: PageArtifact, line: str, *, boulder_context: bool) -> dict[str, Any] | None:
    parts = line.strip().strip("|").split("|")
    if len(parts) < 2:
        return None
    headers: list[str] = []
    cells: list[dict[str, Any]] = []
    for part in parts:
        header, separator, value = part.partition(":")
        normalized_header = _normalized_table_header(header)
        if not separator or not normalized_header or normalized_header in headers:
            return None
        headers.append(normalized_header)
        cells.append({"text": value.strip()})

    source_text = line.strip()
    group = _semantic_table_row_group({"text": source_text, "cells": cells}, headers)
    if group is None:
        return None
    grade = str(group.get("grade") or "")
    is_boulder = (
        boulder_context
        or bool(group.get("sitStart"))
        or bool(re.fullmatch(r"(?:VIII|VII|VI|IV|V)\+?", grade, re.IGNORECASE))
        or bool(re.fullmatch(FONT_GRADE_RE, grade) and re.search(r"[A-C]", grade))
    )
    entity_type = group.get("routeEntityType") or ("boulder_problem" if is_boulder else "sport_route")
    candidate = make_route_candidate(
        job, page,
        entity_type=entity_type,
        name=group["name"],
        grade=group.get("grade"),
        source_text=source_text,
        confidence=0.7 if entity_type == "boulder_problem" else 0.66,
        source_label=group.get("label"),
        sit_start=True if group.get("sitStart") else None,
        protection=group.get("protection"),
        protection_count=group.get("protectionCount"),
        raw_protection_text=group.get("rawProtectionText"),
    )
    if candidate and group.get("tableContext"):
        candidate["normalized_payload"]["tableContext"] = group["tableContext"]
        candidate["raw_payload"]["tableContext"] = group["tableContext"]
        sector_name = group["tableContext"].get("subsector")
        if sector_name:
            candidate["raw_payload"]["sectorName"] = {"value": sector_name, "citations": candidate["source_citations"]}
            candidate["normalized_payload"]["sectorName"] = sector_name
    return candidate


def _annotated_route_grade_variants(value: str) -> list[tuple[str, str]]:
    parts = value.split("/")
    if len(parts) < 2:
        return []
    variants: list[tuple[str, str]] = []
    annotated = False
    for part in parts:
        match = re.fullmatch(
            rf"\s*(?P<grade>{FONT_GRADE_RE}|{HUECO_GRADE_RE})\s*(?P<note>\([^()\r\n]+\))?\s*",
            part,
            re.IGNORECASE,
        )
        if not match or is_project_grade(match.group("grade")):
            return []
        annotated = annotated or match.group("note") is not None
        variants.append((part.strip(), match.group("grade")))
    return variants if annotated else []


def _expand_annotated_route_grade_candidates(candidate: dict[str, Any]) -> list[dict[str, Any]]:
    if candidate.get("entity_type") not in {"sport_route", "boulder_problem"}:
        return [candidate]
    payload = candidate.get("raw_payload") or {}
    grade_field = payload.get("grade")
    if not isinstance(grade_field, dict) or not isinstance(grade_field.get("raw"), str):
        return [candidate]
    variants = _annotated_route_grade_variants(grade_field["raw"])
    if not variants:
        return [candidate]

    normalized = candidate.get("normalized_payload") or {}
    context = normalized.get("tableContext") or {}
    explicit_type = _semantic_route_entity_type(context.get("style", ""), context.get("type", ""))
    expanded: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for raw, grade in variants:
        entity_type = explicit_type or candidate["entity_type"]
        is_hueco = bool(re.fullmatch(HUECO_GRADE_RE, grade, re.IGNORECASE))
        if is_hueco or (not explicit_type and re.fullmatch(FONT_GRADE_RE, grade) and re.search(r"[A-C]", grade)):
            entity_type = "boulder_problem"
        is_boulder = entity_type == "boulder_problem"
        value = normalize_grade(grade, boulder=is_boulder)
        if (entity_type, value) in seen:
            continue
        seen.add((entity_type, value))
        grade_system = "hueco_boulder" if is_hueco else "font_boulder" if is_boulder else "french_sport"
        variant = dict(candidate)
        variant["entity_type"] = entity_type
        # Keep the original printed row/record and its source binding in every
        # citation. A normalized grade plus a name is not a supporting quote.
        variant["raw_payload"] = {**payload, "entityType": entity_type, "gradeSystem": grade_system,
                                  "grade": {**grade_field, "raw": raw, "value": value}}
        variant["normalized_payload"] = {**normalized, "gradeSystem": grade_system}
        expanded.append(variant)
    return expanded


def extract_candidates(job: IngestionJob, page: PageArtifact) -> list[dict[str, Any]]:
    text = page.text_content or ""
    lines = _candidate_text_lines(page, text)
    candidates: dict[str, dict[str, Any]] = {}
    boulder_context = page_has_boulder_context(text)
    sector_list_context = page_has_sector_list_context(text)
    sector_header_crag_name = sector_list_header_crag_name(text)
    is_web = isinstance(page.artifact, dict) and page.artifact.get("source", {}).get("kind") == "web_snapshot"

    for index, line in enumerate(lines):
        # Web prose is classified with full context by two source-bound passes.
        # A keyword or number in prose cannot establish a route, sector or note.
        if is_web:
            continue
        sector = extract_sector_candidate(job, page, line)
        if sector:
            candidates[sector["dedupe_key"]] = sector
            continue

        labeled_sector = extract_labeled_sector_candidate(
            job,
            page,
            line,
            sector_list_context=sector_list_context,
            crag_name=sector_header_crag_name or previous_sector_parent_heading(lines, index),
        )
        if labeled_sector:
            candidates[labeled_sector["dedupe_key"]] = labeled_sector
            continue

        multipitch = extract_multipitch_candidate(job, page, lines, index)
        if multipitch:
            candidates[multipitch["dedupe_key"]] = multipitch
            continue

        route = extract_route_candidate(job, page, line, boulder_context=boulder_context)
        if (
            route
            and route["entity_type"] in {"sport_route", "boulder_problem", "multipitch_route"}
            and "sourceLabel" not in route.get("raw_payload", {})
            and index + 1 < len(lines)
            and re.fullmatch(r"\d{1,3}", lines[index + 1])
        ):
            relabeled_route = extract_route_candidate(job, page, f"{lines[index + 1]} {line}", boulder_context=boulder_context)
            if relabeled_route:
                route = relabeled_route
        if route:
            candidates[route["dedupe_key"]] = route
            continue

        note = extract_note_candidate(job, page, line)
        if note:
            candidates[note["dedupe_key"]] = note

    for route in extract_rendered_table_candidates(job, page, boulder_context=boulder_context):
        existing = candidates.get(route["dedupe_key"])
        if existing is None or (route.get("confidence") or 0) > (existing.get("confidence") or 0):
            candidates[route["dedupe_key"]] = route

    if is_web:
        # Prefer structured tables when their rows are repeated as labeled text.
        existing_names = {
            str(candidate.get("display_name") or "").casefold()
            for candidate in candidates.values()
            if candidate.get("entity_type") in {"sport_route", "boulder_problem", "multipitch_route"}
        }
        for line in lines:
            record = extract_labeled_route_candidate(job, page, line, boulder_context=boulder_context)
            if record and record["display_name"].casefold() not in existing_names:
                candidates[record["dedupe_key"]] = record
                existing_names.add(record["display_name"].casefold())

        for record in extract_named_prose_route_candidates(job, page):
            if record["display_name"].casefold() not in existing_names:
                candidates[record["dedupe_key"]] = record
                existing_names.add(record["display_name"].casefold())

    if boulder_context and not is_web:
        for route in extract_named_boulder_variant_candidates(job, page):
            candidates.setdefault(route["dedupe_key"], route)

    for route in ([] if is_web else extract_reversed_pdf_table_candidates(job, page)):
        existing = candidates.get(route["dedupe_key"])
        if existing is None or (route.get("confidence") or 0) > (existing.get("confidence") or 0):
            candidates[route["dedupe_key"]] = route

    for route in ([] if is_web else extract_project_placeholder_boulder_candidates(job, page)):
        existing = candidates.get(route["dedupe_key"])
        if existing is None:
            candidates[route["dedupe_key"]] = route
            continue
        source_citations = existing.setdefault("source_citations", [])
        if isinstance(source_citations, list):
            existing_source_texts = {
                value.get("sourceText") for value in source_citations if isinstance(value, dict)
            }
            for citation_value in route["source_citations"]:
                if citation_value["sourceText"] not in existing_source_texts:
                    source_citations.append(citation_value)

    filtered_candidates = [
        candidate
        for candidate in candidates.values()
        if not (
            candidate.get("entity_type") in {"sport_route", "boulder_problem", "multipitch_route"}
            and _is_project_placeholder_route_name(str(candidate.get("display_name") or ""))
            and not _is_reviewable_project_placeholder_candidate(candidate)
        )
    ]

    for candidate in filtered_candidates:
        _apply_note_candidate_provenance(job, page, candidate)
        _apply_boulder_table_grade_from_provenance(job, page, candidate)
        _apply_route_table_row_provenance(job, page, candidate)
        _apply_route_safety_warnings(candidate)
        candidate.pop("dedupe_key", None)

    return [
        variant
        for candidate in filtered_candidates
        for variant in _expand_annotated_route_grade_candidates(candidate)
    ]

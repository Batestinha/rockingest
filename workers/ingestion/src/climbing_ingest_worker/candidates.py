from __future__ import annotations

import re
from typing import Any

from .db import IngestionJob
from .parsers import PageArtifact


FRENCH_SPORT_GRADE_RE = r"(?:[1-9][abc](?:\+)?|[1-9])"
FONT_GRADE_RE = r"(?:[1-9][ABC](?:\+)?|[1-9]\+?)"
LENGTH_RE = r"(?P<length>\d+(?:[.,]\d+)?)\s*(?:m|meter|meters|metre|metres)\b"


def citation(job: IngestionJob, page: PageArtifact, source_text: str, confidence: float) -> dict[str, Any]:
    return {
        "sourceDocumentId": job.source_document_id,
        "pageNumber": page.page_number,
        "sourceText": source_text,
        "confidence": confidence,
    }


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


def extract_route_candidate(job: IngestionJob, page: PageArtifact, line: str) -> dict[str, Any] | None:
    cleaned = line.strip()
    if len(cleaned) < 4:
        return None

    numbered = re.sub(r"^\s*(?:\d+|[A-Z])[\).:-]\s*", "", cleaned)
    sport_match = re.search(
        rf"^(?P<name>.+?)\s+(?P<grade>{FRENCH_SPORT_GRADE_RE})(?:\s+{LENGTH_RE})?(?:\s+(?P<protection>.*(?:bolt|bolts|anchor|lower-off|lower off|trad|gear).*))?$",
        numbered,
        re.IGNORECASE,
    )
    font_match = re.search(
        rf"^(?P<name>.+?)\s+(?P<grade>{FONT_GRADE_RE})(?:\s+{LENGTH_RE})?",
        numbered,
    )

    if font_match and re.search(r"\b(?:bloc|boulder|sit start|assis|traverse)\b", cleaned, re.IGNORECASE):
        name = font_match.group("name").strip(" -:;")
        if not name:
            return None
        length = normalize_length(font_match.groupdict().get("length"))
        payload: dict[str, Any] = {
            "entityType": "boulder_problem",
            "name": field(job, page, name, cleaned, 0.72),
            "grade": field(job, page, font_match.group("grade"), cleaned, 0.8),
            "gradeSystem": "font_boulder",
        }
        if length is not None:
            payload["lengthMeters"] = field(job, page, length, cleaned, 0.65, raw=font_match.group("length"))
        return {
            "entity_type": "boulder_problem",
            "display_name": name,
            "raw_payload": payload,
            "normalized_payload": {"gradeSystem": "font_boulder", "lengthMeters": length},
            "source_citations": [citation(job, page, cleaned, 0.72)],
            "confidence": 0.72,
            "dedupe_key": candidate_key("boulder_problem", name, page.page_number),
        }

    if sport_match:
        name = sport_match.group("name").strip(" -:;")
        if not name or len(name) > 90:
            return None
        length = normalize_length(sport_match.groupdict().get("length"))
        protection = sport_match.groupdict().get("protection")
        payload = {
            "entityType": "sport_route",
            "name": field(job, page, name, cleaned, 0.7),
            "grade": field(job, page, sport_match.group("grade").lower(), cleaned, 0.82),
            "gradeSystem": "french_sport",
        }
        if length is not None:
            payload["lengthMeters"] = field(job, page, length, cleaned, 0.65, raw=sport_match.group("length"))
        if protection:
            payload["protection"] = field(job, page, protection.strip(), cleaned, 0.55)
        return {
            "entity_type": "sport_route",
            "display_name": name,
            "raw_payload": payload,
            "normalized_payload": {"gradeSystem": "french_sport", "lengthMeters": length},
            "source_citations": [citation(job, page, cleaned, 0.7)],
            "confidence": 0.7,
            "dedupe_key": candidate_key("sport_route", name, page.page_number),
        }

    return None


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


def extract_note_candidate(job: IngestionJob, page: PageArtifact, line: str) -> dict[str, Any] | None:
    cleaned = line.strip()
    lowered = cleaned.lower()
    if len(cleaned) < 12:
        return None

    if any(keyword in lowered for keyword in ["approach", "access", "parking", "park at", "trailhead", "closed", "ban", "restricted", "rockfall", "loose", "danger"]):
        if any(keyword in lowered for keyword in ["closed", "ban", "restricted", "access"]):
            status = "restricted" if any(keyword in lowered for keyword in ["closed", "ban", "restricted"]) else "unknown"
            entity_type = "access_note"
            payload = {
                "entityType": entity_type,
                "status": field(job, page, status, cleaned, 0.7),
                "note": field(job, page, cleaned, cleaned, 0.72),
            }
            confidence = 0.72
        elif any(keyword in lowered for keyword in ["rockfall", "loose", "danger"]):
            entity_type = "hazard_note"
            payload = {
                "entityType": entity_type,
                "severity": field(job, page, "unknown", cleaned, 0.55),
                "note": field(job, page, cleaned, cleaned, 0.72),
            }
            confidence = 0.72
        elif "approach" in lowered:
            entity_type = "approach"
            payload = {
                "entityType": entity_type,
                "description": field(job, page, cleaned, cleaned, 0.65),
            }
            confidence = 0.65
        elif any(keyword in lowered for keyword in ["parking", "park at", "trailhead"]):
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


def extract_candidates(job: IngestionJob, page: PageArtifact) -> list[dict[str, Any]]:
    text = page.text_content or ""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    candidates: dict[str, dict[str, Any]] = {}

    for index, line in enumerate(lines):
        multipitch = extract_multipitch_candidate(job, page, lines, index)
        if multipitch:
            candidates[multipitch["dedupe_key"]] = multipitch
            continue

        route = extract_route_candidate(job, page, line)
        if route:
            candidates[route["dedupe_key"]] = route
            continue

        note = extract_note_candidate(job, page, line)
        if note:
            candidates[note["dedupe_key"]] = note

    for candidate in candidates.values():
        candidate.pop("dedupe_key", None)

    return list(candidates.values())

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from .candidates import extract_candidates
from .parser_types import IngestionJob, PageArtifact
from .parser_version import DETERMINISTIC_PARSER_VERSION


def _load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as file:
        value = json.load(file)
    if not isinstance(value, dict):
        raise ValueError(f"Fixture {path} must contain a JSON object.")
    return value


def _fixture_paths(paths: list[Path]) -> list[Path]:
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files.extend(sorted(path.glob("*.json")))
        elif path.exists():
            files.append(path)
    return files


def _field_value(payload: dict[str, Any], key: str) -> Any:
    value = payload.get(key)
    if isinstance(value, dict) and "value" in value:
        return value.get("value")
    return value


def _candidate_grade(candidate: dict[str, Any]) -> str | None:
    payload = candidate.get("raw_payload")
    if not isinstance(payload, dict):
        return None
    grade = _field_value(payload, "grade")
    return str(grade) if grade is not None else None


def _normal(value: Any) -> str:
    return " ".join(str(value or "").lower().split())


def _contains_expected(actual: Any, expected: Any) -> bool:
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False
        return all(key in actual and _contains_expected(actual.get(key), value) for key, value in expected.items())
    if isinstance(expected, list):
        if not isinstance(actual, list):
            return False
        for expected_item in expected:
            if not any(_contains_expected(actual_item, expected_item) for actual_item in actual):
                return False
        return True
    return _normal(actual) == _normal(expected)


def _matches(candidate: dict[str, Any], expectation: dict[str, Any]) -> bool:
    entity_type = expectation.get("entityType")
    if entity_type is not None and candidate.get("entity_type") != entity_type:
        return False

    display_name = expectation.get("displayName") or expectation.get("name")
    if display_name is not None and _normal(candidate.get("display_name")) != _normal(display_name):
        return False

    grade = expectation.get("grade")
    if grade is not None and _normal(_candidate_grade(candidate)) != _normal(grade):
        return False

    source_text = expectation.get("sourceTextContains")
    if source_text is not None:
        citations = candidate.get("source_citations")
        if not isinstance(citations, list):
            return False
        haystack = "\n".join(
            str(citation.get("sourceText", ""))
            for citation in citations
            if isinstance(citation, dict)
        )
        if _normal(source_text) not in _normal(haystack):
            return False

    normalized_payload_contains = expectation.get("normalizedPayloadContains")
    if normalized_payload_contains is not None:
        normalized_payload = candidate.get("normalized_payload")
        if not _contains_expected(normalized_payload, normalized_payload_contains):
            return False

    raw_payload_text_contains = expectation.get("rawPayloadTextContains")
    if raw_payload_text_contains is not None:
        raw_payload = candidate.get("raw_payload")
        if not isinstance(raw_payload, dict) or not isinstance(raw_payload_text_contains, dict):
            return False
        for key, expected_text in raw_payload_text_contains.items():
            value = raw_payload.get(key)
            actual_text = value.get("value") if isinstance(value, dict) else value
            if not isinstance(actual_text, str) or _normal(expected_text) not in _normal(actual_text):
                return False

    raw_payload_field_equals = expectation.get("rawPayloadFieldEquals")
    if raw_payload_field_equals is not None:
        raw_payload = candidate.get("raw_payload")
        if not isinstance(raw_payload, dict) or not isinstance(raw_payload_field_equals, dict):
            return False
        if any(not _contains_expected(_field_value(raw_payload, key), value)
               for key, value in raw_payload_field_equals.items()):
            return False

    raw_payload_source_columns = expectation.get("rawPayloadSourceColumns")
    if raw_payload_source_columns is not None:
        raw_payload = candidate.get("raw_payload")
        table_context = raw_payload.get("tableContext") if isinstance(raw_payload, dict) else None
        actual_columns = table_context.get("sourceColumns") if isinstance(table_context, dict) else None
        if actual_columns != raw_payload_source_columns:
            return False

    return True


def _candidate_fingerprint(candidate: dict[str, Any]) -> str:
    normalized = candidate.get("normalized_payload")
    if isinstance(normalized, dict):
        identity = normalized.get("tableCellIdentity")
        if not isinstance(identity, dict):
            identity = normalized
        table_key = identity.get("tableKey")
        row_index = identity.get("rowIndex", normalized.get("renderedTableRowIndex"))
        if isinstance(table_key, str) and table_key and isinstance(row_index, int) and row_index >= 0:
            return f"table:{table_key}:{row_index}"
        if normalized.get("sourceNameState") == "source_placeholder":
            citations = candidate.get("source_citations")
            if isinstance(citations, list):
                source_rows = [str(item.get("sourceText") or "") for item in citations if isinstance(item, dict)]
                if any(source_rows):
                    return "placeholder:" + "|".join(_normal(row) for row in source_rows)
    return "|".join(
        [
            str(candidate.get("entity_type") or ""),
            _normal(candidate.get("display_name")),
            _normal(_candidate_grade(candidate)),
        ]
    )


def _page_from_fixture(fixture: dict[str, Any]) -> PageArtifact:
    page = fixture.get("page") if isinstance(fixture.get("page"), dict) else {}
    return PageArtifact(
        page_number=int(page.get("pageNumber") or 1),
        width=page.get("width") if isinstance(page.get("width"), int) else None,
        height=page.get("height") if isinstance(page.get("height"), int) else None,
        image_storage_path=page.get("imageStoragePath") if isinstance(page.get("imageStoragePath"), str) else None,
        text_content=page.get("text") if isinstance(page.get("text"), str) else "",
        artifact=page.get("artifact") if isinstance(page.get("artifact"), dict) else {},
        source_page_id=page.get("sourcePageId"),
    )


def _job_from_fixture(fixture: dict[str, Any]) -> IngestionJob:
    return IngestionJob(
        run_id=str(fixture.get("ingestionRunId") or "00000000-0000-0000-0000-000000000000"),
        source_document_id=str(fixture.get("sourceDocumentId") or "00000000-0000-0000-0000-000000000000"),
        storage_path=str(fixture.get("storagePath") or "/tmp/fixture"),
        media_type=str(fixture.get("mediaType") or "application/pdf"),
        original_filename=str(fixture.get("originalFilename") or "fixture.pdf"),
    )


def evaluate_fixture(path: Path) -> dict[str, Any]:
    fixture = _load_json(path)
    if fixture.get("schemaVersion") == "extraction-component-fixture.v1":
        from .component_evaluation import evaluate_component
        return {**evaluate_component(fixture, workspace=Path.cwd()), "path": str(path)}
    expected = fixture.get("expected") if isinstance(fixture.get("expected"), dict) else {}
    must_include = expected.get("mustInclude") if isinstance(expected.get("mustInclude"), list) else []
    must_not_include = expected.get("mustNotInclude") if isinstance(expected.get("mustNotInclude"), list) else []
    if not must_include and not must_not_include:
        raise ValueError("Regression fixtures require at least one supported expectation")
    if any(not isinstance(e, dict) or not e.get("entityType") or not any(e.get(k) for k in ("displayName", "grade", "normalizedPayloadContains", "sourceTextContains")) for e in [*must_include,*must_not_include]):
        raise ValueError("Regression fixture contains an empty or unsupported expectation")
    page = _page_from_fixture(fixture)
    if fixture.get("schemaVersion") == "adjudicated-route-fixture.v1":
        from .ocr_adjudication import page_after_adjudication
        regions = page.artifact.get("ocrRegionSet", {}).get("regions")
        if not isinstance(regions, list) or not regions:
            raise ValueError("Production-path fixture requires source-bound region evidence")
        page = page_after_adjudication(page, regions)
    candidates = extract_candidates(_job_from_fixture(fixture), page)
    return evaluate_candidates(fixture, candidates, path=str(path))


def evaluate_candidates(fixture: dict[str, Any], candidates: list[dict], *, path: str = '') -> dict:
    """Trusted oracle, also used outside the container executing candidate code."""
    expected = fixture['expected']
    must_include, must_not_include = expected.get('mustInclude', []), expected.get('mustNotInclude', [])
    if not must_include and not must_not_include:
        raise ValueError('parser_fixture_has_no_expectations')

    # One candidate cannot satisfy several source rows merely because it
    # carries all their citations. Repeated literal '?' rows need distinct
    # route claims even when their names and grades are identical.
    matches = [
        [index for index, candidate in enumerate(candidates) if _matches(candidate, expectation)]
        for expectation in must_include
    ]
    assigned: dict[int, int] = {}

    def assign(expectation_index: int, visited: set[int]) -> bool:
        for candidate_index in matches[expectation_index]:
            if candidate_index in visited:
                continue
            visited.add(candidate_index)
            previous = assigned.get(candidate_index)
            if previous is None or assign(previous, visited):
                assigned[candidate_index] = expectation_index
                return True
        return False

    matched_expectations = {index for index in range(len(must_include)) if assign(index, set())}
    missed = [expectation for index, expectation in enumerate(must_include)
              if index not in matched_expectations]
    unexpected = [
        expectation
        for expectation in must_not_include
        if isinstance(expectation, dict) and any(_matches(candidate, expectation) for candidate in candidates)
    ]
    fingerprints = [_candidate_fingerprint(candidate) for candidate in candidates]
    duplicates = [fingerprint for fingerprint, count in Counter(fingerprints).items() if count > 1]

    return {
        "id": fixture.get("id") or Path(path).stem,
        "partition": fixture.get("partition", "trigger"),
        "path": str(path),
        "ok": not missed and not unexpected and not duplicates,
        "extractedCount": len(candidates),
        "entityTypes": dict(Counter(str(candidate.get("entity_type")) for candidate in candidates)),
        "missedExpected": missed,
        "unexpectedCandidates": unexpected,
        "duplicateFingerprints": duplicates,
    }


def evaluate(paths: list[Path], *, allow_empty: bool = False, require_work_context: bool = False) -> dict[str, Any]:
    from .component_evaluation import require_held_out_polarities
    selected = _fixture_paths(paths)
    require_held_out_polarities([_load_json(path) for path in selected],require_work_context=require_work_context)
    fixtures = [evaluate_fixture(path) for path in selected]
    entity_types: Counter[str] = Counter()
    for fixture in fixtures:
        entity_types.update(fixture["entityTypes"])

    missed_count = sum(len(fixture["missedExpected"]) for fixture in fixtures)
    unexpected_count = sum(len(fixture["unexpectedCandidates"]) for fixture in fixtures)
    duplicate_count = sum(len(fixture["duplicateFingerprints"]) for fixture in fixtures)
    passed = sum(1 for fixture in fixtures if fixture["ok"])

    return {
        "ok": (allow_empty and not fixtures) or (bool(fixtures) and passed == len(fixtures)),
        "parserVersion": DETERMINISTIC_PARSER_VERSION,
        "fixtureCount": len(fixtures),
        "passedFixtures": passed,
        "failedFixtures": len(fixtures) - passed,
        "totals": {
            "missedExpected": missed_count,
            "unexpectedCandidates": unexpected_count,
            "duplicateFingerprints": duplicate_count,
        },
        "entityTypes": dict(entity_types),
        "fixtures": fixtures,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate deterministic parser fixtures.")
    parser.add_argument(
        "--fixtures",
        nargs="+",
        type=Path,
        required=True,
        help="Fixture JSON file(s) or directories containing fixture JSON files.",
    )
    parser.add_argument("--output", type=Path, help="Optional path to write the JSON report.")
    parser.add_argument("--allow-empty", action="store_true", help="Return success when no fixture files exist.")
    parser.add_argument("--require-component-work-context", action="store_true", help="Require confirmed independent source works for component promotion.")
    args = parser.parse_args(argv)

    report = evaluate(args.fixtures, allow_empty=args.allow_empty,require_work_context=args.require_component_work_context)
    output = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(output + "\n", encoding="utf-8")
    print(output)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

"""External deterministic model fixture. The Rockingest controller still owns import and persistence."""
import json
import os
import pathlib
import sys


def main() -> None:
    args = sys.argv[1:]
    output = pathlib.Path(args[args.index("--output-last-message") + 1])
    if "--fail-first-state" in args:
        state = pathlib.Path(args[args.index("--fail-first-state") + 1])
        if state.parent != pathlib.Path("/run/qa-review-state"):
            raise ValueError("The QA fault state must be in its isolated fixture volume")
        try:
            marker = os.open(state, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(marker)
            raise RuntimeError("QA fixture: one deliberate model process failure")
    prompt = sys.stdin.read()
    context, _ = json.JSONDecoder().raw_decode(prompt.split("\nContext JSON:\n", 1)[1])
    reviews = []
    schema = json.loads(pathlib.Path(args[args.index("--output-schema") + 1]).read_text())
    def fill_nullable(value, spec):
        if "$ref" in spec:
            spec = schema["$defs"][spec["$ref"].rsplit("/", 1)[1]]
        if "anyOf" in spec:
            if value is None and any(option.get("type") == "null" for option in spec["anyOf"]):
                return None
            spec = next(option for option in spec["anyOf"] if option.get("type") != "null")
        if isinstance(value, dict):
            return {key: fill_nullable(value.get(key), field) for key, field in spec["properties"].items()}
        if isinstance(value, list):
            return [fill_nullable(item, spec["items"]) for item in value]
        return value
    for page in context["contexts"]:
        text = page.get("text") or page.get("textContent") or page.get("sourceText") or ""
        image = page.get("codexImagePath")
        if image:
            assert pathlib.Path(image).is_file()
        region_set = page.get("pageArtifact", {}).get("ocrRegionSet") or {}
        actions = []
        for region in region_set.get("regions", []):
            assert region.get("admittedText")
            actions.append({"action": "retain", "regionId": region["regionId"],
                            "cropSha256": region["cropSha256"],
                            "reason": "The admitted text matches the synthetic source region."})
        if not ("Moonlit Arete" in text or "Sunlit Slab" in text):
            raise ValueError("Unexpected E2E source content")
        count = page.get("deterministicCandidateCount", 0)
        reviews.append({
            "ingestionRunId": page["ingestionRunId"],
            "sourceDocumentId": page["sourceDocumentId"],
            "sourcePageId": page["sourcePageId"],
            "result": {
                "summary": {"overallAssessment": "Synthetic route evidence matches its source."},
                "findings": [], "deterministicFeedback": [], "warnings": [],
                "passRecommendation": "pass", "ocrActions": actions,
                "candidateAudit": {"deterministicCandidateCount": count,
                    "reviewedCandidateCount": count, "acceptedCandidateCount": count,
                    "suspectCandidateCount": 0, "rejectedCandidateCount": 0},
                "checklist": {"checkedEveryCandidate": True, "checkedPageImage": bool(image),
                    "checkedFalsePositiveRoutes": True, "checkedWrongGrades": True,
                    "checkedMalformedOcr": True, "checkedMissingRows": True,
                    "checkedPlaceholderRows": True},
                "mustReviewCandidateIds": [], "confidence": 1
            }
        })
    assert len(reviews) == 1
    result = reviews[0]["result"]
    del result["candidateAudit"]["deterministicCandidateCount"]
    result["visualReadings"] = []
    result["checklist"]["notes"] = []
    assert "--image" in args and pathlib.Path(args[args.index("--image") + 1]).is_file()
    result = fill_nullable(result, schema)
    fault = args[args.index("--fault") + 1] if "--fault" in args else None
    if fault == "invalid_json":
        output.write_text("{not json")
        return
    if fault == "missing_review":
        result = {}
    elif fault == "wrong_schema":
        result["findings"] = "not an array"
    elif fault == "missing_audit":
        del result["candidateAudit"]
    elif fault == "foreign_candidate":
        result["mustReviewCandidateIds"] = ["foreign-source-candidate"]
    elif fault == "invalid_ocr_binding" and result["ocrActions"]:
        result["ocrActions"][0]["cropSha256"] = "0" * 64
    elif fault == "timeout":
        import time
        time.sleep(1900)
    elif fault == "rate_limit":
        raise RuntimeError("429 subscription rate limit retry-after: 5")
    elif fault == "runtime_unavailable":
        raise RuntimeError("bwrap: Operation not permitted")
    output.write_text(json.dumps(result))


if __name__ == "__main__":
    main()

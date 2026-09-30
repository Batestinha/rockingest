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
    context = json.loads(prompt.split("\nContext JSON:\n", 1)[1])
    reviews = []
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
    output.write_text(json.dumps({"schemaVersion": "codex-runtime-review-import-v1", "reviews": reviews}))


if __name__ == "__main__":
    main()

from __future__ import annotations

import copy
import unittest
from tempfile import TemporaryDirectory

from climbing_ingest_worker.review_response import Fact, ReviewResponseError, validate_response
from pathlib import Path
from unittest.mock import patch
from climbing_ingest_worker.codex_environment import codex_review_exec_args
from climbing_ingest_worker.codex_review import _coerce_auto_review_records, UnboundReviewFactError, auto_review_once


def response():
    return {"summary": {"overallAssessment": "Every candidate matches its source."},
        "findings": [], "deterministicFeedback": [], "warnings": [],
        "passRecommendation": "pass", "mustReviewCandidateIds": [], "confidence": 1,
        "ocrActions": [], "visualReadings": [],
        "candidateAudit": {"reviewedCandidateCount": 1, "acceptedCandidateCount": 1,
            "suspectCandidateCount": 0, "rejectedCandidateCount": 0},
        "checklist": {"checkedEveryCandidate": True, "checkedPageImage": True,
            "checkedFalsePositiveRoutes": True, "checkedWrongGrades": True,
            "checkedMalformedOcr": True, "checkedMissingRows": True,
            "checkedPlaceholderRows": True, "notes": []}}


class StrictResponseTests(unittest.TestCase):
    def setUp(self):
        self.context = {"ingestionRunId": "run", "sourceDocumentId": "document", "sourcePageId": "page",
            "deterministicCandidateCount": 1, "deterministicCandidates": [{"id": "candidate"}], "text": "1 ? 6a"}

    def test_schema_and_image_are_native_codex_inputs(self):
        with TemporaryDirectory() as temporary:
            codex_home=Path(temporary)/"isolated"/"home"/".codex"
            codex_home.mkdir(parents=True)
            args = codex_review_exec_args(["codex"],cwd=Path("/evidence"),output_path=Path("/out"),
                codex_home=codex_home,model="gpt-5.6-luna",
                output_schema=Path("/evidence/schema.json"),images=(Path("/evidence/page.png"),))
        self.assertEqual(args[args.index("--image")+1],"/evidence/page.png")
        self.assertEqual(args[args.index("--output-schema")+1],"/evidence/schema.json")
        self.assertEqual(args[-1],"-")

    def test_unhealthy_runtime_leaves_work_unclaimed(self):
        with patch("climbing_ingest_worker.codex_review.runtime_review_preflight",side_effect=PermissionError), \
             patch("climbing_ingest_worker.codex_review.record_readiness") as readiness, \
             patch("climbing_ingest_worker.codex_review.next_job_id") as next_job:
            result=auto_review_once("postgres://isolated",timeout_seconds=60)
        self.assertEqual(result["action"],"runtime_unavailable")
        next_job.assert_not_called()
        readiness.assert_called_once_with("postgres://isolated",ready=False,error_code="codex_runtime_unavailable")

    def test_missing_audit_or_checklist_never_gets_a_successful_default(self):
        for key in ("candidateAudit", "checklist", "findings", "summary"):
            value = response()
            del value[key]
            with self.subTest(key=key), self.assertRaises(ReviewResponseError):
                validate_response(value, self.context)

    def test_wrong_shape_unknown_identity_and_partial_audits_are_rejected(self):
        for key, value in (("findings", {}), ("sourcePageId", "foreign"),
                           ("mustReviewCandidateIds", ["foreign"]), ("confidence", 2)):
            payload = response()
            payload[key] = value
            with self.subTest(key=key), self.assertRaises(ReviewResponseError):
                validate_response(payload, self.context)
        payload = response()
        payload["candidateAudit"]["reviewedCandidateCount"] = 0
        with self.assertRaises(ReviewResponseError):
            validate_response(payload, self.context)

    def test_valid_negative_verdict_is_completed_review_not_a_technical_failure(self):
        payload = response()
        payload["passRecommendation"] = "fail"
        payload["warnings"] = ["A source-bound correction is required."]
        payload["findings"] = [{"severity":"medium","findingType":"context_gap","entityType":None,
            "evidenceText":"1 unnamed 6a","currentValue":None,"suggestedValue":None,
            "reason":"Check the ambiguous printed name against the source image."}]
        result = validate_response(payload, self.context)
        self.assertEqual(result["passRecommendation"], "fail")
        self.assertEqual(result["candidateAudit"]["deterministicCandidateCount"], 1)

    def test_short_exact_row_and_empty_name_keep_controller_provenance(self):
        fact = {key: None for key in Fact.model_fields}
        fact.update(entityType="boulder_problem", displayName="", sourceText="1 ? 6a")
        payload = response()
        payload["findings"] = [{"severity": "medium", "findingType": "context_gap",
            "entityType": "boulder_problem", "evidenceText": "1 ? 6a", "currentValue": None,
            "suggestedValue": {"expectedFact": fact, "explanation": None}, "reason": "The printed name is blank."}]
        result = validate_response(payload, self.context)
        record = {**self.context, "result": result}
        records, stats = _coerce_auto_review_records([record], [self.context])
        bound = records[0]["result"]["findings"][0]["suggestedValue"]["expectedFact"]
        self.assertEqual(bound["sourcePageId"], "page")
        self.assertEqual(bound["displayName"], "")
        self.assertEqual(stats["synthesizedReviewCount"], 0)
        foreign = copy.deepcopy(record)
        foreign["result"]["findings"][0]["suggestedValue"]["expectedFact"]["sourceText"] = "another page"
        # Even matching provenance identifiers cannot admit foreign source text.
        with self.assertRaises(UnboundReviewFactError):
            _coerce_auto_review_records([foreign], [self.context])


if __name__ == "__main__":
    unittest.main()

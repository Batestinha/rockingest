from __future__ import annotations

import unittest
import os
import inspect
import json
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import MagicMock, patch

from climbing_ingest_worker.db import IngestionJob, _runtime_review_checked_every_candidate
from climbing_ingest_worker.review_response import ReviewResponseError
from climbing_ingest_worker.codex_review import (
    CODEX_REVIEW_PROMPT_VERSION,
    CODEX_REVIEW_PROVIDER,
    DETERMINISTIC_PARSER_VERSION,
    InvalidReviewFactError,
    UnboundReviewFactError,
    _coerce_auto_review_records,
    _codex_exec_failure_flags,
    _manual_review_fallback_for_unbound_findings,
    _normalize_auto_review_records,
    _load_page_rows,
    _run_codex_exec,
    _run_openai_subscription_exec_locked,
    automatic_review_timeout_seconds,
    import_reviews,
    normalize_review_records,
    normalize_review_result,
)
from climbing_ingest_worker.codex_environment import CodexChildProcessConfig


class CodexRuntimeReviewTest(unittest.TestCase):
    def test_automatic_timeout_retries_get_bounded_extra_time(self) -> None:
        self.assertEqual([automatic_review_timeout_seconds(900, n) for n in range(4)],
                         [900, 1200, 1500, 1800])
        self.assertEqual(automatic_review_timeout_seconds(900, True), 900)
        self.assertEqual(automatic_review_timeout_seconds(900, "3"), 900)
        self.assertEqual(automatic_review_timeout_seconds(900, 99), 900)

    def test_startup_failure_flags_never_record_raw_cli_or_credential_material(self) -> None:
        secret = "qualification-dummy-secret-never-record"
        flags = _codex_exec_failure_flags(RuntimeError(
            f"bwrap: creating user namespace: Operation not permitted; private material {secret}"))
        self.assertTrue(flags["permissionDenied"])
        self.assertTrue(flags["sandboxPermission"])
        self.assertTrue(flags["namespaceDenied"])
        self.assertNotIn(secret, json.dumps(flags))
        self.assertTrue(all(type(value) is bool for value in flags.values()))

    def test_startup_failure_flags_distinguish_model_entitlement_from_sandbox_permissions(self) -> None:
        flags = _codex_exec_failure_flags(RuntimeError("The requested model is not supported for this account"))
        self.assertTrue(flags["modelUnavailable"])
        self.assertFalse(flags["permissionDenied"])
        self.assertFalse(flags["sandboxPermission"])
        self.assertFalse(flags["authentication"])

    def test_sandbox_path_flags_classify_only_failure_lines_without_recording_paths(self) -> None:
        private_path = "/tmp/qualification-private-path-never-record"
        flags = _codex_exec_failure_flags(RuntimeError(
            "configured deny paths: /proc/sys /sys/ /tmp/cache\n"
            f"bwrap: Can't mkdir {private_path}: Permission denied"))
        self.assertTrue(flags["sandboxDirectory"])
        self.assertTrue(flags["sandboxTemporaryFilesystem"])
        self.assertFalse(flags["sandboxMount"])
        self.assertFalse(flags["sandboxProcFilesystem"])
        self.assertFalse(flags["sandboxSystemFilesystem"])
        self.assertNotIn(private_path, json.dumps(flags))
        self.assertTrue(all(type(value) is bool for value in flags.values()))
        flags = _codex_exec_failure_flags(RuntimeError(
            "bwrap: Can't bind mount /proc/sys: Permission denied\n"
            "bwrap: Can't bind mount /sys/devices: Operation not permitted"))
        self.assertTrue(flags["sandboxMount"])
        self.assertTrue(flags["sandboxProcFilesystem"])
        self.assertTrue(flags["sandboxSystemFilesystem"])
        self.assertFalse(flags["sandboxTemporaryFilesystem"])

    def test_runtime_review_import_is_append_only(self) -> None:
        method = inspect.getsource(import_reviews)
        self.assertNotIn("DELETE FROM llm_runtime_reviews", method)
        self.assertNotIn("replace", inspect.signature(import_reviews).parameters)

    def test_runtime_review_import_keeps_failed_adjudication_non_blocking(self) -> None:
        database = MagicMock()
        database.write_runtime_review.return_value = "review-1"
        job = IngestionJob("run-1", "document-1", "/evidence/source.png", "image/png", "source.png")
        payload = {
            "ingestionRunId": job.run_id,
            "sourceDocumentId": job.source_document_id,
            "sourcePageId": "page-1",
            "deterministicCandidateCount": 0,
            "result": {
                "summary": {},
                "findings": [],
                "deterministicFeedback": [],
                "warnings": [],
                "ocrActions": [],
            },
        }

        with (
            patch("psycopg.connect", return_value=nullcontext(MagicMock())),
            patch("climbing_ingest_worker.codex_review.Database", return_value=database),
            patch("climbing_ingest_worker.codex_review._load_job_for_review", return_value=job),
            patch(
                "climbing_ingest_worker.ocr_adjudication.persist_page_adjudication",
                side_effect=ValueError("incomplete OCR adjudication"),
            ),
        ):
            with self.assertRaisesRegex(ValueError, "incomplete OCR adjudication"):
                import_reviews("postgresql://fixture", payload)

        self.assertTrue(database.write_runtime_review.call_args.kwargs["staged"])
        database.fail_runtime_review.assert_called_once_with("review-1")
        database.finalize_runtime_review.assert_not_called()

    def test_runtime_review_status_accepts_candidate_checklist_aliases(self) -> None:
        self.assertTrue(_runtime_review_checked_every_candidate({"checkedEveryCandidate": True}))
        self.assertTrue(_runtime_review_checked_every_candidate({"checkedDeterministicCandidates": True}))
        self.assertTrue(_runtime_review_checked_every_candidate({"deterministicCandidatesReviewed": True}))
        self.assertFalse(_runtime_review_checked_every_candidate({"checkedDeterministicCandidates": False}))
        self.assertFalse(_runtime_review_checked_every_candidate({}))

    def test_page_selector_requires_current_parser_version_review(self) -> None:
        class FakeResult:
            def fetchall(self) -> list[dict[str, object]]:
                return []

        class FakeConnection:
            query = ""
            params: list[object] = []

            def execute(self, query: str, params: list[object]) -> FakeResult:
                self.query = query
                self.params = params
                return FakeResult()

        conn = FakeConnection()

        _load_page_rows(
            conn,
            campaign_id="campaign-1",
            ingestion_run_id=None,
            source_document_id=None,
            include_reviewed=False,
            limit=1,
        )

        self.assertIn("rr.deterministic_parser_version = %s", conn.query)
        self.assertIn("JOIN source_pages p ON p.ingestion_run_id = r.id", conn.query)
        self.assertEqual(conn.params, [DETERMINISTIC_PARSER_VERSION, "campaign-1", 1])

    def test_page_selector_targets_the_claimed_job_page_before_limiting(self) -> None:
        class FakeResult:
            def fetchall(self) -> list[dict[str, object]]:
                return []

        class FakeConnection:
            query = ""
            params: list[object] = []

            def execute(self, query: str, params: list[object]) -> FakeResult:
                self.query = query
                self.params = params
                return FakeResult()

        conn = FakeConnection()
        _load_page_rows(
            conn,
            campaign_id=None,
            ingestion_run_id="run-1",
            source_document_id=None,
            include_reviewed=False,
            limit=1,
            source_page_id="page-26",
        )

        self.assertIn("AND source_page_id = %s", conn.query)
        self.assertLess(conn.query.index("AND source_page_id = %s"), conn.query.index("LIMIT %s"))
        self.assertEqual(conn.params, [
            DETERMINISTIC_PARSER_VERSION,
            "run-1",
            "page-26",
            1,
        ])

    def test_normalize_review_result_adds_codex_metadata(self) -> None:
        result = normalize_review_result({
            "provider": "untrusted-provider",
            "model": "untrusted-model",
            "promptVersion": "untrusted-prompt",
            "summary": {"overallAssessment": "Parser missed a route table."},
            "findings": [],
            "deterministicFeedback": [],
            "warnings": [],
            "usage": {
                "tokens": {"inputTokens": 123, "outputTokens": 456},
                "estimatedCost": {"currency": "EUR", "totalCost": 1.23},
            },
        })

        self.assertEqual(result["provider"], "manual-source-review")
        self.assertEqual(result["model"], "unassigned")
        self.assertEqual(result["promptVersion"], CODEX_REVIEW_PROMPT_VERSION)
        self.assertNotIn("usage", result)

    def test_normalize_review_result_coerces_sparse_codex_output(self) -> None:
        result = normalize_review_result({
            "result": {
                "summary": "Page needs manual review.",
                "warnings": "Codex returned a compact review.",
            },
        })

        self.assertEqual(result["summary"]["overallAssessment"], "Page needs manual review.")
        self.assertEqual(result["warnings"], ["Codex returned a compact review."])
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["deterministicFeedback"], [])

    def test_normalize_review_result_coerces_sparse_feedback_items(self) -> None:
        result = normalize_review_result({
            "result": {
                "summary": {},
                "findings": [
                    {
                        "type": "other",
                        "description": "Parser missed a row.",
                    }
                ],
                "deterministicFeedback": [
                    {
                        "problem": "Table orientation caused bad extraction.",
                    }
                ],
            },
        })

        self.assertEqual(result["findings"][0]["findingType"], "other")
        self.assertEqual(result["findings"][0]["evidenceText"], "Parser missed a row.")
        self.assertEqual(result["deterministicFeedback"][0]["component"], "runtime_review")
        self.assertIn("parser rule", result["deterministicFeedback"][0]["suggestedRule"])

    def test_normalize_review_result_downgrades_incidental_visual_caption_findings(self) -> None:
        result = normalize_review_result({
            "result": {
                "summary": {},
                "findings": [
                    {
                        "severity": "medium",
                        "findingType": "context_gap",
                        "evidenceText": "The cover photo has a vertical caption: Via Astrazen 6b.",
                    }
                ],
                "deterministicFeedback": [],
                "warnings": [],
                "passRecommendation": "fail",
            },
        })

        self.assertEqual(result["findings"], [])
        self.assertEqual(result["passRecommendation"], "pass_with_manual_review")
        self.assertIn("Incidental visual caption", result["warnings"][0])

    def test_normalize_review_result_downgrades_ambiguous_map_annotation_findings(self) -> None:
        result = normalize_review_result({
            "result": {
                "summary": {},
                "findings": [
                    {
                        "severity": "low",
                        "findingType": "context_gap",
                        "entityType": "sector",
                        "evidenceText": "Rendered page image shows map labels Entrada, Redil, Central, and Planeta Terra with arrows.",
                    }
                ],
                "deterministicFeedback": [],
                "warnings": [
                    "The additional map labels are treated as ambiguous annotations rather than invalidating deterministic candidates."
                ],
                "passRecommendation": "pass_with_manual_review",
            },
        })

        self.assertEqual(result["findings"], [])
        self.assertEqual(result["passRecommendation"], "pass_with_manual_review")
        self.assertIn("Ambiguous rendered-map annotation", result["warnings"][-1])

    def test_normalize_review_records_requires_page_identity(self) -> None:
        with self.assertRaisesRegex(ValueError, "sourcePageId"):
            normalize_review_records({
                "ingestionRunId": "run-1",
                "sourceDocumentId": "doc-1",
                "summary": {},
                "findings": [],
                "deterministicFeedback": [],
                "warnings": [],
            })

    def test_normalize_review_result_coerces_invalid_finding_type(self) -> None:
        result = normalize_review_result({
            "summary": {},
            "findings": [
                {
                    "severity": "medium",
                    "findingType": "unsupported",
                    "entityType": "sport_route",
                    "evidenceText": "Route table row was skipped.",
                }
            ],
            "deterministicFeedback": [],
            "warnings": [],
        })

        self.assertEqual(result["findings"][0]["findingType"], "context_gap")

    def test_normalize_review_result_discards_unallowlisted_ocr_actions(self) -> None:
        result = normalize_review_result({
            "summary": {},
            "findings": [],
            "deterministicFeedback": [],
            "warnings": [],
            "passRecommendation": "pass",
            "ocrActions": [{
                "action": "retry_with_recipe",
                "regionId": "region-1",
                "cropSha256": "a" * 64,
                "reason": "Try an invented recipe.",
                "recipe": "invented_psm99",
            }],
        })

        self.assertEqual(result["ocrActions"], [])
        self.assertEqual(result["passRecommendation"], "pass_with_manual_review")
        self.assertIn("Discarded 1 unsafe", result["warnings"][-1])

    def test_auto_review_coercion_marks_uncovered_ocr_regions_uncertain(self) -> None:
        context = {
            "ingestionRunId": "run-1",
            "sourceDocumentId": "document-1",
            "sourcePageId": "page-1",
            "pageArtifact": {"ocrRegionSet": {"regions": [{
                "regionId": "region-1",
                "cropSha256": "a" * 64,
            }]}}
        }
        record = {
            "ingestionRunId": "run-1",
            "sourceDocumentId": "document-1",
            "sourcePageId": "page-1",
            "result": normalize_review_result({
                "summary": {}, "findings": [], "deterministicFeedback": [], "warnings": [],
                "passRecommendation": "pass", "ocrActions": []
            })
        }

        with self.assertRaises(ReviewResponseError):
            _coerce_auto_review_records([record], [context])

    def test_auto_review_defers_retry_without_processing_generation(self) -> None:
        context = {
            "ingestionRunId": "run-1", "sourceDocumentId": "document-1",
            "sourcePageId": "page-1", "ocrRetryAvailable": False,
            "pageArtifact": {"ocrRegionSet": {"regions": [{
                "regionId": "region-1", "cropSha256": "a" * 64,
            }]}},
        }
        record = {
            "ingestionRunId": "run-1", "sourceDocumentId": "document-1",
            "sourcePageId": "page-1", "result": {
                "summary": {}, "findings": [], "deterministicFeedback": [], "warnings": [],
                "passRecommendation": "pass", "ocrActions": [{
                    "action": "retry_with_recipe", "regionId": "region-1",
                    "cropSha256": "a" * 64, "reason": "Improve table OCR.",
                    "recipe": "table_rules_contrast_psm6",
                }],
            },
        }
        with self.assertRaises(ReviewResponseError):
            _coerce_auto_review_records([record], [context])

    def test_malformed_auto_review_is_rejected_without_synthetic_import(self) -> None:
        context = {
            "ingestionRunId": "run-1",
            "sourceDocumentId": "document-1",
            "sourcePageId": "page-1",
            "pageArtifact": {"ocrRegionSet": {"regions": [{
                "regionId": "region-1", "cropSha256": "a" * 64,
            }]}},
        }
        with self.assertRaises(ReviewResponseError):
            _normalize_auto_review_records({"reviews": [{"result": {"summary": {}}}]}, [context])

    def test_invalid_visual_reading_is_discarded_with_manual_review(self) -> None:
        result = normalize_review_result({"result": {
            "summary": {}, "findings": [], "deterministicFeedback": [], "warnings": [],
            "passRecommendation": "pass",
            "visualReadings": [{"kind": "invented"}],
        }})
        self.assertEqual(result["visualReadings"], [])
        self.assertEqual(result["passRecommendation"], "pass_with_manual_review")
        self.assertIn("Discarded 1 unsafe", result["warnings"][0])

    def test_auto_review_keeps_source_review_when_one_visual_reading_escapes_crop(self) -> None:
        region = {"regionId": "region-1", "cropSha256": "a" * 64,
                  "boundingBox": {"x": .1, "y": .1, "width": .8, "height": .8}}
        good = {"kind": "attribute", "regionId": "region-1", "cropSha256": "a" * 64,
                "boundingBox": {"x": .2, "y": .2, "width": .3, "height": .3},
                "sourceWording": "granite", "data": {"attribute": "rock", "value": "granite"}}
        bad = {**good, "boundingBox": {"x": 0, "y": 0, "width": .3, "height": .3}}
        context = {"ingestionRunId": "run-1", "sourceDocumentId": "document-1",
                   "sourcePageId": "page-1", "pageArtifact": {"ocrRegionSet": {"regions": [region]}}}
        record = {"ingestionRunId": "run-1", "sourceDocumentId": "document-1",
                  "sourcePageId": "page-1", "result": {
                      "summary": {}, "findings": [], "deterministicFeedback": [], "warnings": [],
                      "passRecommendation": "pass", "visualReadings": [good, bad],
                      "ocrActions": [{"action": "retain", "regionId": "region-1",
                                      "cropSha256": "a" * 64, "reason": "The printed text is legible."}],
                  }}
        with self.assertRaises(ReviewResponseError):
            _coerce_auto_review_records([record], [context])

    def test_auto_review_coercion_replaces_unsafe_action_before_import(self) -> None:
        context = {
            "ingestionRunId": "run-1",
            "sourceDocumentId": "document-1",
            "sourcePageId": "page-1",
            "pageArtifact": {"ocrRegionSet": {"regions": [{
                "regionId": "region-1",
                "cropSha256": "a" * 64,
            }]}},
        }
        record = {
            "ingestionRunId": "run-1",
            "sourceDocumentId": "document-1",
            "sourcePageId": "page-1",
            "result": {
                "summary": {}, "findings": [], "deterministicFeedback": [], "warnings": [],
                "passRecommendation": "pass",
                "ocrActions": [{
                    "action": "retry_with_recipe",
                    "regionId": "region-1",
                    "cropSha256": "a" * 64,
                    "reason": "Try an unsupported recipe.",
                    "recipe": "invented_psm99",
                }],
            },
        }

        with self.assertRaises(ReviewResponseError):
            _coerce_auto_review_records([record], [context])

    def test_final_ocr_decision_unlocks_its_unchanged_visual_crop_in_the_same_review(self) -> None:
        from copy import deepcopy
        region = {"regionId": "region-1", "cropSha256": "a" * 64, "retryCount": 1,
                  "boundingBox": {"x": .1, "y": .1, "width": .8, "height": .8},
                  "adjudication": {"action": "retry_with_recipe", "recipe": "prior-recipe"}}
        reading = {"kind": "attribute", "regionId": "region-1", "cropSha256": "a" * 64,
                   "boundingBox": {"x": .2, "y": .2, "width": .3, "height": .3},
                   "sourceWording": "granite", "data": {"attribute": "rock", "value": "granite"}}
        context = {"ingestionRunId": "run-1", "sourceDocumentId": "document-1", "sourcePageId": "page-1",
                   "pageArtifact": {"ocrRegionSet": {"regions": [region]}}}
        action = {"action": "retain", "regionId": "region-1", "cropSha256": "a" * 64,
                  "reason": "The captured evidence now has a final OCR assessment."}
        record = {"sourcePageId": "page-1", "result": {"summary": {}, "findings": [],
                  "deterministicFeedback": [], "warnings": [], "passRecommendation": "pass",
                  "ocrActions": [action], "visualReadings": [reading]}}
        before = deepcopy(context)
        result, _ = _coerce_auto_review_records([deepcopy(record)], [context])
        self.assertEqual(result[0]["result"]["visualReadings"], [reading])
        self.assertEqual(context, before, "Preflight must not rewrite retained OCR evidence")
        for patch in [{"cropSha256": "b" * 64}, {"boundingBox": {"x": 0, "y": 0, "width": .3, "height": .3}}]:
            invalid = deepcopy(record)
            invalid["result"]["visualReadings"][0].update(patch)
            with self.assertRaisesRegex(ReviewResponseError, "immutable crop binding"):
                _coerce_auto_review_records([invalid], [context])

    def test_a_new_ocr_retry_still_blocks_visual_interpretation(self) -> None:
        from climbing_ingest_worker.ocr_regions import RECIPES
        recipe = next(iter(RECIPES))
        region = {"regionId": "region-1", "cropSha256": "a" * 64,
                  "boundingBox": {"x": .1, "y": .1, "width": .8, "height": .8}}
        context = {"ingestionRunId": "run-1", "sourceDocumentId": "document-1", "sourcePageId": "page-1",
                   "pageArtifact": {"ocrRegionSet": {"regions": [region]}}}
        record = {"sourcePageId": "page-1", "result": {"summary": {}, "findings": [], "deterministicFeedback": [],
                  "warnings": [], "passRecommendation": "pass", "ocrActions": [{"action": "retry_with_recipe",
                    "regionId": "region-1", "cropSha256": "a" * 64, "reason": "Text still needs OCR", "recipe": recipe}],
                  "visualReadings": [{"kind": "attribute", "regionId": "region-1", "cropSha256": "a" * 64,
                    "boundingBox": {"x": .2, "y": .2, "width": .3, "height": .3}, "sourceWording": "granite",
                    "data": {"attribute": "rock", "value": "granite"}}]}}
        with self.assertRaisesRegex(ReviewResponseError, "final OCR adjudication"):
            _coerce_auto_review_records([record], [context])
        # The importer waits for every region, including a pending retry in a
        # different crop from the proposed visual reading.
        context["pageArtifact"]["ocrRegionSet"]["regions"].append({**region, "regionId": "region-2"})
        retry = {**record["result"]["ocrActions"][0], "regionId": "region-2"}
        record["result"]["ocrActions"] = [
            {"action": "retain", "regionId": "region-1", "cropSha256": "a" * 64, "reason": "Final assessment"}, retry]
        with self.assertRaisesRegex(ReviewResponseError, "final OCR adjudication"):
            _coerce_auto_review_records([record], [context])

    def test_auto_review_discards_hypothesis_not_bound_to_region(self) -> None:
        context = {"ingestionRunId": "run-1", "sourceDocumentId": "document-1",
                   "sourcePageId": "page-1", "pageArtifact": {"ocrRegionSet": {"regions": [{
                       "regionId": "region-1", "cropSha256": "a" * 64, "role": "text",
                       "hypotheses": [{"hypothesisId": "source-hypothesis", "text": "Printed route"}],
                   }]}}}
        record = {"ingestionRunId": "run-1", "sourceDocumentId": "document-1",
                  "sourcePageId": "page-1", "result": {
                      "summary": {}, "findings": [], "deterministicFeedback": [], "warnings": [],
                      "passRecommendation": "pass", "ocrActions": [{
                          "action": "select_hypothesis", "regionId": "region-1",
                          "cropSha256": "a" * 64, "hypothesisId": "invented-hypothesis",
                          "reason": "Claimed to be the selected source text.",
                      }],
                  }}
        with self.assertRaises(ReviewResponseError):
            _coerce_auto_review_records([record], [context])

    def test_auto_review_coercion_replaces_repeated_or_exhausted_ocr_retry(self) -> None:
        for retry_count, proposed_recipe in ((1, "table_rules_contrast_psm6"), (2, "contrast_psm6")):
            with self.subTest(retry_count=retry_count):
                context = {
                    "sourcePageId": "page-1",
                    "pageArtifact": {"ocrRegionSet": {"regions": [{
                        "regionId": "region-1",
                        "cropSha256": "a" * 64,
                        "retryCount": retry_count,
                        "adjudication": {
                            "action": "retry_with_recipe",
                            "recipe": "table_rules_contrast_psm6",
                        },
                    }]}},
                }
                record = {
                    "ingestionRunId": "run-1",
                    "sourceDocumentId": "document-1",
                    "sourcePageId": "page-1",
                    "result": {
                        "summary": {}, "findings": [], "deterministicFeedback": [], "warnings": [],
                        "passRecommendation": "pass",
                        "ocrActions": [{
                            "action": "retry_with_recipe",
                            "regionId": "region-1",
                            "cropSha256": "a" * 64,
                            "reason": "Try this recipe.",
                            "recipe": proposed_recipe,
                        }],
                    },
                }

                with self.assertRaises(ReviewResponseError):
                    _coerce_auto_review_records([record], [context])

    def test_run_codex_exec_reports_timeouts(self) -> None:
        child = CodexChildProcessConfig(12002, 12003, {
            "PATH": "/usr/bin:/bin",
        })

        def fake_stage(_child: CodexChildProcessConfig, runtime_root: Path, **_kwargs) -> dict[str, str]:
            codex_home = runtime_root / "home" / ".codex"
            codex_home.mkdir(parents=True)
            return {
                **_child.environment,
                "HOME": str(codex_home.parent),
                "CODEX_HOME": str(codex_home),
            }

        def fake_handoff(parent: Path, _child: CodexChildProcessConfig) -> Path:
            output = parent / "output.txt"
            output.write_text("", encoding="utf-8")
            return output

        with patch("climbing_ingest_worker.codex_review._codex_command", return_value=["sh", "-c", "sleep 2"]), patch(
            "climbing_ingest_worker.codex_review.codex_child_process_config",
            return_value=child,
        ), patch(
            "climbing_ingest_worker.codex_review.stage_codex_home",
            side_effect=fake_stage,
        ), patch(
            "climbing_ingest_worker.codex_review.prepare_codex_workspace",
        ), patch(
            "climbing_ingest_worker.codex_review.create_child_handoff_file",
            side_effect=fake_handoff,
        ), patch(
            "climbing_ingest_worker.codex_review.codex_popen_kwargs",
            return_value={"env": child.environment},
        ), patch(
            "climbing_ingest_worker.codex_review.require_child_uid_reaped",
        ), patch(
            "climbing_ingest_worker.codex_review.synchronize_refreshed_codex_auth",
        ), patch(
            "climbing_ingest_worker.codex_review.heavy_job_lease",
            return_value=nullcontext(True),
        ), patch.dict(
            os.environ,
            {"DATABASE_URL": "postgres://test"},
        ):
            with self.assertRaisesRegex(RuntimeError, "agent_timeout"):
                _run_openai_subscription_exec_locked("{}", timeout_seconds=1, cwd=Path("/"), run_id="test", model_override="configured-model", credential_file="/test/auth.json")

    def test_run_codex_exec_uses_staged_subscription_home_and_reaps_after_exit(self) -> None:
        child = CodexChildProcessConfig(
            12002,
            12003,
            {"PATH": "/usr/bin:/bin"},
        )
        events: list[str] = []

        class FakeProcess:
            pid = 42
            returncode = 0

            def wait(self, timeout: int) -> int:
                return 0

            def communicate(self, input: str, timeout: int) -> tuple[str, str]:
                self.input = input
                self.timeout = timeout
                events.append("communicated")
                return '{"reviews": []}', ""

        def fake_stage(_child: CodexChildProcessConfig, runtime_root: Path, **_kwargs) -> dict[str, str]:
            codex_home = runtime_root / "home" / ".codex"
            codex_home.mkdir(parents=True)
            (codex_home / "auth.json").write_text(
                '{"auth_mode":"chatgpt","tokens":{"account_id":"test"}}',
                encoding="utf-8",
            )
            return {
                **_child.environment,
                "PATH": "/usr/bin:/bin",
                "HOME": str(codex_home.parent),
                "CODEX_HOME": str(codex_home),
            }

        def fake_handoff(parent: Path, _child: CodexChildProcessConfig) -> Path:
            output = parent / "output.txt"
            output.write_text("", encoding="utf-8")
            return output

        with patch(
            "climbing_ingest_worker.codex_review.codex_child_process_config",
            return_value=child,
        ), patch(
            "climbing_ingest_worker.codex_review.stage_codex_home",
            side_effect=fake_stage,
        ), patch(
            "climbing_ingest_worker.codex_review.prepare_codex_workspace",
        ), patch(
            "climbing_ingest_worker.codex_review.create_child_handoff_file",
            side_effect=fake_handoff,
        ), patch(
            "climbing_ingest_worker.codex_review.subprocess.Popen",
            return_value=FakeProcess(),
        ) as popen, patch(
            "climbing_ingest_worker.agent_runtime.bounded_communicate",
            side_effect=lambda process, prompt, timeout: process.communicate(prompt, timeout),
        ), patch(
            "climbing_ingest_worker.codex_review.os.killpg",
        ), patch(
            "climbing_ingest_worker.codex_review.require_child_uid_reaped",
            side_effect=lambda _child: events.append("reaped"),
        ), patch(
            "climbing_ingest_worker.codex_review.synchronize_refreshed_codex_auth",
            side_effect=lambda _environment, _child: events.append("synchronized"),
        ), patch(
            "climbing_ingest_worker.codex_review.heavy_job_lease",
            return_value=nullcontext(True),
        ), patch.dict(
            os.environ,
            {"DATABASE_URL": "postgres://test"},
        ):
            result = _run_openai_subscription_exec_locked("{}", timeout_seconds=60, cwd=Path("/"), run_id="test", model_override="configured-model", credential_file="/test/auth.json")

        self.assertEqual(result, '{"reviews": []}')
        args = popen.call_args.args[0]
        kwargs = popen.call_args.kwargs
        self.assertNotIn("--sandbox", args)
        self.assertIn("--ignore-user-config", args)
        self.assertIn("--strict-config", args)
        self.assertIn("--json", args)
        self.assertIn("--ephemeral", args)
        self.assertIn("configured-model", args)
        self.assertTrue(any(value.startswith("permissions.rockingest-read-only-review=") for value in args))
        self.assertNotIn("ROCKINGEST_MODEL_PROXY_TOKEN", kwargs["env"])
        self.assertNotIn("OPENAI_API_KEY", kwargs["env"])
        self.assertTrue(str(kwargs["env"]["CODEX_HOME"]).endswith("/home/.codex"))
        self.assertEqual(kwargs["user"], child.uid)
        self.assertEqual(kwargs["group"], child.gid)
        self.assertEqual(kwargs["extra_groups"], ())
        self.assertEqual(kwargs["umask"], 0o077)
        self.assertEqual(events, ["communicated", "reaped", "synchronized"])

    def test_coerce_auto_review_records_synthesizes_missing_selected_page(self) -> None:
        with self.assertRaises(ReviewResponseError):
            _coerce_auto_review_records(
                [],
                [
                    {
                        "ingestionRunId": "run-1",
                        "sourceDocumentId": "doc-1",
                        "sourcePageId": "page-9",
                        "pageNumber": 9,
                        "deterministicCandidateCount": 0,
                    }
                ],
            )
    def test_coerce_auto_review_records_binds_immutable_provenance(self) -> None:
        record = {
            "ingestionRunId": "typo-run", "sourceDocumentId": "typo-document",
            "sourcePageId": "page-9", "deterministicParserVersion": "invented-version",
            "deterministicCandidateCount": 999, "summary": {}, "findings": [],
            "deterministicFeedback": [], "warnings": [],
        }
        context = {
            "ingestionRunId": "run-1", "sourceDocumentId": "doc-1",
            "sourcePageId": "page-9", "deterministicCandidateCount": 0,
        }
        record["result"] = normalize_review_result(record)
        records, _ = _coerce_auto_review_records([record], [context])
        self.assertEqual(records[0]["ingestionRunId"], "run-1")
        self.assertEqual(records[0]["sourceDocumentId"], "doc-1")
        self.assertEqual(records[0]["sourcePageId"], "page-9")
        self.assertEqual(records[0]["deterministicParserVersion"], DETERMINISTIC_PARSER_VERSION)
        self.assertEqual(records[0]["deterministicCandidateCount"], 0)

    def test_coerce_auto_review_rejects_mistyped_fact_page_id(self) -> None:
        record = {
            "ingestionRunId": "run-1", "sourceDocumentId": "doc-1", "sourcePageId": "page-1",
            "result": {"summary": {}, "warnings": [], "deterministicFeedback": [],
                       "passRecommendation": "fail", "findings": [{
                           "severity": "high", "findingType": "normalization_error",
                           "entityType": "boulder_problem", "evidenceText": "1 Traverse 6b",
                           "suggestedValue": {"expectedFact": {
                               "entityType": "boulder_problem", "displayName": "Traverse",
                               "sourceText": "1 Traverse 6b", "sourcePageId": "page-typo",
                               "extractionVersion": DETERMINISTIC_PARSER_VERSION}}}]}}
        context = {"ingestionRunId": "run-1", "sourceDocumentId": "doc-1",
                   "sourcePageId": "page-1", "deterministicCandidateCount": 1}
        with self.assertRaises(UnboundReviewFactError):
            _coerce_auto_review_records([record], [context])

    def test_coerce_auto_review_rebinds_metadata_only_for_exact_selected_source_text(self) -> None:
        source_row = "1 Traverse under the overhang 6b"
        record = {
            "ingestionRunId": "run-1", "sourceDocumentId": "doc-1", "sourcePageId": "page-1",
            "result": {"summary": {}, "warnings": [], "deterministicFeedback": [],
                       "passRecommendation": "pass", "findings": [{
                           "severity": "high", "findingType": "normalization_error",
                           "entityType": "boulder_problem", "evidenceText": source_row,
                           "suggestedValue": {"expectedFact": {
                               "entityType": "boulder_problem", "displayName": "Traverse",
                               "sourceText": source_row, "sourcePageId": "page-typo",
                               "extractionVersion": "model-typo"}}}]}}
        context = {"ingestionRunId": "run-1", "sourceDocumentId": "doc-1",
                   "sourcePageId": "page-1", "deterministicCandidateCount": 1,
                   "text": "Praia da Ursa\n" + source_row + "\nOther text"}
        records, stats = _coerce_auto_review_records([record], [context])
        fact = records[0]["result"]["findings"][0]["suggestedValue"]["expectedFact"]
        self.assertEqual(fact["sourcePageId"], "page-1")
        self.assertEqual(fact["extractionVersion"], DETERMINISTIC_PARSER_VERSION)
        self.assertEqual(fact["sourceText"], source_row)
        self.assertEqual(records[0]["result"]["passRecommendation"], "pass")
        self.assertEqual(stats["reboundFactCount"], 1)
        self.assertFalse(any("exact text match" in warning for warning in records[0]["result"]["warnings"]))

    def test_coerce_auto_review_rejects_fact_text_from_another_page(self) -> None:
        record = {
            "ingestionRunId": "run-1", "sourceDocumentId": "doc-1", "sourcePageId": "page-1",
            "result": {"summary": {}, "warnings": [], "deterministicFeedback": [],
                       "passRecommendation": "fail", "findings": [{
                           "severity": "high", "findingType": "normalization_error",
                           "entityType": "boulder_problem", "evidenceText": "1 Foreign route 6b",
                           "suggestedValue": {"expectedFact": {
                               "entityType": "boulder_problem", "displayName": "Foreign route",
                               "sourceText": "1 Foreign route 6b", "sourcePageId": "page-2",
                               "extractionVersion": DETERMINISTIC_PARSER_VERSION}}}]}}
        context = {"ingestionRunId": "run-1", "sourceDocumentId": "doc-1",
                   "sourcePageId": "page-1", "deterministicCandidateCount": 0,
                   "text": "1 Selected route 5c"}
        with self.assertRaises(UnboundReviewFactError):
            _coerce_auto_review_records([record], [context])

    def test_unbound_finding_fallback_flags_every_candidate_for_review(self) -> None:
        context = {
            "ingestionRunId": "run-1", "sourceDocumentId": "doc-1", "sourcePageId": "page-1",
            "pageNumber": 1, "deterministicCandidateCount": 1,
            "deterministicCandidates": [{"id": "candidate-1"}], "text": "1 Selected route 5c",
            "pageArtifact": {}, "ocrRetryAvailable": False,
        }
        payload = {
            "summary": {"overallAssessment": "A route is missing."},
            "findings": [{"severity": "high", "findingType": "missing_candidate",
                "entityType": "sport_route", "evidenceText": "Foreign route 8a",
                "currentValue": None, "suggestedValue": {"expectedFact": {
                    "entityType": "sport_route", "displayName": "Foreign route",
                    "sourceText": "Foreign route 8a", "sourceContextText": None, "grade": "8a",
                    "sectorName": None, "areaName": None, "cragName": None, "description": None,
                    "firstAscent": None, "safetyWarnings": None, "sourceLabel": None,
                    "classification": None, "sitStart": None, "sourceNameState": None,
                    "sourceBlankNameVerified": None, "sourceSharedLabelVerified": None,
                    "sourceNonRouteAnnotationVerified": None, "tableKey": None,
                    "renderedTableRowIndex": None, "sourceColumns": None}, "explanation": None},
                "reason": "The row appears on another page."}],
            "deterministicFeedback": [], "warnings": [], "passRecommendation": "fail",
            "candidateAudit": {"reviewedCandidateCount": 1, "acceptedCandidateCount": 0,
                "suspectCandidateCount": 1, "rejectedCandidateCount": 0},
            "checklist": {"checkedEveryCandidate": True, "checkedPageImage": True,
                "checkedFalsePositiveRoutes": True, "checkedWrongGrades": True,
                "checkedMalformedOcr": True, "checkedMissingRows": True,
                "checkedPlaceholderRows": True, "notes": []},
            "mustReviewCandidateIds": ["candidate-1"], "confidence": 0.2,
            "ocrActions": [], "visualReadings": [],
        }
        records, discarded = _manual_review_fallback_for_unbound_findings(payload, context)
        coerced, stats = _coerce_auto_review_records(records, [context])
        result = coerced[0]["result"]
        self.assertEqual(discarded, 1)
        self.assertEqual(result["passRecommendation"], "pass_with_manual_review")
        self.assertEqual(result["mustReviewCandidateIds"], ["candidate-1"])
        self.assertEqual(result["candidateAudit"]["suspectCandidateCount"], 1)
        self.assertNotIn("expectedFact", result["findings"][0].get("suggestedValue") or {})
        self.assertEqual(stats["reboundFactCount"], 0)

    def test_coerce_auto_review_rejects_already_present_route_claimed_missing(self) -> None:
        source_row = "3 Filigrama CS 6c EXPO!"
        record = {
            "sourcePageId": "page-1",
            "result": {"summary": {}, "warnings": [], "deterministicFeedback": [],
                       "passRecommendation": "fail", "findings": [{
                           "severity": "high", "findingType": "missing_candidate",
                           "entityType": "boulder_problem", "evidenceText": source_row,
                           "suggestedValue": {"expectedFact": {
                               "entityType": "boulder_problem", "displayName": "Filigrama",
                               "sourceText": source_row, "sourcePageId": "page-1",
                               "extractionVersion": DETERMINISTIC_PARSER_VERSION}}}]}}
        context = {"sourcePageId": "page-1", "deterministicCandidateCount": 1,
                   "deterministicCandidates": [{"entityType": "boulder_problem",
                       "displayName": "Filigrama", "sourceCitations": [{"sourceText": source_row}]}]}
        context["text"] = source_row
        with self.assertRaisesRegex(InvalidReviewFactError, "already exists"):
            _coerce_auto_review_records([record], [context])

    def test_coerce_auto_review_requires_image_verified_false_diagram_route(self) -> None:
        record = {
            "sourcePageId": "page-1",
            "result": {"summary": {}, "warnings": [], "deterministicFeedback": [],
                       "passRecommendation": "fail", "findings": [{
                           "severity": "high", "findingType": "wrong_candidate",
                           "entityType": "boulder_problem", "evidenceText": "1    3",
                           "currentValue": {"expectedFact": {
                               "entityType": "boulder_problem", "displayName": "?",
                               "sourceText": "1    3", "sourcePageId": "page-1",
                               "extractionVersion": DETERMINISTIC_PARSER_VERSION}}}]}}
        context = {"sourcePageId": "page-1", "deterministicCandidateCount": 1}
        context["text"] = "\n".join(str(fact.get("sourceText", ""))
            for finding in record["result"]["findings"]
            for value in (finding.get("currentValue"), finding.get("suggestedValue"))
            if isinstance(value, dict) for fact in [value.get("expectedFact") or {}])
        with self.assertRaisesRegex(InvalidReviewFactError, "image verification"):
            _coerce_auto_review_records([record], [context])

    def test_coerce_auto_review_rejects_nested_wrong_candidate_fact(self) -> None:
        fact = {"entityType": "boulder_problem", "displayName": "?",
                "sourceText": "1    3", "sourcePageId": "page-1",
                "extractionVersion": DETERMINISTIC_PARSER_VERSION,
                "sourceNonRouteAnnotationVerified": True}
        record = {
            "sourcePageId": "page-1",
            "result": {"summary": {}, "warnings": [], "deterministicFeedback": [],
                       "passRecommendation": "fail", "findings": [{
                           "severity": "high", "findingType": "wrong_candidate",
                           "entityType": "boulder_problem", "evidenceText": "1    3",
                           "suggestedValue": {"currentValue": {"expectedFact": fact}}}]}}
        context = {"sourcePageId": "page-1", "deterministicCandidateCount": 1}
        context["text"] = "\n".join(str(fact.get("sourceText", ""))
            for finding in record["result"]["findings"]
            for value in (finding.get("currentValue"), finding.get("suggestedValue"))
            if isinstance(value, dict) for fact in [value.get("expectedFact") or {}])
        with self.assertRaisesRegex(InvalidReviewFactError, "directly in finding.currentValue"):
            _coerce_auto_review_records([record], [context])

    def test_coerce_auto_review_requires_verified_blank_name_route_number(self) -> None:
        record = {
            "sourcePageId": "page-1",
            "result": {"summary": {}, "warnings": [], "deterministicFeedback": [],
                       "passRecommendation": "fail", "findings": [{
                           "severity": "high", "findingType": "normalization_error",
                           "entityType": "boulder_problem", "evidenceText": "SECTOR 2: ENDOMORFISMO",
                           "suggestedValue": {"expectedFact": {
                               "entityType": "boulder_problem", "displayName": "?",
                               "sectorName": "ENDOMORFISMO",
                               "sourceText": "8       Proj.       EXPO!",
                               "sourcePageId": "page-1",
                               "extractionVersion": DETERMINISTIC_PARSER_VERSION}}}]}}
        context = {"sourcePageId": "page-1", "deterministicCandidateCount": 1}
        context["text"] = "\n".join(str(fact.get("sourceText", ""))
            for finding in record["result"]["findings"]
            for value in (finding.get("currentValue"), finding.get("suggestedValue"))
            if isinstance(value, dict) for fact in [value.get("expectedFact") or {}])
        with self.assertRaisesRegex(InvalidReviewFactError, "blank-name route row"):
            _coerce_auto_review_records([record], [context])

    def test_coerce_auto_review_records_drops_unselected_pages(self) -> None:
        with self.assertRaises(ReviewResponseError):
            _coerce_auto_review_records(
                [
                    {
                        "ingestionRunId": "run-1",
                        "sourceDocumentId": "doc-1",
                        "sourcePageId": "other-page",
                        "summary": {},
                        "findings": [],
                        "deterministicFeedback": [],
                        "warnings": [],
                    }
                ],
                [
                    {
                        "ingestionRunId": "run-1",
                        "sourceDocumentId": "doc-1",
                        "sourcePageId": "page-9",
                        "pageNumber": 9,
                        "deterministicCandidateCount": 3,
                    }
                ],
            )


if __name__ == "__main__":
    unittest.main()

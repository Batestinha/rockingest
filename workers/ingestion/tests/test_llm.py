from __future__ import annotations

import unittest

from climbing_ingest_worker.db import IngestionJob
from climbing_ingest_worker.llm import (
    candidate_fingerprint,
    compact_runtime_review_artifact,
    llm_provider_circuit_reason,
    llm_candidate_to_row,
    triage_page_for_llm,
)
from climbing_ingest_worker.parsers import PageArtifact


class LlmAssistTest(unittest.TestCase):
    def setUp(self) -> None:
        self.job = IngestionJob(
            run_id="11111111-1111-1111-1111-111111111111",
            source_document_id="22222222-2222-2222-2222-222222222222",
            storage_path="/tmp/source.pdf",
            media_type="application/pdf",
            original_filename="fixture.pdf",
        )

    def page(
        self,
        text: str,
        *,
        confidence: float = 0.95,
        image_storage_path: str | None = None,
        artifact: dict | None = None,
    ) -> PageArtifact:
        return PageArtifact(
            page_number=1,
            width=1000,
            height=1400,
            image_storage_path=image_storage_path,
            text_content=text,
            artifact=artifact or {"confidence": confidence},
        )

    def test_skips_obvious_route_table_when_deterministic_candidate_is_confident(self) -> None:
        decisions = triage_page_for_llm(
            self.page("1 Midnight Arete 6b+ 25m"),
            [{"entity_type": "sport_route", "display_name": "Midnight Arete", "confidence": 0.9}],
            mode="selective",
            min_deterministic_confidence=0.72,
            include_images=True,
        )

        self.assertEqual(decisions, [])

    def test_selects_route_task_when_grade_tokens_have_no_candidates(self) -> None:
        decisions = triage_page_for_llm(
            self.page("1 Aresta do Sol 6b\n2 Noite Clara 7a"),
            [],
            mode="selective",
            min_deterministic_confidence=0.72,
            include_images=True,
        )

        self.assertEqual([decision.task for decision in decisions], ["extract_page_candidates"])
        self.assertIn("extract_route_candidates", decisions[0].reasons[0])

    def test_selects_image_tasks_for_reversed_pdf_text(self) -> None:
        decisions = triage_page_for_llm(
            self.page("SOCOLB AD AIAB\nEMO N UARG\n1 anakaS uarG", image_storage_path="/tmp/page.png"),
            [],
            mode="selective",
            min_deterministic_confidence=0.72,
            include_images=True,
        )

        self.assertEqual([decision.task for decision in decisions], ["extract_page_candidates"])
        self.assertIn("classify_page_regions", decisions[0].reasons[0])
        self.assertIn("extract_route_candidates", decisions[0].reasons[0])
        self.assertIn("match_topo_labels", decisions[0].reasons[0])
        self.assertTrue(all(decision.include_image for decision in decisions))

    def test_selects_route_task_for_visual_table_without_deterministic_routes(self) -> None:
        decisions = triage_page_for_llm(
            self.page("Nome Grau Class. Descricao\n1 Evasao\n2 Prisao\n3 Liberdade", image_storage_path="/tmp/page.png"),
            [],
            mode="selective",
            min_deterministic_confidence=0.72,
            include_images=True,
        )

        self.assertEqual([decision.task for decision in decisions], ["extract_page_candidates"])
        self.assertIn("classify_page_regions", decisions[0].reasons[0])
        self.assertIn("extract_route_candidates", decisions[0].reasons[0])
        self.assertIn("match_topo_labels", decisions[0].reasons[0])

    def test_selects_access_hazard_and_approach_tasks(self) -> None:
        decisions = triage_page_for_llm(
            self.page("Access is restricted during nesting season.\nApproach from the parking on the red trail."),
            [],
            mode="selective",
            min_deterministic_confidence=0.72,
            include_images=True,
        )

        self.assertEqual([decision.task for decision in decisions], ["extract_page_candidates"])
        self.assertIn("extract_access_and_hazards", decisions[0].reasons[0])
        self.assertIn("extract_approach_and_parking", decisions[0].reasons[0])

    def test_provider_circuit_opens_immediately_for_quota_and_rate_limits(self) -> None:
        self.assertEqual(
            llm_provider_circuit_reason("OpenAI extraction failed: 429 Too Many Requests: insufficient_quota", consecutive_failures=1),
            "LLM provider quota or billing limit reached",
        )
        self.assertEqual(
            llm_provider_circuit_reason("provider returned rate_limit_exceeded", consecutive_failures=1),
            "LLM provider rate limit reached",
        )

    def test_provider_circuit_opens_after_repeated_provider_failures(self) -> None:
        self.assertIsNone(llm_provider_circuit_reason("temporary upstream failure", consecutive_failures=2))
        self.assertEqual(
            llm_provider_circuit_reason("temporary upstream failure", consecutive_failures=3),
            "LLM provider failed 3 consecutive times",
        )

    def test_candidate_fingerprint_matches_equivalent_payloads(self) -> None:
        payload = {
            "entityType": "sport_route",
            "name": {"value": "Midnight Arete"},
            "grade": {"value": "6b+"},
            "description": {
                "value": "Steep start.",
                "citation": {"sourceText": "1 Midnight Arete 6b+ 25m"},
            },
        }

        first = candidate_fingerprint(
            entity_type="sport_route",
            payload=payload,
            display_name="Midnight Arete",
            page_number=1,
        )
        second = candidate_fingerprint(
            entity_type="sport_route",
            payload=payload,
            display_name=None,
            page_number=1,
        )

        self.assertEqual(first, second)

    def test_llm_candidate_to_row_adds_provenance_and_fallback_citation(self) -> None:
        row = llm_candidate_to_row(
            job=self.job,
            page_id="33333333-3333-3333-3333-333333333333",
            page=self.page("Access is restricted during nesting season."),
            result={
                "provider": "openai",
                "model": "gpt-test",
                "promptVersion": "test-v1",
                "candidates": [],
                "confidence": 0.81,
                "warnings": ["review access dates"],
            },
            candidate_payload={
                "entityType": "access_note",
                "status": {"value": "restricted"},
                "note": {"value": "Access is restricted during nesting season."},
            },
            task="extract_access_and_hazards",
            reasons=("page contains access or hazard language",),
        )

        self.assertEqual(row["entity_type"], "access_note")
        self.assertEqual(row["normalized_payload"]["extractionSource"], "llm_assisted")
        self.assertEqual(row["normalized_payload"]["provider"], "openai")
        self.assertEqual(row["normalized_payload"]["warnings"], ["review access dates"])
        self.assertEqual(row["source_citations"][0]["sourcePageId"], "33333333-3333-3333-3333-333333333333")

    def test_llm_fallback_citation_inherits_web_snapshot_identity(self) -> None:
        row = llm_candidate_to_row(
            job=self.job,
            page_id="33333333-3333-3333-3333-333333333333",
            page=self.page(
                "Access is restricted during nesting season.",
                artifact={
                    "confidence": 0.95,
                    "source": {
                        "kind": "web_snapshot",
                        "pageKey": "restrictions-page",
                        "canonicalUrl": "https://www.cabodaroca.pt/restrictions",
                        "capturedAt": "2026-08-10T10:15:00Z",
                        "snapshotSha256": "a" * 64,
                        "contentSha256": "b" * 64,
                        "semanticSha256": "c" * 64,
                    },
                    "textBlocks": [
                        {
                            "kind": "html_text",
                            "blockKey": "restrictions-page:block:0",
                            "text": "Access is restricted during nesting season.",
                            "domPath": "main > p:nth-of-type(1)",
                        }
                    ],
                },
            ),
            result={"provider": "codex-local", "confidence": 0.8, "warnings": []},
            candidate_payload={
                "entityType": "access_note",
                "status": {"value": "restricted"},
                "note": {"value": "Access is restricted during nesting season."},
            },
            task="extract_access_and_hazards",
            reasons=("access language",),
        )

        citation = row["source_citations"][0]
        self.assertEqual(citation["sourceUrl"], "https://www.cabodaroca.pt/restrictions")
        self.assertEqual(citation["capturedAt"], "2026-08-10T10:15:00Z")
        self.assertEqual(citation["snapshotSha256"], "a" * 64)
        self.assertEqual(citation["contentSha256"], "b" * 64)
        self.assertEqual(citation["semanticSha256"], "c" * 64)
        self.assertEqual(citation["sourceLocator"]["blockKey"], "restrictions-page:block:0")
        self.assertEqual(citation["sourceLocator"]["domPath"], "main > p:nth-of-type(1)")

    def test_web_snapshot_metadata_survives_compact_review_context(self) -> None:
        compacted = compact_runtime_review_artifact(
            {
                "parser": "web-snapshot",
                "mode": "http_ssr_dom",
                "confidence": 0.98,
                "source": {
                    "kind": "web_snapshot",
                    "sourceUrl": "https://www.cabodaroca.pt/sectores/espinhaco",
                    "capturedAt": "2026-08-10T10:15:00Z",
                    "snapshotSha256": "a" * 64,
                    "contentSha256": "b" * 64,
                    "semanticSha256": "c" * 64,
                },
                "webSnapshot": {
                    "schemaVersion": "web-capture-v1",
                    "capture": {"renderer": "http-ssr", "discoveryMode": "next-link"},
                    "pageKey": "espinhaco-1",
                    "pageIndex": 0,
                    "pageCount": 2,
                    "contentSegments": [{"segmentIndex": 0, "startCharacter": 0, "endCharacter": 100}],
                },
                "tables": [
                    {
                        "kind": "html_table",
                        "tableKey": "routes-1",
                        "headers": ["#", "Route Name", "Grade"],
                        "domPath": "main > table",
                        "rows": [{"rowIndex": 0, "text": "1 Hard-grito 6c", "domPath": "main > table > tr"}],
                    }
                ],
            }
        )

        self.assertEqual(compacted["source"]["sourceUrl"], "https://www.cabodaroca.pt/sectores/espinhaco")
        self.assertEqual(compacted["source"]["snapshotSha256"], "a" * 64)
        self.assertEqual(compacted["source"]["semanticSha256"], "c" * 64)
        self.assertEqual(compacted["webSnapshot"]["schemaVersion"], "web-capture-v1")
        self.assertEqual(compacted["webSnapshot"]["capture"]["renderer"], "http-ssr")
        self.assertEqual(compacted["tables"][0]["kind"], "html_table")
        self.assertEqual(compacted["tables"][0]["headers"], ["#", "Route Name", "Grade"])


if __name__ == "__main__":
    unittest.main()

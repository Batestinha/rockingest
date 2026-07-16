from __future__ import annotations

import unittest

from climbing_ingest_worker.candidates import extract_candidates
from climbing_ingest_worker.db import IngestionJob
from climbing_ingest_worker.parsers import PageArtifact


class CandidateExtractionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.job = IngestionJob(
            run_id="11111111-1111-1111-1111-111111111111",
            source_document_id="22222222-2222-2222-2222-222222222222",
            storage_path="/tmp/source.pdf",
            media_type="application/pdf",
            original_filename="fixture.pdf",
        )

    def page(self, text: str, *, artifact: dict | None = None) -> PageArtifact:
        return PageArtifact(
            page_number=1,
            width=1000,
            height=1400,
            image_storage_path=None,
            text_content=text,
            artifact=artifact or {},
        )

    def test_extracts_sport_route(self) -> None:
        candidates = extract_candidates(self.job, self.page("1. Midnight Arete 6b+ 25m 10 bolts"))

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["entity_type"], "sport_route")
        self.assertEqual(candidates[0]["display_name"], "Midnight Arete")
        self.assertEqual(candidates[0]["raw_payload"]["grade"]["value"], "6b+")
        self.assertEqual(candidates[0]["raw_payload"]["lengthMeters"]["value"], 25)

    def test_extracts_boulder_problem(self) -> None:
        candidates = extract_candidates(self.job, self.page("The Wave 7A+ bloc sit start"))

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["entity_type"], "boulder_problem")
        self.assertEqual(candidates[0]["raw_payload"]["gradeSystem"], "font_boulder")

    def test_extracts_sport_route_from_guide_table(self) -> None:
        candidates = extract_candidates(self.job, self.page("1 Harry Potter 6a 5"))

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["entity_type"], "sport_route")
        self.assertEqual(candidates[0]["display_name"], "Harry Potter")
        self.assertEqual(candidates[0]["raw_payload"]["grade"]["value"], "6a")
        self.assertIn("protection", candidates[0]["raw_payload"])

    def test_extracts_numbered_single_digit_sport_route(self) -> None:
        candidates = extract_candidates(self.job, self.page("2 Narnia 5+ 5"))

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["display_name"], "Narnia")
        self.assertEqual(candidates[0]["raw_payload"]["grade"]["value"], "5+")

    def test_extracts_boulder_from_cs_table_row(self) -> None:
        candidates = extract_candidates(self.job, self.page("SECTOR 1: BIKINI\n1 Sensual Visions CS 6a+ ****"))
        boulders = [candidate for candidate in candidates if candidate["entity_type"] == "boulder_problem"]

        self.assertEqual(len(boulders), 1)
        self.assertEqual(boulders[0]["display_name"], "Sensual Visions")
        self.assertEqual(boulders[0]["raw_payload"]["grade"]["value"], "6A+")

    def test_extracts_roman_boulder_grade_in_boulder_context(self) -> None:
        candidates = extract_candidates(
            self.job,
            self.page("SECTOR 3: PORCO VOADOR\n1 Dragon Balls CS 6b+ ****\n5 Meia Lua IV **** seguir em travessia"),
        )
        boulders = [candidate for candidate in candidates if candidate["entity_type"] == "boulder_problem"]

        meia_lua = next(candidate for candidate in boulders if candidate["display_name"] == "Meia Lua")
        self.assertEqual(meia_lua["raw_payload"]["grade"]["value"], "IV")

    def test_extracts_roman_plus_boulder_grade(self) -> None:
        candidates = extract_candidates(
            self.job,
            self.page("SECTOR 2: ENDOMORFISMO\n22 Canzana CS V+ **** CS na fenda horizontal."),
        )
        boulders = [candidate for candidate in candidates if candidate["entity_type"] == "boulder_problem"]

        canzana = next(candidate for candidate in boulders if candidate["display_name"] == "Canzana")
        self.assertEqual(canzana["raw_payload"]["grade"]["value"], "V+")
        self.assertEqual(canzana["raw_payload"]["sourceLabel"]["value"], "22")

    def test_extracts_sector_heading(self) -> None:
        candidates = extract_candidates(self.job, self.page("SECTOR 3: PORCO VOADOR"))

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["entity_type"], "sector")
        self.assertEqual(candidates[0]["display_name"], "PORCO VOADOR")

    def test_extracts_multipitch_route_with_pitches(self) -> None:
        text = "\n".join(
            [
                "South Ridge 6a 3 pitches",
                "P1 5c 30m easy slab",
                "P2 6a 25m crux corner",
                "P3 5b 20m to anchor",
            ]
        )
        candidates = extract_candidates(self.job, self.page(text))

        self.assertEqual(candidates[0]["entity_type"], "multipitch_route")
        self.assertEqual(len(candidates[0]["raw_payload"]["pitches"]), 3)

    def test_extracts_notes(self) -> None:
        text = "\n".join(
            [
                "Approach from the parking in 20 minutes on the red trail.",
                "Access is restricted during nesting season.",
                "Loose rock near the second anchor.",
            ]
        )
        candidates = extract_candidates(self.job, self.page(text))
        entity_types = {candidate["entity_type"] for candidate in candidates}

        self.assertIn("approach", entity_types)
        self.assertIn("access_note", entity_types)
        self.assertIn("hazard_note", entity_types)

    def test_extracts_portuguese_access_and_approach_notes(self) -> None:
        text = "\n".join(
            [
                "Seguir pelo trilho até à estrada de terra.",
                "Parar o carro antes do portão.",
                "A maior parte dos sectores encontram-se em zonas privadas.",
                "Alerta-se que é facil uma pessoa desorientar-se nesta area.",
            ]
        )
        candidates = extract_candidates(self.job, self.page(text))
        entity_types = {candidate["entity_type"] for candidate in candidates}

        self.assertIn("approach", entity_types)
        self.assertIn("parking", entity_types)
        self.assertIn("access_note", entity_types)
        self.assertIn("hazard_note", entity_types)

    def test_rejects_topo_label_noise(self) -> None:
        candidates = extract_candidates(self.job, self.page("4 **** 7b\n**** 6\n7 6b ****"))

        self.assertEqual(candidates, [])

    def test_rejects_material_and_approach_prose_as_routes(self) -> None:
        text = "\n".join(
            [
                "A caminhada dura cerca de 5 minutos.",
                "Material: 12 expresses, entaladores, friends ate ao L5.",
                "Walk 5",
            ]
        )
        candidates = extract_candidates(self.job, self.page(text))
        route_types = {candidate["entity_type"] for candidate in candidates}

        self.assertNotIn("sport_route", route_types)
        self.assertNotIn("boulder_problem", route_types)

    def test_extracts_unknown_name_boulder_rows_as_reviewable_candidates(self) -> None:
        candidates = extract_candidates(self.job, self.page("6 ?? CS 6c **** CS nas regletes e seguir em frente ate aresta."))

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["entity_type"], "boulder_problem")
        self.assertEqual(candidates[0]["display_name"], "Unnamed boulder 6")
        self.assertEqual(candidates[0]["raw_payload"]["name"]["raw"], "??")
        self.assertEqual(candidates[0]["raw_payload"]["sourceLabel"]["value"], "6")

    def test_normalizes_redacted_boulder_project_names(self) -> None:
        candidates = extract_candidates(self.job, self.page("Bloco da Prisao\n7 **** Proj."))

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["entity_type"], "boulder_problem")
        self.assertEqual(candidates[0]["display_name"], "Unnamed boulder 7")
        self.assertEqual(candidates[0]["raw_payload"]["name"]["raw"], "****")
        self.assertEqual(candidates[0]["raw_payload"]["sourceLabel"]["value"], "7")

    def test_recovers_source_label_from_following_ocr_line(self) -> None:
        candidates = extract_candidates(
            self.job,
            self.page("Bloco Preto\nHipertensao CS 7b+ **** CS na pinca\n12\ntravessia para a direita."),
        )
        boulders = [candidate for candidate in candidates if candidate["entity_type"] == "boulder_problem"]

        self.assertEqual(len(boulders), 1)
        self.assertEqual(boulders[0]["display_name"], "Hipertensao")
        self.assertEqual(boulders[0]["raw_payload"]["sourceLabel"]["value"], "12")

    def test_preserves_project_status_without_normalizing_it_as_grade(self) -> None:
        candidates = extract_candidates(self.job, self.page("SECTOR 1: BIKINI\n14 Projecto Duro CS Proj. ****"))
        boulders = [candidate for candidate in candidates if candidate["entity_type"] == "boulder_problem"]

        self.assertEqual(len(boulders), 1)
        self.assertEqual(boulders[0]["display_name"], "Projecto Duro")
        self.assertNotIn("grade", boulders[0]["raw_payload"])
        self.assertIn("Project listed without a completed grade", boulders[0]["raw_payload"]["description"]["value"])

    def test_extracts_unnamed_project_only_boulder_rows(self) -> None:
        candidates = extract_candidates(
            self.job,
            self.page("SECTOR 2: ENDOMORFISMO\n8 Proj. Arranque sobre o bloco.\n10 CS Proj. Extraprumo."),
        )
        boulders = [candidate for candidate in candidates if candidate["entity_type"] == "boulder_problem"]

        self.assertEqual([candidate["display_name"] for candidate in boulders], ["Unnamed boulder 8", "Unnamed boulder 10"])
        self.assertEqual(boulders[0]["raw_payload"]["sourceLabel"]["value"], "8")
        self.assertEqual(boulders[1]["raw_payload"]["sourceLabel"]["value"], "10")
        self.assertNotIn("grade", boulders[0]["raw_payload"])

    def test_extracts_letter_label_without_polluting_route_name(self) -> None:
        candidates = extract_candidates(self.job, self.page("A Vive Bem sem namorada 7b"))

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["entity_type"], "sport_route")
        self.assertEqual(candidates[0]["display_name"], "Vive Bem sem namorada")
        self.assertEqual(candidates[0]["raw_payload"]["sourceLabel"]["value"], "A")

    def test_extracts_uncertain_sport_grade(self) -> None:
        candidates = extract_candidates(self.job, self.page("57 Nogordio 8a? 4"))

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["display_name"], "Nogordio")
        self.assertEqual(candidates[0]["raw_payload"]["grade"]["value"], "8a?")
        self.assertEqual(candidates[0]["raw_payload"]["protection"]["value"], "4 protection points")

    def test_extracts_unlabeled_single_digit_sport_grade_without_name_error(self) -> None:
        candidates = extract_candidates(self.job, self.page("Walk 5"))

        self.assertEqual(candidates, [])

    def test_extracts_boulders_from_rendered_table_artifact(self) -> None:
        artifact = {
            "tables": [
                {
                    "renderedTableKey": "page-0001-rot-90-table-0",
                    "extractor": "img2table-tesseract-rendered-page",
                    "extractorVersion": "0.1.0",
                    "orientationDegrees": 90,
                    "tableIndex": 0,
                    "rows": [
                        {
                            "rowIndex": 0,
                            "text": "No Nome Grau No Nome Grau",
                            "cells": [
                                {"columnIndex": 0, "text": "No"},
                                {"columnIndex": 1, "text": "Nome"},
                                {"columnIndex": 2, "text": "Grau"},
                                {"columnIndex": 3, "text": "No"},
                                {"columnIndex": 4, "text": "Nome"},
                                {"columnIndex": 5, "text": "Grau"},
                            ],
                        },
                        {
                            "rowIndex": 1,
                            "text": "1 Sakana 6b 2 Ponto Morto 7a/a+",
                            "boundingBox": {"x": 0.1, "y": 0.2, "width": 0.8, "height": 0.03},
                            "cells": [
                                {"columnIndex": 0, "text": "1"},
                                {"columnIndex": 1, "text": "Sakana"},
                                {"columnIndex": 2, "text": "6b"},
                                {"columnIndex": 3, "text": "2"},
                                {"columnIndex": 4, "text": "Ponto Morto"},
                                {"columnIndex": 5, "text": "7a/a+"},
                            ],
                        },
                        {
                            "rowIndex": 2,
                            "text": "3 **** Proj.",
                            "cells": [
                                {"columnIndex": 0, "text": "3"},
                                {"columnIndex": 1, "text": "****"},
                                {"columnIndex": 2, "text": "Proj."},
                            ],
                        },
                    ],
                }
            ]
        }
        candidates = extract_candidates(self.job, self.page("BLOCO DO CAVALO", artifact=artifact))
        boulders = [candidate for candidate in candidates if candidate["entity_type"] == "boulder_problem"]

        self.assertEqual([candidate["display_name"] for candidate in boulders], ["Sakana", "Ponto Morto", "Unnamed boulder 3"])
        self.assertEqual(boulders[0]["raw_payload"]["sourceLabel"]["value"], "1")
        self.assertEqual(boulders[0]["raw_payload"]["grade"]["value"], "6B")
        self.assertEqual(boulders[0]["source_citations"][0]["renderedTableKey"], "page-0001-rot-90-table-0")
        self.assertEqual(boulders[0]["source_citations"][0]["renderedTableRowIndex"], 1)
        self.assertEqual(boulders[0]["source_citations"][0]["orientationDegrees"], 90)
        self.assertEqual(boulders[0]["normalized_payload"]["extractionSubsource"], "rendered_table")

    def test_separates_glued_pitch_marker_from_route_name(self) -> None:
        candidates = extract_candidates(self.job, self.page("37 Poseidon1ºL. 6b"))

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["display_name"], "Poseidon 1ºL.")
        self.assertEqual(candidates[0]["raw_payload"]["name"]["raw"], "Poseidon1ºL.")

    def test_rejects_author_biographies_as_approach_notes(self) -> None:
        text = "\n".join(
            [
                "Jose Carlos Sousa - Escalador desde1982, frequentou a Escola de Alta Montanha de Benasque.",
                "Ana Marisa Correia - Escaladora desde 1998, Licenciada em Ensino Basico e Educacao Fisica.",
            ]
        )
        candidates = extract_candidates(self.job, self.page(text))

        self.assertEqual(candidates, [])


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import unittest

from climbing_ingest_worker.candidates import _normalize_table_label, extract_candidates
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

    def page(
        self,
        text: str,
        *,
        artifact: dict | None = None,
        page_number: int = 1,
        image_storage_path: str | None = None,
        source_page_id: str | None = None,
    ) -> PageArtifact:
        return PageArtifact(
            page_number=page_number,
            width=1000,
            height=1400,
            image_storage_path=image_storage_path,
            text_content=text,
            artifact=artifact or {},
            source_page_id=source_page_id,
        )

    def test_extracts_sport_route(self) -> None:
        candidates = extract_candidates(self.job, self.page("1. Midnight Arete 6b+ 25m 10 bolts"))

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["entity_type"], "sport_route")
        self.assertEqual(candidates[0]["display_name"], "Midnight Arete")
        self.assertEqual(candidates[0]["raw_payload"]["grade"]["value"], "6b+")
        self.assertEqual(candidates[0]["raw_payload"]["lengthMeters"]["value"], 25)

    def test_explicit_hueco_headings_preserve_system_grade_labels_and_start_variant(self):
        for source,grade,name,start in (("1 - Moonlit Arete (V7)","V7","Moonlit Arete",False),
                ("2 – North Slab CS (VB)","VB","North Slab",True),("3. Round Corner V0-","V0-","Round Corner",False),
                ("4 Echo Wall (V17+)","V17+","Echo Wall",False)):
            with self.subTest(source=source):
                candidates=extract_candidates(self.job,self.page(source))
                self.assertEqual(len(candidates),1,candidates)
                value=candidates[0]
                self.assertEqual(value["display_name"],name)
                self.assertEqual(value["entity_type"],"boulder_problem")
                self.assertEqual(value["raw_payload"]["gradeSystem"],"hueco_boulder")
                self.assertEqual(value["raw_payload"]["grade"]["value"],grade)
                self.assertEqual(value["raw_payload"]["sourceLabel"]["value"],source[0])
                self.assertEqual(value["raw_payload"].get("sitStart",{}).get("value",False),start)
                self.assertEqual(value["source_citations"][0]["sourceText"],source)

    def test_hueco_does_not_reinterpret_roman_grades_versions_or_unknown_tokens(self):
        for source in ("Firmware version V7","1 Moonlit Arete (V99)","1 Moonlit Arete (VX)","1 Moonlit Arete (V-7)"):
            self.assertEqual(extract_candidates(self.job,self.page(source)),[],source)
        roman=extract_candidates(self.job,self.page("Bloco\n1 Moonlit Arete V"))
        self.assertEqual(roman[0]["raw_payload"]["gradeSystem"],"font_boulder")

    def test_explicit_unnamed_hueco_traverses_keep_placeholder_and_source_wording(self):
        for text,grade,raw in (("9. ??, V0+ Trav.","V0+","??"),("9. ? (trav.) V0","V0","? (trav.)")):
            candidates=extract_candidates(self.job,self.page(text))
            self.assertEqual(len(candidates),1,candidates)
            candidate=candidates[0]
            self.assertEqual(candidate["display_name"],"Unnamed boulder 9")
            self.assertIsNone(candidate["raw_payload"]["name"]["value"])
            self.assertEqual(candidate["raw_payload"]["name"]["raw"],raw)
            self.assertEqual(candidate["raw_payload"]["grade"]["value"],grade)
            self.assertEqual(candidate["raw_payload"]["gradeSystem"],"hueco_boulder")
            self.assertEqual(candidate["source_citations"][0]["sourceText"],text)
        self.assertEqual(extract_candidates(self.job,self.page("1. Firmware revision V8. Release notes")),[])

    def test_native_table_hueco_cells_are_boulder_evidence_without_grade_conversion(self):
        row={"rowIndex":0,"cells":[{"text":"1"},{"text":"Quiet Corner"},{"text":"V4"}],"text":"1 Quiet Corner V4"}
        candidates=extract_candidates(self.job,self.page("",artifact={"tables":[{"rows":[row]}]}))
        self.assertEqual(len(candidates),1,candidates)
        self.assertEqual(candidates[0]["entity_type"],"boulder_problem")
        self.assertEqual(candidates[0]["raw_payload"]["gradeSystem"],"hueco_boulder")
        self.assertEqual(candidates[0]["raw_payload"]["grade"]["value"],"V4")

    def test_source_grade_delimiters_and_font_ligatures_keep_literal_citations(self):
        for source,name,grade in (("1. Artiﬁcial, 6a+","Artificial","6a+"),
                ("2. Wide Crack, V8.","Wide Crack","V8"),
                ("3. É tão bom, não foi? 6b","É tão bom, não foi?","6b"),
                ("4. 7 Samurai, 6c","7 Samurai","6c"),
                ("5. Open Arete, 6a+/6b","Open Arete","6a+/6b")):
            with self.subTest(source=source):
                candidates=extract_candidates(self.job,self.page(source))
                self.assertEqual(len(candidates),1,candidates)
                self.assertEqual(candidates[0]["display_name"],name)
                self.assertEqual(candidates[0]["raw_payload"]["grade"]["value"],grade)
                self.assertEqual(candidates[0]["source_citations"][0]["sourceText"],source)
                if "ﬁ" in source:self.assertIn("ﬁ",candidates[0]["raw_payload"]["name"]["raw"])
        # A table cell has no grade delimiter: its punctuation remains source
        # name evidence, including a trailing comma and a question mark.
        table={"rows":[{"rowIndex":0,"cells":[{"text":"1"},{"text":"Hello, World,"},{"text":"V7"}],"text":"1 Hello, World, V7"}]}
        candidate=extract_candidates(self.job,self.page("",artifact={"tables":[table]}))[0]
        self.assertEqual(candidate["display_name"],"Hello, World,")

    def test_qualified_parallel_table_rows_never_become_flattened_route_names(self):
        rows=[]
        for index,values in enumerate((("1","Morning Light","6a","11","River Edge","6b"),
                                      ("2","Moon Rise","6c","12","Quiet Wall","7a"))):
            rows.append({"rowIndex":index,"cells":[{"columnIndex":column,"text":text} for column,text in enumerate(values)],
                         "text":" ".join(values)})
        text="\n".join(row["text"] for row in rows)
        artifact={"tables":[{"rows":rows}],"ocrRegionSet":{"regions":[{"role":"table","ordinaryProse":True,"admittedText":text}]}}
        candidates=extract_candidates(self.job,self.page(text,artifact=artifact))
        self.assertEqual(sorted(c["display_name"] for c in candidates),["Moon Rise","Morning Light","Quiet Wall","River Edge"])
        self.assertTrue(all(" 11 " not in c["display_name"] and " 12 " not in c["display_name"] for c in candidates))

    def test_qualified_table_keeps_distinct_source_rows_and_never_borrows_neighbor_grade(self):
        rows=[]
        for index,values in enumerate((("1","Repeated Name","","8","Other Name","6b"),
                                      ("2","Repeated Name","","9","Other Name","6c"))):
            rows.append({"rowIndex":index,"cells":[{"columnIndex":column,"text":text} for column,text in enumerate(values)],"text":" ".join(values)})
        table={"kind":"qualified_region_table","renderedTableKey":"region:table","rows":rows}
        artifact={"tables":[table],"ocrRegionSet":{"regions":[{"role":"table","ordinaryProse":True,"admittedText":"\n".join(row["text"] for row in rows)}]}}
        candidates=extract_candidates(self.job,self.page("Blocos\n"+table["rows"][0]["text"],artifact=artifact))
        self.assertEqual(len(candidates),4,candidates)
        repeated=[candidate for candidate in candidates if candidate["display_name"]=="Repeated Name"]
        self.assertEqual({candidate["raw_payload"]["sourceLabel"]["value"] for candidate in repeated},{"1","2"})
        self.assertTrue(all("grade" not in candidate["raw_payload"] for candidate in repeated))
        self.assertNotEqual(repeated[0]["normalized_payload"]["tableCellIdentity"],repeated[1]["normalized_payload"]["tableCellIdentity"])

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

    def test_extracts_ordinal_single_digit_sport_route(self) -> None:
        candidates = extract_candidates(self.job, self.page("1 Tinta Roaz 5º 3"))

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["display_name"], "Tinta Roaz")
        self.assertEqual(candidates[0]["raw_payload"]["grade"]["value"], "5")
        self.assertEqual(candidates[0]["raw_payload"]["grade"]["raw"], "5º")
        self.assertEqual(candidates[0]["raw_payload"]["protection"]["value"], "3 protection points")

    def test_extracts_unknown_named_sport_route_for_review(self) -> None:
        candidates = extract_candidates(self.job, self.page("2 ? 5º 3"))

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["display_name"], "Unnamed route 2")
        self.assertIsNone(candidates[0]["raw_payload"]["name"]["value"])
        self.assertEqual(candidates[0]["raw_payload"]["name"]["raw"], "?")
        self.assertEqual(candidates[0]["raw_payload"]["grade"]["value"], "5")
        self.assertEqual(candidates[0]["raw_payload"]["sourceLabel"]["value"], "2")
        self.assertEqual(candidates[0]["raw_payload"]["protectionCount"]["value"], 3)
        self.assertEqual(candidates[0]["normalized_payload"]["sourceNameState"], "source_placeholder")
        self.assertTrue(candidates[0]["normalized_payload"]["displayNameGeneratedFromSourceLabel"])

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

    def test_does_not_treat_standalone_roman_grade_as_table_label(self) -> None:
        self.assertIsNone(_normalize_table_label("V"))
        self.assertIsNone(_normalize_table_label("V *"))
        self.assertIsNone(_normalize_table_label("V ∗"))
        self.assertEqual(_normalize_table_label("V Anti-Pasta"), "V")

    def test_extracts_sector_heading(self) -> None:
        candidates = extract_candidates(self.job, self.page("SECTOR 3: PORCO VOADOR"))

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["entity_type"], "sector")
        self.assertEqual(candidates[0]["display_name"], "PORCO VOADOR")

    def test_extracts_access_overview_sector_labels_and_gps(self) -> None:
        text = "\n".join(
            [
                "FALÉSIAS da Zona de Sesimbra Nascente",
                "A: Dente do Leão",
                "B: Varandas",
                "C: AMN Sectores Novos",
                "D: AMN -Sector Antigo",
                "GPS: (38.4470893, -9.0874187)",
            ]
        )
        candidates = extract_candidates(self.job, self.page(text))
        sectors = {candidate["display_name"]: candidate for candidate in candidates if candidate["entity_type"] == "sector"}
        access_notes = [candidate for candidate in candidates if candidate["entity_type"] == "access_note"]

        self.assertEqual(sectors["Dente do Leão"]["raw_payload"]["sourceLabel"]["value"], "A")
        self.assertEqual(sectors["Dente do Leão"]["raw_payload"]["cragName"]["value"], "Zona de Sesimbra Nascente")
        self.assertEqual(sectors["AMN - Sectores Novos"]["raw_payload"]["sourceLabel"]["value"], "C")
        self.assertEqual(sectors["AMN - Sector Antigo"]["raw_payload"]["sourceLabel"]["value"], "D")
        self.assertEqual(
            sectors["AMN - Sectores Novos"]["normalized_payload"]["cragName"],
            "Zona de Sesimbra Nascente",
        )
        self.assertEqual(len(access_notes), 1)
        self.assertIn("GPS", access_notes[0]["raw_payload"]["locationText"]["value"])

    def test_extracts_labeled_sector_parent_from_preceding_heading(self) -> None:
        text = "\n".join(
            [
                "Sectores",
                "Para o acesso à base da falésia C (Sectores Novos) e D (Sector Antigo), o carro deve ser deixado junto à estrada.",
                "Admirável Mundo Novo",
                "C -Sectores Novos",
                "D -Sector Antigo",
            ]
        )
        candidates = extract_candidates(self.job, self.page(text))
        sectors = {candidate["display_name"]: candidate for candidate in candidates if candidate["entity_type"] == "sector"}

        self.assertEqual(sectors["Sectores Novos"]["raw_payload"]["cragName"]["value"], "Admirável Mundo Novo")
        self.assertEqual(sectors["Sector Antigo"]["normalized_payload"]["cragName"], "Admirável Mundo Novo")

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

    def test_web_comments_extract_open_access_and_concise_portuguese_hazards(self) -> None:
        comments = " ".join(
            [
                "Restrições Sem restrições.",
                "Outros comentários Apesar das graduações baixas, estas vias não devem ser subestimadas.",
                "A rocha é muito quebradiça e a proteção com friends e nuts é escassa, espaçada.",
                "Houve um grande desmoronamento na face direita da falésia.",
                "Devido a esses fatores, a sensação de exposição nesta parede é significativa.",
            ]
        )
        normalized_dom_path = "main:nth-of-type(1) > section:nth-of-type(3) > div:nth-of-type(4)"
        artifact = {
            "source": {
                "kind": "web_snapshot",
                "sourceUrl": "https://www.cabodaroca.pt/sectores/cinzentos",
            },
            "textBlocks": [
                {"kind": "html_text", "blockKey": "heading", "tag": "h1", "text": "Guincho"},
                {
                    "kind": "normalized_html_text",
                    "blockKey": "comments-body",
                    "tag": "div",
                    "text": comments,
                    "normalizedHtmlDomPath": normalized_dom_path,
                    "normalizedHtmlSha256": "d" * 64,
                    "normalizedHtmlStoragePath": f"blobs/sha256/dd/{'d' * 64}",
                    "sectionKey": "cinzentos:section:3",
                    "sectionHeading": "COMENTÁRIOS",
                },
            ],
        }

        candidates = extract_candidates(self.job, self.page(comments, artifact=artifact))
        access_notes = [candidate for candidate in candidates if candidate["entity_type"] == "access_note"]
        hazards = [candidate for candidate in candidates if candidate["entity_type"] == "hazard_note"]

        self.assertEqual(len(access_notes), 1)
        self.assertEqual(access_notes[0]["raw_payload"]["status"]["value"], "open")
        self.assertEqual(access_notes[0]["raw_payload"]["note"]["value"], "Restrições Sem restrições.")
        hazard_notes = [candidate["raw_payload"]["note"]["value"] for candidate in hazards]
        self.assertTrue(any("quebradiça" in note and "escassa" in note for note in hazard_notes))
        self.assertTrue(any("desmoronamento" in note for note in hazard_notes))
        self.assertTrue(any("exposição" in note for note in hazard_notes))
        self.assertTrue(all(len(note) < 180 for note in hazard_notes))
        restriction_locator = access_notes[0]["source_citations"][0]["sourceLocator"]
        self.assertEqual(restriction_locator["normalizedHtmlDomPath"], normalized_dom_path)
        self.assertEqual(restriction_locator["normalizedHtmlSha256"], "d" * 64)
        self.assertEqual(restriction_locator["textStartCharacter"], 0)
        self.assertEqual(restriction_locator["sectionHeading"], "COMENTÁRIOS")

    def test_access_status_does_not_match_ban_inside_portuguese_abandonando(self) -> None:
        candidates = extract_candidates(
            self.job,
            self.page("Os escaladores foram gradualmente abandonando estas lajes em favor de falésias mais sólidas."),
        )

        self.assertEqual([candidate for candidate in candidates if candidate["entity_type"] == "access_note"], [])

    def test_web_note_provenance_prefers_exact_body_over_heading_substring(self) -> None:
        approach = "Dirigir até Forte do Guincho e estacionar, seguindo depois pelo trilho marcado."
        artifact = {
            "source": {
                "kind": "web_snapshot",
                "sourceUrl": "https://www.cabodaroca.pt/sectores/cinzentos",
            },
            "textBlocks": [
                {
                    "kind": "html_text",
                    "blockKey": "page-heading",
                    "tag": "h1",
                    "text": "Guincho",
                    "domPath": "body > main > h1",
                },
                {
                    "kind": "normalized_html_text",
                    "blockKey": "approach-body",
                    "tag": "div",
                    "text": approach,
                    "normalizedHtmlDomPath": "main:nth-of-type(1) > section:nth-of-type(3) > div:nth-of-type(2)",
                    "normalizedHtmlSha256": "e" * 64,
                },
            ],
        }

        candidates = extract_candidates(self.job, self.page(approach, artifact=artifact))
        approach_candidate = next(candidate for candidate in candidates if candidate["entity_type"] == "approach")
        locator = approach_candidate["source_citations"][0]["sourceLocator"]

        self.assertEqual(locator["blockKey"], "approach-body")
        self.assertNotIn("domPath", locator)
        self.assertIn("normalizedHtmlDomPath", locator)

    def test_rejects_topo_label_noise(self) -> None:
        candidates = extract_candidates(self.job, self.page("4 **** 7b\n**** 6\n7 6b ****"))

        self.assertEqual(candidates, [])

    def test_rejects_material_and_approach_prose_as_routes(self) -> None:
        text = "\n".join(
            [
                "A caminhada dura cerca de 5 minutos.",
                "A caminhadadura cercade 5 minutos.",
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
        self.assertEqual(candidates[0]["normalized_payload"]["sourceNameState"], "source_placeholder")

    def test_normalizes_redacted_boulder_project_names(self) -> None:
        candidates = extract_candidates(self.job, self.page("Bloco da Prisao\n7 **** Proj."))

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["entity_type"], "boulder_problem")
        self.assertEqual(candidates[0]["display_name"], "Unnamed boulder 7")
        self.assertEqual(candidates[0]["raw_payload"]["name"]["raw"], "****")
        self.assertEqual(candidates[0]["raw_payload"]["sourceLabel"]["value"], "7")
        self.assertEqual(candidates[0]["normalized_payload"]["sourceNameState"], "source_placeholder")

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

    def test_rejects_project_rows_with_count_as_route_grade(self) -> None:
        candidates = extract_candidates(self.job, self.page("11 Proj. 6"))

        self.assertEqual(candidates, [])

    def test_extracts_unnamed_project_only_boulder_rows(self) -> None:
        candidates = extract_candidates(
            self.job,
            self.page("SECTOR 2: ENDOMORFISMO\n8 Proj. Arranque sobre o bloco.\n10 CS Proj. Extraprumo."),
        )
        boulders = [candidate for candidate in candidates if candidate["entity_type"] == "boulder_problem"]

        self.assertEqual([candidate["display_name"] for candidate in boulders], ["Unnamed boulder 8", "Unnamed boulder 10"])
        self.assertEqual(boulders[0]["raw_payload"]["sourceLabel"]["value"], "8")
        self.assertEqual(boulders[1]["raw_payload"]["sourceLabel"]["value"], "10")
        self.assertEqual(boulders[0]["normalized_payload"]["sourceNameState"], "source_placeholder")
        self.assertEqual(boulders[1]["normalized_payload"]["sourceNameState"], "source_placeholder")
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

    def test_extracts_noisy_two_column_rendered_table_rows(self) -> None:
        artifact = {
            "tables": [
                {
                    "renderedTableKey": "page-0005-rot-0-table-0",
                    "extractor": "img2table-tesseract-rendered-page",
                    "extractorVersion": "0.1.0",
                    "orientationDegrees": 0,
                    "tableIndex": 0,
                    "rows": [
                        {
                            "rowIndex": 0,
                            "text": "Nome Grau Nome Grau",
                            "cells": [
                                {"columnIndex": 0, "text": ""},
                                {"columnIndex": 1, "text": "Nome"},
                                {"columnIndex": 2, "text": "Grau"},
                                {"columnIndex": 3, "text": ""},
                                {"columnIndex": 4, "text": "Nome"},
                                {"columnIndex": 5, "text": "Grau"},
                            ],
                        },
                        {
                            "rowIndex": 1,
                            "text": "Placa do Gigante Proj 24 Calo do amor 6a+",
                            "cells": [
                                {"columnIndex": 0, "text": ""},
                                {"columnIndex": 1, "text": "Placa do Gigante"},
                                {"columnIndex": 2, "text": "Proj"},
                                {"columnIndex": 3, "text": "24"},
                                {"columnIndex": 4, "text": "Calo do amor"},
                                {"columnIndex": 5, "text": "6a+"},
                            ],
                        },
                        {
                            "rowIndex": 16,
                            "text": "Rei Ubu Ta Cs 39 Bicho-do-mato Tat+ Cs",
                            "cells": [
                                {"columnIndex": 0, "text": ""},
                                {"columnIndex": 1, "text": "Rei Ubu"},
                                {"columnIndex": 2, "text": "Ta Cs"},
                                {"columnIndex": 3, "text": "39"},
                                {"columnIndex": 4, "text": "Bicho-do-mato"},
                                {"columnIndex": 5, "text": "Tat+ Cs"},
                            ],
                        },
                        {
                            "rowIndex": 20,
                            "text": "20 Concha 6c/7a+Cs 43 La Serpent 7%",
                            "cells": [
                                {"columnIndex": 0, "text": "20"},
                                {"columnIndex": 1, "text": "Concha"},
                                {"columnIndex": 2, "text": "6c/7a+Cs"},
                                {"columnIndex": 3, "text": "43"},
                                {"columnIndex": 4, "text": "La Serpent"},
                                {"columnIndex": 5, "text": "7%"},
                            ],
                        },
                    ],
                }
            ]
        }
        candidates = extract_candidates(self.job, self.page("BLOCO DO GIGANTE", artifact=artifact))
        by_name = {candidate["display_name"]: candidate for candidate in candidates if candidate["entity_type"] == "boulder_problem"}

        self.assertIn("Placa do Gigante", by_name)
        self.assertIn("Calo do amor", by_name)
        self.assertIn("Rei Ubu", by_name)
        self.assertIn("Bicho-do-mato", by_name)
        self.assertIn("Concha", by_name)
        self.assertIn("La Serpent", by_name)
        self.assertEqual(by_name["Placa do Gigante"]["raw_payload"]["sourceLabel"]["value"], "1")
        self.assertEqual(by_name["Bicho-do-mato"]["raw_payload"]["sourceLabel"]["value"], "39")
        self.assertEqual(by_name["Rei Ubu"]["raw_payload"]["grade"]["value"], "7A")
        self.assertEqual(by_name["Bicho-do-mato"]["raw_payload"]["grade"]["value"], "7A+")
        self.assertEqual(by_name["La Serpent"]["raw_payload"]["grade"]["value"], "7B")

    def test_extracts_rendered_route_table_with_protection_column(self) -> None:
        artifact = {
            "tables": [
                {
                    "renderedTableKey": "page-0002-rot-0-table-0",
                    "extractor": "img2table-tesseract-rendered-page",
                    "extractorVersion": "0.1.0",
                    "orientationDegrees": 0,
                    "tableIndex": 0,
                    "rows": [
                        {
                            "rowIndex": 0,
                            "text": "N Nome Grau Protecções",
                            "cells": [
                                {"columnIndex": 0, "text": "N"},
                                {"columnIndex": 1, "text": "Nome"},
                                {"columnIndex": 2, "text": "Grau"},
                                {"columnIndex": 3, "text": "Protecções"},
                            ],
                        },
                        {
                            "rowIndex": 1,
                            "text": "11 Solteira na Gruta 6a 7",
                            "cells": [
                                {"columnIndex": 0, "text": "11"},
                                {"columnIndex": 1, "text": "Solteira na Gruta"},
                                {"columnIndex": 2, "text": "6a"},
                                {"columnIndex": 3, "text": "7"},
                            ],
                        },
                        {
                            "rowIndex": 2,
                            "text": "2 ? 5º 3",
                            "cells": [
                                {"columnIndex": 0, "text": "2"},
                                {"columnIndex": 1, "text": "?"},
                                {"columnIndex": 2, "text": "5º"},
                                {"columnIndex": 3, "text": "3"},
                            ],
                        },
                        {
                            "rowIndex": 3,
                            "text": "1 Tinta Roaz 5º 3",
                            "cells": [
                                {"columnIndex": 0, "text": "1"},
                                {"columnIndex": 1, "text": "Tinta Roaz"},
                                {"columnIndex": 2, "text": "5º"},
                                {"columnIndex": 3, "text": "3"},
                            ],
                        },
                        {
                            "rowIndex": 4,
                            "text": "Rosa dos Ventos 2ºL 7a 9",
                            "cells": [
                                {"columnIndex": 1, "text": "Rosa dos Ventos 2ºL"},
                                {"columnIndex": 2, "text": "7a"},
                                {"columnIndex": 3, "text": "9"},
                            ],
                        },
                        {
                            "rowIndex": 5,
                            "text": "23 Terra Treme 6a C",
                            "cells": [
                                {"columnIndex": 0, "text": "23"},
                                {"columnIndex": 1, "text": "Terra Treme"},
                                {"columnIndex": 2, "text": "6a"},
                                {"columnIndex": 3, "text": "C"},
                            ],
                        },
                        {
                            "rowIndex": 6,
                            "text": "6 O projecto ?",
                            "cells": [
                                {"columnIndex": 0, "text": "6"},
                                {"columnIndex": 1, "text": "O projecto"},
                                {"columnIndex": 2, "text": "?"},
                            ],
                        },
                    ],
                }
            ]
        }
        candidates = extract_candidates(self.job, self.page("AMN guide table", artifact=artifact))
        by_name = {candidate["display_name"]: candidate for candidate in candidates if candidate["entity_type"] == "sport_route"}

        self.assertEqual(by_name["Solteira na Gruta"]["raw_payload"]["grade"]["value"], "6a")
        self.assertEqual(by_name["Solteira na Gruta"]["raw_payload"]["protectionCount"]["value"], 7)
        self.assertEqual(by_name["Tinta Roaz"]["raw_payload"]["grade"]["value"], "5")
        self.assertEqual(by_name["Tinta Roaz"]["raw_payload"]["sourceLabel"]["value"], "1")
        self.assertEqual(by_name["Tinta Roaz"]["raw_payload"]["protectionCount"]["value"], 3)
        self.assertEqual(by_name["Unnamed route 2"]["raw_payload"]["grade"]["value"], "5")
        self.assertEqual(by_name["Unnamed route 2"]["raw_payload"]["protectionCount"]["value"], 3)
        self.assertEqual(by_name["Rosa dos Ventos 2ºL"]["raw_payload"]["grade"]["value"], "7a")
        self.assertEqual(by_name["Rosa dos Ventos 2ºL"]["raw_payload"]["protectionCount"]["value"], 9)
        self.assertEqual(by_name["Terra Treme"]["raw_payload"]["rawProtectionText"]["value"], "C")
        self.assertEqual(by_name["O projecto"]["raw_payload"]["grade"]["value"], "?")
        self.assertEqual(by_name["O projecto"]["raw_payload"]["grade"]["raw"], "?")
        self.assertEqual(by_name["O projecto"]["raw_payload"]["sourceLabel"]["value"], "6")

    def test_normalizes_source_font_grade_glyphs_from_rendered_tables(self) -> None:
        artifact = {
            "tables": [
                {
                    "renderedTableKey": "page-0008-rot-0-table-0",
                    "extractor": "img2table-tesseract-rendered-page",
                    "extractorVersion": "0.1.1",
                    "orientationDegrees": 0,
                    "tableIndex": 0,
                    "rows": [
                        {
                            "rowIndex": 6,
                            "text": "32 Paraolimpico A%",
                            "cells": [
                                {"columnIndex": 3, "text": "32"},
                                {"columnIndex": 4, "text": "Paraolimpico"},
                                {"columnIndex": 5, "text": "A%"},
                            ],
                        },
                        {
                            "rowIndex": 8,
                            "text": "Cunilingus $1",
                            "cells": [
                                {"columnIndex": 0, "text": ""},
                                {"columnIndex": 1, "text": "Cunilingus"},
                                {"columnIndex": 2, "text": "$1"},
                            ],
                        },
                        {
                            "rowIndex": 18,
                            "text": "Ponta de Aquiles $1%",
                            "cells": [
                                {"columnIndex": 3, "text": ""},
                                {"columnIndex": 4, "text": "Ponta de Aquiles"},
                                {"columnIndex": 5, "text": "$1%"},
                            ],
                        },
                    ],
                }
            ]
        }
        candidates = extract_candidates(self.job, self.page("BLOCO DA TAPADA", artifact=artifact))
        by_name = {candidate["display_name"]: candidate for candidate in candidates if candidate["entity_type"] == "boulder_problem"}

        self.assertEqual(by_name["Paraolimpico"]["raw_payload"]["grade"]["value"], "7A+")
        self.assertEqual(by_name["Cunilingus"]["raw_payload"]["grade"]["value"], "6A")
        self.assertEqual(by_name["Ponta de Aquiles"]["raw_payload"]["grade"]["value"], "6A+")
        self.assertIn("$1%", by_name["Ponta de Aquiles"]["source_citations"][0]["sourceText"])

    def test_extracts_unlabeled_rendered_table_name_grade_pairs(self) -> None:
        artifact = {
            "tables": [
                {
                    "renderedTableKey": "page-0006-rot-0-table-1",
                    "extractor": "img2table-tesseract-rendered-page",
                    "extractorVersion": "0.1.0",
                    "orientationDegrees": 0,
                    "tableIndex": 1,
                    "rows": [
                        {
                            "rowIndex": 0,
                            "text": "Nome Grau Nome Grau",
                            "cells": [
                                {"columnIndex": 0, "text": "Nome"},
                                {"columnIndex": 1, "text": "Grau"},
                                {"columnIndex": 2, "text": "Nome"},
                                {"columnIndex": 3, "text": "Grau"},
                            ],
                        },
                        {
                            "rowIndex": 3,
                            "text": "Biaresta Ta Cs Banho de Cobra Tat",
                            "cells": [
                                {"columnIndex": 0, "text": "Biaresta"},
                                {"columnIndex": 1, "text": "Ta Cs"},
                                {"columnIndex": 2, "text": "Banho de Cobra"},
                                {"columnIndex": 3, "text": "Tat"},
                            ],
                        },
                        {
                            "rowIndex": 4,
                            "text": "Filo Impossível Ta Cs Perigo Eminente Tb+",
                            "cells": [
                                {"columnIndex": 0, "text": "Filo Impossível"},
                                {"columnIndex": 1, "text": "Ta Cs"},
                                {"columnIndex": 2, "text": "Perigo Eminente"},
                                {"columnIndex": 3, "text": "Tb+"},
                            ],
                        },
                    ],
                }
            ]
        }
        candidates = extract_candidates(self.job, self.page("BLOCO DA PRISAO", artifact=artifact))
        by_name = {candidate["display_name"]: candidate for candidate in candidates if candidate["entity_type"] == "boulder_problem"}

        self.assertEqual(by_name["Biaresta"]["raw_payload"]["grade"]["value"], "7A")
        self.assertEqual(by_name["Banho de Cobra"]["raw_payload"]["grade"]["value"], "7A+")
        self.assertEqual(by_name["Perigo Eminente"]["raw_payload"]["grade"]["value"], "7B+")

    def test_splits_merged_rendered_table_names_with_multiple_grades(self) -> None:
        artifact = {
            "tables": [
                {
                    "renderedTableKey": "page-0008-rot-0-table-0",
                    "extractor": "img2table-tesseract-rendered-page",
                    "extractorVersion": "0.1.0",
                    "orientationDegrees": 0,
                    "tableIndex": 0,
                    "rows": [
                        {
                            "rowIndex": 1,
                            "text": "Cardeal da Tapada 6b Cs 27 Arca de Noé Arca de Dragão (saída no 28 7b Cs 7b+ Cs",
                            "cells": [
                                {"columnIndex": 0, "text": ""},
                                {"columnIndex": 1, "text": "Cardeal da Tapada"},
                                {"columnIndex": 2, "text": "6b Cs"},
                                {"columnIndex": 3, "text": "27"},
                                {"columnIndex": 4, "text": "Arca de Noé Arca de Dragão (saída no 28"},
                                {"columnIndex": 5, "text": "7b Cs 7b+ Cs"},
                            ],
                        },
                        {
                            "rowIndex": 12,
                            "text": "12 Marés Vivas Éden Traverse (desde dentro) 6C+ Cs 6C+ Cs",
                            "cells": [
                                {"columnIndex": 0, "text": "12"},
                                {"columnIndex": 1, "text": "Marés Vivas Éden Traverse (desde dentro)"},
                                {"columnIndex": 2, "text": "6C+ Cs 6C+ Cs"},
                            ],
                        },
                        {
                            "rowIndex": 13,
                            "text": "39 Planador (saida pela esq.) Planador à Morte (saída pela dir Al Te",
                            "cells": [
                                {"columnIndex": 0, "text": ""},
                                {"columnIndex": 1, "text": ""},
                                {"columnIndex": 2, "text": ""},
                                {"columnIndex": 3, "text": "39"},
                                {"columnIndex": 4, "text": "Planador (saida pela esq.) Planador à Morte (saída pela dir"},
                                {"columnIndex": 5, "text": "Al Te"},
                            ],
                        },
                    ],
                }
            ]
        }
        candidates = extract_candidates(self.job, self.page("BLOCO DA TAPADA", artifact=artifact))
        by_name = {candidate["display_name"]: candidate for candidate in candidates if candidate["entity_type"] == "boulder_problem"}

        self.assertEqual(by_name["Arca de Noé"]["raw_payload"]["grade"]["value"], "7B")
        self.assertEqual(by_name["Arca de Dragão (saída no 28)"]["raw_payload"]["grade"]["value"], "7B+")
        self.assertEqual(by_name["Marés Vivas"]["raw_payload"]["grade"]["value"], "6C+")
        self.assertEqual(by_name["Éden Traverse (desde dentro)"]["raw_payload"]["grade"]["value"], "6C+")
        self.assertIn("Planador (saida pela esq.)", by_name)
        self.assertEqual(by_name["Planador (saida pela esq.)"]["raw_payload"]["grade"]["value"], "7A")
        self.assertEqual(by_name["Planador à Morte (saída pela dir)"]["raw_payload"]["grade"]["value"], "7C")

    def test_skips_non_project_placeholder_rendered_table_rows(self) -> None:
        artifact = {
            "tables": [
                {
                    "renderedTableKey": "page-0008-rot-0-table-0",
                    "extractor": "img2table-tesseract-rendered-page",
                    "extractorVersion": "0.1.0",
                    "orientationDegrees": 0,
                    "tableIndex": 0,
                    "rows": [
                        {
                            "rowIndex": 18,
                            "text": "18 **** V+ 44 Ponta de Aquiles $1%",
                            "cells": [
                                {"columnIndex": 0, "text": "18"},
                                {"columnIndex": 1, "text": "****"},
                                {"columnIndex": 2, "text": "V+"},
                                {"columnIndex": 3, "text": ""},
                                {"columnIndex": 4, "text": "Ponta de Aquiles"},
                                {"columnIndex": 5, "text": "$1%"},
                            ],
                        },
                        {
                            "rowIndex": 19,
                            "text": "13 **** Proj.",
                            "cells": [
                                {"columnIndex": 0, "text": "13"},
                                {"columnIndex": 1, "text": "****"},
                                {"columnIndex": 2, "text": "Proj."},
                            ],
                        },
                    ],
                }
            ]
        }
        candidates = extract_candidates(self.job, self.page("BLOCO DA TAPADA", artifact=artifact))
        boulders = [candidate for candidate in candidates if candidate["entity_type"] == "boulder_problem"]
        by_name = {candidate["display_name"]: candidate for candidate in boulders}

        self.assertNotIn("Unnamed boulder 18", by_name)
        self.assertIn("Ponta de Aquiles", by_name)
        self.assertEqual(by_name["Ponta de Aquiles"]["raw_payload"]["grade"]["value"], "6A+")
        self.assertIn("Unnamed boulder 13", by_name)
        self.assertEqual(by_name["Unnamed boulder 13"]["normalized_payload"]["sourceNameState"], "source_placeholder")

    def test_rejects_rendered_sector_and_access_table_as_routes(self) -> None:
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
                            "rowIndex": 1,
                            "text": "SECTOR: Bikini Endomorfismo Porco Voador Preto e Branco",
                            "cells": [
                                {"columnIndex": 0, "text": "SECTOR:"},
                                {"columnIndex": 1, "text": "Bikini"},
                                {"columnIndex": 2, "text": "Endomorfismo"},
                                {"columnIndex": 3, "text": "Porco Voador"},
                                {"columnIndex": 4, "text": "Preto e Branco"},
                            ],
                        },
                        {
                            "rowIndex": 2,
                            "text": "ACESSO: A partir de Cascais",
                            "cells": [
                                {"columnIndex": 0, "text": "ACESSO:"},
                                {"columnIndex": 1, "text": "A partir de Cascais"},
                                {"columnIndex": 2, "text": "A partir de Cascais"},
                                {"columnIndex": 3, "text": "A partir de Cascais"},
                                {"columnIndex": 4, "text": "A partir de Cascais"},
                            ],
                        },
                    ],
                }
            ]
        }
        candidates = extract_candidates(self.job, self.page("BLOCOS DA BAIA DO MEXILHOEIRO", artifact=artifact))
        route_types = {candidate["entity_type"] for candidate in candidates}

        self.assertNotIn("sport_route", route_types)
        self.assertNotIn("boulder_problem", route_types)

    def test_skips_rendered_table_fallback_names_made_only_of_ocr_filler(self) -> None:
        artifact = {
            "tables": [
                {
                    "renderedTableKey": "page-0008-rot-0-table-0",
                    "extractor": "img2table-tesseract-rendered-page",
                    "extractorVersion": "0.1.1",
                    "orientationDegrees": 0,
                    "tableIndex": 0,
                    "rows": [
                        {
                            "rowIndex": 21,
                            "text": "21 eo $1 ny Vv",
                            "cells": [
                                {"columnIndex": 0, "text": "21"},
                                {"columnIndex": 1, "text": "eo"},
                                {"columnIndex": 2, "text": "$1"},
                                {"columnIndex": 3, "text": "ny"},
                                {"columnIndex": 4, "text": ""},
                                {"columnIndex": 5, "text": "Vv"},
                            ],
                        },
                    ],
                }
            ]
        }
        candidates = extract_candidates(self.job, self.page("BLOCO DA TAPADA", artifact=artifact))

        self.assertEqual(candidates, [])

    def test_extracts_boulders_from_reversed_vertical_pdf_words(self) -> None:
        def vertical_word(text: str, x: float, y: float) -> dict:
            return {
                "text": text[::-1],
                "boundingBox": {"x": x, "y": y, "width": 0.006, "height": 0.02},
                "upright": False,
                "direction": "ttb",
            }

        artifact = {
            "textBlocks": [
                {
                    "kind": "pdf_text_line",
                    "text": "reversed vertical table words",
                    "words": [
                        vertical_word("1", 0.10, 0.87),
                        vertical_word("6b", 0.10, 0.66),
                        vertical_word("Sakana", 0.10, 0.81),
                        vertical_word("2", 0.13, 0.87),
                        vertical_word("7a/a+", 0.13, 0.66),
                        vertical_word("Morto", 0.13, 0.79),
                        vertical_word("Ponto", 0.13, 0.82),
                        vertical_word("4", 0.16, 0.87),
                        vertical_word("7c+", 0.16, 0.66),
                        vertical_word("Mata", 0.16, 0.79),
                        vertical_word("Cavalo", 0.16, 0.82),
                        vertical_word("10", 0.19, 0.87),
                        vertical_word("Proj.", 0.19, 0.66),
                    ],
                }
            ]
        }
        candidates = extract_candidates(self.job, self.page("OTCET OD OLAVAC\nemoN\nuarG", artifact=artifact))
        by_name = {candidate["display_name"]: candidate for candidate in candidates if candidate["entity_type"] == "boulder_problem"}

        self.assertEqual(by_name["Sakana"]["raw_payload"]["grade"]["value"], "6B")
        self.assertEqual(by_name["Ponto Morto"]["raw_payload"]["sourceLabel"]["value"], "2")
        self.assertEqual(by_name["Cavalo Mata"]["raw_payload"]["grade"]["value"], "7C+")
        self.assertEqual(by_name["Unnamed boulder 10"]["raw_payload"]["sourceLabel"]["value"], "10")
        self.assertEqual(by_name["Sakana"]["normalized_payload"]["extractionSubsource"], "reversed_pdf_text_table")

    def test_separates_glued_pitch_marker_from_route_name(self) -> None:
        candidates = extract_candidates(self.job, self.page("37 Poseidon1ºL. 6b"))

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["display_name"], "Poseidon 1ºL.")
        self.assertEqual(candidates[0]["raw_payload"]["name"]["raw"], "Poseidon1ºL.")

    def test_preserves_expo_warning_on_boulder_candidates(self) -> None:
        candidates = extract_candidates(
            self.job,
            self.page("BLOCO DA TAPADA\n4 Fight Simulater 6c EXPO!"),
        )
        boulders = [candidate for candidate in candidates if candidate["entity_type"] == "boulder_problem"]

        fight = next(candidate for candidate in boulders if candidate["display_name"] == "Fight Simulater")
        self.assertEqual(fight["raw_payload"]["grade"]["value"], "6C")
        self.assertEqual(fight["normalized_payload"]["safetyWarnings"], ["EXPO"])

    def test_preserves_expo_warning_from_rendered_table_row_cells(self) -> None:
        artifact = {
            "tables": [
                {
                    "renderedTableKey": "docling-page-2-table-0",
                    "extractor": "docling",
                    "rows": [
                        {
                            "rowIndex": 9,
                            "text": "9 Império dos Sentados CS 7a",
                            "cells": [
                                {"columnIndex": 0, "text": "9"},
                                {"columnIndex": 1, "text": "Império dos Sentados"},
                                {"columnIndex": 2, "text": "CS"},
                                {"columnIndex": 3, "text": "7a"},
                                {"columnIndex": 4, "text": "EXPO"},
                            ],
                        }
                    ],
                }
            ]
        }
        candidates = extract_candidates(self.job, self.page("BLOCO DA TAPADA", artifact=artifact))
        boulders = [candidate for candidate in candidates if candidate["entity_type"] == "boulder_problem"]

        imperio = next(candidate for candidate in boulders if candidate["display_name"] == "Império dos Sentados")
        self.assertEqual(imperio["raw_payload"]["grade"]["value"], "7A")
        self.assertEqual(imperio["normalized_payload"]["safetyWarnings"], ["EXPO"])
        self.assertTrue(
            any(
                isinstance(citation.get("sourceText"), str) and "EXPO" in citation["sourceText"]
                for citation in imperio["source_citations"]
            )
        )

    def test_preserves_project_placeholder_name_with_expo_from_rendered_table(self) -> None:
        artifact = {
            "tables": [
                {
                    "renderedTableKey": "docling-page-3-table-0",
                    "extractor": "docling",
                    "rows": [
                        {
                            "rowIndex": 10,
                            "text": "8 Proj. EXPO",
                            "cells": [
                                {"columnIndex": 0, "text": "8"},
                                {"columnIndex": 1, "text": "Proj."},
                                {"columnIndex": 4, "text": "EXPO"},
                            ],
                        }
                    ],
                }
            ]
        }
        candidates = extract_candidates(self.job, self.page("SECTOR 2: ENDOMORFISMO", artifact=artifact))
        by_name = {candidate["display_name"]: candidate for candidate in candidates if candidate["entity_type"] == "boulder_problem"}

        proj = by_name["Proj"]
        self.assertNotIn("grade", proj["raw_payload"])
        self.assertEqual(proj["raw_payload"]["sourceLabel"]["value"], "8")
        self.assertEqual(proj["normalized_payload"]["safetyWarnings"], ["EXPO"])
        self.assertTrue(
            any(
                isinstance(citation.get("sourceText"), str) and "8 Proj. EXPO" in citation["sourceText"]
                for citation in proj["source_citations"]
            )
        )

    def test_rejects_author_biographies_as_approach_notes(self) -> None:
        text = "\n".join(
            [
                "Jose Carlos Sousa - Escalador desde1982, frequentou a Escola de Alta Montanha de Benasque.",
                "Ana Marisa Correia - Escaladora desde 1998, Licenciada em Ensino Basico e Educacao Fisica.",
            ]
        )
        candidates = extract_candidates(self.job, self.page(text))

        self.assertEqual(candidates, [])

    def test_access_note_preserves_page_citation_and_visual_provenance(self) -> None:
        artifact = {
            "textBlocks": [
                {
                    "boundingBox": {
                        "height": 0,
                        "width": 0.4968250370370372,
                        "x": 0.03133333333333334,
                        "y": 0.18633657005241538,
                    },
                    "confidence": 0.9,
                    "doclingType": "TextItem",
                    "kind": "docling_text",
                    "label": "text",
                    "selfRef": "#/texts/20",
                    "text": "No Sector D, o acesso pode ser feito pela base ou pelo topo.",
                }
            ]
        }
        candidates = extract_candidates(
            self.job,
            self.page(
                "No Sector D, o acesso pode ser feito pela base ou pelo topo.",
                artifact=artifact,
                image_storage_path="/app/storage/pages/05d39371-de10-4bb8-b00a-30e29f2ef3a1/page-0003.png",
                page_number=3,
            ),
        )
        access_note = next(candidate for candidate in candidates if candidate["entity_type"] == "access_note")

        self.assertEqual(
            access_note["display_name"],
            "No Sector D, o acesso pode ser feito pela base ou pelo topo",
        )
        citation = access_note["source_citations"][0]
        self.assertEqual(citation["pageNumber"], 3)
        self.assertEqual(
            citation["imageStoragePath"],
            "/app/storage/pages/05d39371-de10-4bb8-b00a-30e29f2ef3a1/page-0003.png",
        )
        self.assertEqual(citation["pageWidth"], 1000)
        self.assertEqual(citation["pageHeight"], 1400)
        self.assertEqual(citation["textBlock"]["selfRef"], "#/texts/20")
        self.assertEqual(citation["textBlock"]["boundingBox"]["x"], 0.03133333333333334)

    def test_html_table_uses_semantic_headers_and_web_citation_provenance(self) -> None:
        row_text = "1 Força na Verga Hard-grito 6c Traditional"
        artifact = {
            "source": {
                "kind": "web_snapshot",
                "sourceUrl": "https://www.cabodaroca.pt/sectores/espinhaco?table_page=1",
                "canonicalUrl": "https://www.cabodaroca.pt/sectores/espinhaco?table_page=1",
                "capturedAt": "2026-08-10T10:15:00Z",
                "snapshotSha256": "a" * 64,
                "contentSha256": "b" * 64,
                "semanticSha256": "c" * 64,
            },
            "textBlocks": [
                {
                    "kind": "html_text",
                    "blockKey": "route-row-1",
                    "text": row_text,
                    "domPath": "main > table > tbody > tr:nth-child(1)",
                    "boundingBox": {"x": 0.1, "y": 0.2, "width": 0.8, "height": 0.05},
                }
            ],
            "tables": [
                {
                    "kind": "html_table",
                    "tableKey": "routes-page-1",
                    "renderedTableKey": "routes-page-1",
                    "extractor": "web-snapshot-dom",
                    "headers": ["#", "Sub Sector", "Route Name", "Grade", "Style"],
                    "rows": [
                        {
                            "rowIndex": 0,
                            "text": row_text,
                            "domPath": "main > table > tbody > tr:nth-child(1)",
                            "cells": [
                                {"columnIndex": 0, "text": "1"},
                                {"columnIndex": 1, "text": "Força na Verga"},
                                {"columnIndex": 2, "text": "Hard-grito"},
                                {"columnIndex": 3, "text": "6c"},
                                {"columnIndex": 4, "text": "Traditional"},
                            ],
                        }
                    ],
                }
            ],
        }
        candidates = extract_candidates(
            self.job,
            self.page(
                "Espinhaço route table",
                artifact=artifact,
                source_page_id="33333333-3333-3333-3333-333333333333",
            ),
        )

        route = next(candidate for candidate in candidates if candidate["display_name"] == "Hard-grito")
        self.assertEqual(route["entity_type"], "sport_route")
        self.assertEqual(route["raw_payload"]["grade"]["value"], "6c")
        self.assertEqual(route["normalized_payload"]["extractionSubsource"], "html_table")
        self.assertEqual(route["normalized_payload"]["tableContext"]["subsector"], "Força na Verga")
        citation = route["source_citations"][0]
        self.assertEqual(citation["sourcePageId"], "33333333-3333-3333-3333-333333333333")
        self.assertEqual(citation["sourceUrl"], "https://www.cabodaroca.pt/sectores/espinhaco?table_page=1")
        self.assertEqual(citation["capturedAt"], "2026-08-10T10:15:00Z")
        self.assertEqual(citation["snapshotSha256"], "a" * 64)
        self.assertEqual(citation["contentSha256"], "b" * 64)
        self.assertEqual(citation["semanticSha256"], "c" * 64)
        self.assertEqual(citation["sourceLocator"]["kind"], "html_table")
        self.assertEqual(citation["sourceLocator"]["tableKey"], "routes-page-1")
        self.assertEqual(citation["sourceLocator"]["domPath"], "main > table > tbody > tr:nth-child(1)")
        grade_citation = route["raw_payload"]["grade"]["citation"]
        self.assertEqual(grade_citation["sourceLocator"]["tableKey"], "routes-page-1")
        self.assertEqual(grade_citation["sourceLocator"]["rowIndex"], 0)

    def condition_table(self, headers, rows, *, inline_headers=False):
        values = [headers, *rows] if inline_headers else rows
        table = {"kind":"qualified_region_table", "renderedTableKey":"condition-grid",
                 "rows":[{"rowIndex":index, "text":" ".join(values),
                     "cells":[{"columnIndex":column,"text":value} for column,value in enumerate(values)]}
                     for index,values in enumerate(values)]}
        if not inline_headers:
            table["headers"] = headers
        return self.page("", artifact={"tables":[table],"ocrRegionSet":{"regions":[]}})

    def test_named_condition_grades_preserve_each_source_column_without_selecting_grade(self):
        headers=["Ref. and Name","Grade wet","Grade dry","Other Info"]
        for inline in (False,True):
            candidates=extract_candidates(self.job,self.condition_table(headers,
                [["2- North Face","6b+","7a","Sharp holds"],["3– South Face","6a","=","A shaded start"]],inline_headers=inline))
            self.assertEqual([item["display_name"] for item in candidates],["North Face","South Face"])
            for candidate in candidates:
                self.assertNotIn("grade",candidate["raw_payload"])
                self.assertNotIn("gradeSystem",candidate["raw_payload"])
                self.assertEqual(candidate["raw_payload"]["tableContext"],candidate["normalized_payload"]["tableContext"])
            self.assertEqual(candidates[0]["raw_payload"]["sourceLabel"]["value"],"2")
            self.assertEqual(candidates[0]["raw_payload"]["tableContext"]["gradeVariants"],
                [{"columnIndex":1,"header":"Grade wet","rawValue":"6b+","grade":"6b+"},
                 {"columnIndex":2,"header":"Grade dry","rawValue":"7a","grade":"7a"}])
            self.assertEqual(candidates[1]["raw_payload"]["tableContext"]["gradeVariants"][1],
                {"columnIndex":2,"header":"Grade dry","rawValue":"="})

    def test_unnamed_grade_conditions_require_multiple_literal_grade_cells_and_keep_headers(self):
        page=self.condition_table(["Ref. and Name","Low water","Low water + Traverse","Quality"],
            [["1- Cedar","6a","6b","3"],["2- Birch","6b+","6c","4"],["3- Pine","6c","=","5"]],inline_headers=True)
        candidates=extract_candidates(self.job,page)
        self.assertEqual(len(candidates),3)
        variants=candidates[-1]["raw_payload"]["tableContext"]["gradeVariants"]
        self.assertEqual([variant["header"] for variant in variants],["Low water","Low water + Traverse"])
        self.assertNotIn("equivalentToColumnIndex",variants[1])
        self.assertNotIn("grade",candidates[-1]["raw_payload"])

    def test_named_counts_and_ratings_do_not_become_grades_or_override_numeric_route_names(self):
        for headers,rows in ((["Name","Length","Quality"],[["7 Samurai","5","4"],["9 Lives","6","3"]]),
                             (["Name","Low water","Description"],[["Rocky","?","5 moves"],["Mossy","=","6 meters"]])):
            self.assertEqual(extract_candidates(self.job,self.condition_table(headers,rows)),[])
        route=extract_candidates(self.job,self.condition_table(["Name","Grade"],[["7 Samurai","6a"]]))[0]
        self.assertEqual(route["display_name"],"7 Samurai")
        self.assertNotIn("sourceLabel",route["raw_payload"])

    def test_repeated_name_headers_keep_separate_panels_and_no_conditional_grade_invention(self):
        candidates=extract_candidates(self.job,self.condition_table(["No","Nome","Grau","No","Nome","Grau"],
            [["1","Cedar","6a","2","Birch","6b"]],inline_headers=True))
        self.assertEqual([candidate["display_name"] for candidate in candidates],["Cedar","Birch"])
        self.assertEqual([candidate["raw_payload"]["grade"]["value"] for candidate in candidates],["6a","6b"])
        self.assertTrue(all(not candidate["raw_payload"].get("tableContext",{}).get("gradeVariants") for candidate in candidates))

    def test_html_table_explicit_route_metadata_overrides_page_boulder_prose(self) -> None:
        headers = ["#", "Sub Sector", "Route Name", "Grade", "Quality", "Style", "Type"]

        def table_row(row_index: int, values: list[str]) -> dict:
            return {
                "rowIndex": row_index,
                "text": " | ".join(values),
                "domPath": f"main > table > tbody > tr:nth-child({row_index})",
                "cells": [
                    {"columnIndex": column_index, "text": value}
                    for column_index, value in enumerate(values)
                ],
            }

        rows = [
            table_row(
                1,
                [
                    "1",
                    "Cinzentos",
                    "Passamão / Corrimão da lagoa Copiar",
                    "III",
                    "1",
                    "Traditional",
                    "Single",
                ],
            ),
            table_row(2, ["2", "Cinzentos", "Via da crista", "III+", "1", "Traditional", "Single"]),
            table_row(
                3,
                [
                    "3",
                    "Cinzentos",
                    "Via da lagoa dos ouriços",
                    "III+ (+V top rope variants)",
                    "1",
                    "Traditional",
                    "Single",
                ],
            ),
            table_row(
                4,
                ["4", "Cinzentos", "Via à esquerda dos tectos", "IV", "1", "Traditional", "Single"],
            ),
        ]
        artifact = {
            "source": {
                "kind": "web_snapshot",
                "sourceUrl": "https://www.cabodaroca.pt/sectores/cinzentos",
            },
            "tables": [
                {
                    "kind": "html_table",
                    "tableKey": "cinzentos-page-1",
                    "headers": headers,
                    "rows": rows,
                }
            ],
        }

        candidates = extract_candidates(
            self.job,
            self.page(
                "Perto do Forte do Guincho existem também alguns blocos com problemas estabelecidos.",
                artifact=artifact,
            ),
        )
        routes = [
            candidate
            for candidate in candidates
            if candidate["entity_type"] in {"sport_route", "boulder_problem"}
        ]
        by_name = {candidate["display_name"]: candidate for candidate in routes}

        self.assertEqual(len(routes), 4)
        self.assertEqual(
            set(by_name),
            {
                "Passamão / Corrimão da lagoa",
                "Via da crista",
                "Via da lagoa dos ouriços",
                "Via à esquerda dos tectos",
            },
        )
        self.assertTrue(all(candidate["entity_type"] == "sport_route" for candidate in routes))
        self.assertEqual(by_name["Passamão / Corrimão da lagoa"]["raw_payload"]["grade"]["value"], "iii")
        self.assertEqual(by_name["Via da crista"]["raw_payload"]["grade"]["value"], "iii+")
        self.assertEqual(by_name["Via da lagoa dos ouriços"]["raw_payload"]["grade"]["value"], "iii+")
        self.assertTrue(
            any(
                "Copiar" in citation["sourceText"]
                for citation in by_name["Passamão / Corrimão da lagoa"]["source_citations"]
            )
        )

    def test_html_table_explicit_boulder_metadata_keeps_unknown_grade_problem(self) -> None:
        values = ["7", "Boulder Abano", "Bloco do Abano 7", "?", "0", "Boulder", "Boulder"]
        artifact = {
            "source": {
                "kind": "web_snapshot",
                "sourceUrl": "https://www.cabodaroca.pt/sectores/cinzentos?comp-m5wmiij0_page=2",
            },
            "tables": [
                {
                    "kind": "html_table",
                    "tableKey": "cinzentos-page-2",
                    "headers": ["#", "Sub Sector", "Route Name", "Grade", "Quality", "Style", "Type"],
                    "rows": [
                        {
                            "rowIndex": 1,
                            "text": " | ".join(values),
                            "cells": [
                                {"columnIndex": column_index, "text": value}
                                for column_index, value in enumerate(values)
                            ],
                        }
                    ],
                }
            ],
        }

        candidates = extract_candidates(self.job, self.page("Guincho", artifact=artifact, page_number=2))
        routes = [
            candidate
            for candidate in candidates
            if candidate["entity_type"] in {"sport_route", "boulder_problem"}
        ]

        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0]["entity_type"], "boulder_problem")
        self.assertEqual(routes[0]["display_name"], "Bloco do Abano 7")
        self.assertEqual(routes[0]["raw_payload"]["grade"]["value"], "?")


if __name__ == "__main__":
    unittest.main()

import unittest
from unittest.mock import patch
from PIL import Image, ImageDraw, ImageFont
from climbing_ingest_worker.ocr_regions import (
    admit_region, apply_action, classify_regions, extract_region_set,
    parser_gap_for_action, validate_action, native_aligned_text_rows, run_recipe,
)


class OcrRegionsTest(unittest.TestCase):
    def test_tight_text_layout_recovers_full_glyphs_without_changing_source(self):
        image=Image.new('RGB',(1200,1600),'white')
        draw=ImageDraw.Draw(image)
        font=ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',32)
        draw.text((100,200),'Moonlit Arete 6a',font=font,fill='black')
        before=image.tobytes()
        # The detector's top edge clips several source pixels from each glyph.
        box={'x':100/1200,'y':210/1600,'width':300/1200,'height':24/1600}
        result=extract_region_set(image,{'regions':[{'role':'text','boundingBox':box}]},manifest={})['regions'][0]
        self.assertTrue(any(item['text']=='Moonlit Arete 6a' for item in result['hypotheses']))
        self.assertEqual(result['layoutBoundingBox'],box)
        self.assertEqual(image.tobytes(),before)

    def test_table_rule_removal_requires_both_axes_and_preserves_source_bytes(self):
        from climbing_ingest_worker.ocr_regions import _prepare_image, RECIPES
        image=Image.new("L",(400,300),"white")
        draw=ImageDraw.Draw(image)
        draw.line((20,50,380,50),fill=0,width=2)
        draw.line((20,250,380,250),fill=0,width=2)
        before=image.tobytes()
        prepared,_=_prepare_image(image,{**RECIPES["table_rules_gray_psm6"],"maxScale":1})
        self.assertEqual(prepared.tobytes(),before)
        draw.line((20,50,20,250),fill=0,width=2)
        draw.line((380,50,380,250),fill=0,width=2)
        draw.rectangle((100,100,112,114),fill=0)
        original=image.tobytes()
        prepared,_=_prepare_image(image,{**RECIPES["table_rules_gray_psm6"],"maxScale":1})
        self.assertEqual(prepared.getpixel((200,50)),255)
        self.assertEqual(prepared.getpixel((105,105)),0)
        self.assertEqual(image.tobytes(),original)

    def test_timed_out_recipe_retains_rejected_attempt_without_hiding_engine_failure(self):
        image=Image.new("RGB",(40,40),"white")
        with patch("pytesseract.image_to_data",side_effect=RuntimeError("Tesseract process timeout")):
            result=run_recipe(image,"contrast_psm6")
        self.assertEqual(result["rejectionReason"],"ocr_timeout")
        self.assertEqual(result["words"],[])
        self.assertEqual(result["text"],"")
        self.assertIsNone(result["confidence"])
        self.assertTrue(result["hypothesisId"])
        with patch("pytesseract.image_to_data",side_effect=RuntimeError("missing trained data")), self.assertRaisesRegex(RuntimeError,"missing trained data"):
            run_recipe(image,"contrast_psm6")

    def test_native_aligned_columns_propose_rows_but_never_admit_uncorroborated_text(self):
        blocks=[]
        for index,name in enumerate(("Pedra Bonita","Via da Rocha","Outra Via")):
            for x,width,text in ((.05,.04,f"{index+1}."),(.13,.2,name),(.4,.04,"6a")):
                blocks.append({"text":text,"boundingBox":{"x":x,"y":.1+index*.05,"width":width,"height":.025},"origin":"source_native"})
        rows=native_aligned_text_rows(blocks,[{"role":"picture","boundingBox":{"x":0,"y":0,"width":1,"height":1}}])
        self.assertEqual(len(rows),3)
        self.assertTrue(all(row["layoutRoleConflict"] for row in rows))
        self.assertEqual(rows[0]["nativeRowText"],"1. Pedra Bonita 6a")
        self.assertEqual(native_aligned_text_rows(blocks[:6],[]),[])
        def empty(image,recipe):
            return {"recipe":recipe,"text":"","confidence":None,"words":[],"rejectionReason":"empty_ocr"}
        extracted=extract_region_set(Image.new("RGB",(600,500),"white"),{"regions":rows},manifest={},native_blocks=blocks,recipe_runner=empty)
        self.assertTrue(all(not row["ordinaryProse"] for row in extracted["regions"]))

    def test_native_chart_grade_counts_do_not_become_route_rows(self):
        blocks=[]
        for index,grade in enumerate(("6a","6b","6c")):
            for x,width,text in ((.05,.04,str(index+1)),(.4,.04,grade)):
                blocks.append({"text":text,"boundingBox":{"x":x,"y":.1+index*.05,"width":width,"height":.025}})
        self.assertEqual(native_aligned_text_rows(blocks,[]),[])

    def test_repeated_native_columns_cover_unreadable_interior_values_without_inventing_them(self):
        blocks=[]
        for index,(name,value) in enumerate((("North Arete","V3"),("Middle Wall","V4"),("Rock Face","bad OCR"),("South Arete","V2"))):
            for x,width,text in ((.05,.04,str(index+1)),(.13,.2,name),(.4,.05,value)):
                blocks.append({"text":text,"boundingBox":{"x":x,"y":.1+index*.05,"width":width,"height":.025}})
        blocks.append({"text":"5. Outside known list","boundingBox":{"x":.05,"y":.36,"width":.3,"height":.025}})
        rows=native_aligned_text_rows(blocks,[])
        self.assertEqual(len(rows),4)
        self.assertEqual(rows[2]["nativeRowText"],"3 Rock Face bad OCR")
        box=rows[2]["boundingBox"]
        self.assertLessEqual(box["x"],.05)
        self.assertGreaterEqual(box["x"]+box["width"],.45)
        self.assertTrue(all("Outside" not in row["nativeRowText"] for row in rows))
        self.assertTrue(all("admittedText" not in row for row in rows))

    def region(self, role="text", texts=("Mecósdino V7", "Mecósdino V7")):
        return {"regionId": "region:one", "cropSha256": "a" * 64, "role": role,
                "boundingBox": {"x": .1, "y": .1, "width": .8, "height": .3},
                "hypotheses": [{"hypothesisId": f"ocr:{i}", "recipe": recipe, "text": text, "confidence": 78, "rejectionReason": None}
                               for i, (recipe, text) in enumerate(zip(("deskew_gray_psm6", "contrast_psm6"), texts))]}

    def action(self, action, **kwargs):
        return {"action": action, "regionId": "region:one", "cropSha256": "a" * 64, "reason": "Viewed exact source crop", **kwargs}

    def test_variant_agreement_preserves_diacritics_and_real_confidence(self):
        result = admit_region(self.region())
        self.assertEqual(result["admittedText"], "Mecósdino V7")
        self.assertEqual(result["admissionBasis"], "ocr_variant_agreement")
        self.assertEqual(result["hypotheses"][0]["confidence"], 78)

    def test_disagreement_or_repeat_same_recipe_does_not_admit(self):
        region = self.region(texts=("Mecósdino V7", "Mecosdino V8"))
        self.assertFalse(admit_region(region)["ordinaryProse"])

    def test_native_text_requires_independent_agreement(self):
        region = self.region(texts=("Different", "Disagree"))
        region["nativeText"] = "Mecósdino V7"
        self.assertFalse(admit_region(region)["ordinaryProse"])
        region["hypotheses"][0]["text"] = "Mecósdino V7"
        self.assertEqual(admit_region(region)["admissionBasis"], "native_text_agreement")
        region = self.region()
        region["hypotheses"][1]["recipe"] = region["hypotheses"][0]["recipe"]
        self.assertFalse(admit_region(region)["ordinaryProse"])

    def test_negative_photo_crack_contour_logo_border_noise_roles_never_prose(self):
        for role in ("picture", "unknown", "qr_code", "pictogram"):
            for text in ("rock 6a", "1 Crack V7", "CONTOUR 6b", "Logo V8", "IIII 7a", "m0re 6a"):
                with self.subTest(role=role, text=text):
                    result = admit_region(self.region(role, (text, text)))
                    self.assertEqual(result["admittedText"], "")
                    self.assertFalse(result["ordinaryProse"])

    def test_typed_map_and_legend_text_is_not_ordinary_prose(self):
        for role in ("topo_label", "map_label", "coordinate_text", "legend", "chart"):
            result = admit_region(self.region(role))
            self.assertTrue(result["admittedText"])
            self.assertFalse(result["ordinaryProse"])

    def test_two_retries_and_closed_recipe(self):
        region = self.region()
        action = self.action("retry_with_recipe", recipe="rotate90_psm6")
        self.assertEqual(apply_action(region, action, runtime_review_id="review", previous_retry_count=1)["retryCount"], 2)
        with self.assertRaisesRegex(ValueError, "two-attempt"):
            apply_action(region, action, runtime_review_id="review", previous_retry_count=2)
        with self.assertRaisesRegex(ValueError, "allowlisted"):
            validate_action(self.action("retry_with_recipe", recipe="shell -c arbitrary"))

    def test_visual_transcription_provenance_and_gap(self):
        region = self.region("picture", ("???", "???"))
        result = apply_action(region, self.action("ai_transcription", text="Bruce Lee", role="text", boundingBox=region["boundingBox"]), runtime_review_id="review-id")
        self.assertEqual(result["textProvenance"], {"origin": "codex_visual_transcription", "cropSha256": "a" * 64, "boundingBox": region["boundingBox"], "runtimeReviewId": "review-id", "observedInOcr": False})
        self.assertEqual(parser_gap_for_action(region, result)["findingType"], "ocr_missed_text")

    def test_suppressed_dirty_text_creates_negative_gap(self):
        region = self.region()
        result = apply_action(region, self.action("suppress"), runtime_review_id="review-id")
        self.assertEqual(result["admittedText"], "")
        self.assertEqual(parser_gap_for_action(region, result)["findingType"], "ocr_image_gibberish")

    def test_stale_crop_and_outside_transcription_rejected(self):
        region = self.region()
        with self.assertRaisesRegex(ValueError, "different immutable"):
            apply_action(region, {**self.action("retain"), "cropSha256": "b" * 64}, runtime_review_id="review")
        with self.assertRaisesRegex(ValueError, "outside"):
            apply_action(region, self.action("ai_transcription", text="new text", role="text", boundingBox={"x": 0, "y": 0, "width": 1, "height": 1}), runtime_review_id="review")

    def test_visual_box_rounding_is_clipped_to_immutable_crop(self):
        region = self.region()
        crop = region["boundingBox"]
        rounded = {**crop, "y": crop["y"] - 2e-9, "height": crop["height"] + 4e-9}
        result = apply_action(region, self.action("ai_transcription", text="new text", role="text", boundingBox=rounded), runtime_review_id="review")
        self.assertEqual(result["textProvenance"]["boundingBox"], crop)
        outside = {**crop, "height": crop["height"] + 5e-8}
        with self.assertRaisesRegex(ValueError, "outside"):
            apply_action(region, self.action("ai_transcription", text="new text", role="text", boundingBox=outside), runtime_review_id="review")

    def incomplete_table(self):
        rows=[]
        for index,values in enumerate((("1","","6a"),("2","Clear Sky","6b"))):
            cells=[{"columnIndex":column,"text":text,"boundingBox":{"x":.1+column*.2,"y":.1+index*.1,"width":.2,"height":.08}}
                   for column,text in enumerate(values)]
            rows.append({"rowIndex":index,"cells":cells,"text":" ".join(value for value in values if value)})
        rows[0]["cells"][1].update({"sourceInkPresent":True,"ocrAlternatives":[{"recipe":"a","text":"Nort Face"},{"recipe":"b","text":"North Face"}]})
        return admit_region({**self.region("table",("disagree","other")),"rows":rows,"layoutText":"1 6a\n2 Clear Sky 6b"})

    def table_action(self,region,*,text="North Face",disposition="transcribed"):
        cell=region["rows"][0]["cells"][1]
        return self.action("ai_transcription",role="table",boundingBox=region["boundingBox"],
                           text=(f"1 {text} 6a" if text else "1 6a")+"\n2 Clear Sky 6b",
                           tableCells=[{"rowIndex":0,"columnIndex":1,"boundingBox":cell["boundingBox"],"text":text,"disposition":disposition}])

    def test_visible_missing_table_cell_requires_adjudication_before_completion(self):
        from climbing_ingest_worker.ocr_regions import admitted_region_tables
        region=self.incomplete_table()
        self.assertEqual(region["tableCoverageIssues"][0]["reason"],"visible_cell_without_admitted_text")
        for action in (self.action("retain"),self.action("select_hypothesis",hypothesisId="ocr:0"),
                       self.action("ai_transcription",role="text",text="1 North Face 6a",boundingBox=region["boundingBox"])):
            with self.assertRaisesRegex(ValueError,"Incomplete table cell coverage"):
                apply_action(region,action,runtime_review_id="review")
        result=apply_action(region,self.table_action(region),runtime_review_id="review")
        self.assertEqual(result["rows"][0]["cells"][1]["text"],"North Face")
        self.assertEqual(result["tableCoverageIssues"],[])
        self.assertEqual(result["rows"][0]["cells"][1]["textProvenance"]["origin"],"codex_visual_transcription")
        self.assertEqual(len(admitted_region_tables([result])[0]["rows"]),2)

    def test_explicit_table_headers_survive_region_admission(self):
        from climbing_ingest_worker.ocr_regions import admitted_region_tables
        region=self.incomplete_table()
        artifact={"tables":[{"boundingBox":region["boundingBox"],"text":region["layoutText"],"rows":region["rows"],"headers":["No","Name","Grade"]}]}
        classified=classify_regions(artifact)[0]
        self.assertEqual(classified["headers"],["No","Name","Grade"])
        admitted=admit_region({**classified,"hypotheses":[]})
        self.assertEqual(admitted_region_tables([admitted])[0]["headers"],["No","Name","Grade"])

    def test_table_crop_keeps_clipped_outside_rules_and_original_layout_locator(self):
        image=Image.new("RGB",(1000,700),"white")
        draw=ImageDraw.Draw(image)
        for x in (50,270,500,750,890,950):
            draw.line((x,50,x,650),fill="black")
        for y in range(50,651,40):
            draw.line((50,y,950,y),fill="black")
        box={"x":.05,"y":50/700,"width":.9,"height":600/700}
        def empty(image,recipe):
            return {"recipe":recipe,"text":"","confidence":None,"words":[],"rejectionReason":"empty_ocr"}
        result=extract_region_set(image,{"regions":[{"role":"table","boundingBox":box}]},manifest={},recipe_runner=empty)["regions"][0]
        self.assertEqual(result["layoutBoundingBox"],box)
        self.assertLess(result["sourcePixelBox"][0],50)
        self.assertGreater(result["sourcePixelBox"][2],950)
        self.assertEqual(result["tableStructureHypotheses"][0]["method"],"complete_source_rule_grid_v1")
        self.assertTrue(all(len(row["cells"])==5 for row in result["rows"]))

    def test_table_cell_transcription_rejects_forged_box_missing_coverage_and_new_cells(self):
        import copy
        region=self.incomplete_table()
        for mutate in (lambda action:action.pop("tableCells"),
                       lambda action:action["tableCells"][0].update({"columnIndex":4}),
                       lambda action:action["tableCells"][0]["boundingBox"].update({"width":.19}),
                       lambda action:action.update({"text":"Invented unrelated transcript"}),
                       lambda action:action["tableCells"].append(copy.deepcopy(action["tableCells"][0]))):
            action=copy.deepcopy(self.table_action(region));mutate(action)
            with self.assertRaises(ValueError): apply_action(region,action,runtime_review_id="review")

    def test_explicit_uncertain_cell_preserves_evidence_and_excludes_only_its_row(self):
        from climbing_ingest_worker.ocr_regions import admitted_region_tables
        region=self.incomplete_table()
        result=apply_action(region,self.table_action(region,text="",disposition="uncertain"),runtime_review_id="review")
        self.assertEqual(len(result["tableUnresolvedCells"]),1)
        self.assertEqual([row["rowIndex"] for row in admitted_region_tables([result])[0]["rows"]],[1])
        self.assertEqual(result["rows"][0]["cells"][1]["ocrAlternatives"],region["rows"][0]["cells"][1]["ocrAlternatives"])

    def test_actual_ink_in_an_empty_ocr_cell_survives_as_explicit_coverage_issue(self):
        from climbing_ingest_worker.rendered_tables import recover_region_table
        image=Image.new("RGB",(300,120),"white")
        draw=ImageDraw.Draw(image)
        draw.text((110,10),"Visible source",fill="black")
        geometry={"rows":[[[0,0,100,60],[100,0,200,60],[200,0,300,60]],[[0,60,100,120],[100,60,200,120],[200,60,300,120]]]}
        region={"role":"table","sourcePixelBox":[0,0,300,120],"hypotheses":[{"recipe":"a","words":[]},{"recipe":"b","words":[]}]}
        with patch("climbing_ingest_worker.rendered_tables.bounded_table_structure",return_value=[geometry]):
            recovered=recover_region_table(image,region,page_width=300,page_height=120)
        from climbing_ingest_worker.ocr_regions import table_coverage_issues
        self.assertEqual([(issue["rowIndex"],issue["columnIndex"]) for issue in table_coverage_issues(recovered)],[(0,1)])
        retries=[{"recipe":recipe,"words":[{"text":"Visible source","pixelBox":[110,10,72,12],"confidence":90}]} for recipe in ("retry-a","retry-b")]
        with patch("climbing_ingest_worker.rendered_tables.bounded_table_structure",side_effect=AssertionError("Retry must retain existing immutable geometry")):
            refreshed=recover_region_table(image,{**recovered,"layoutText":"old partial layout","hypotheses":retries},page_width=300,page_height=120,refresh=True)
        self.assertEqual(refreshed["rows"][0]["cells"][1]["text"],"Visible source")
        self.assertEqual(table_coverage_issues(refreshed),[])
        self.assertEqual(refreshed["rows"][0]["cells"][1]["boundingBox"],recovered["rows"][0]["cells"][1]["boundingBox"])

    def test_picture_only_page_never_invokes_text_ocr(self):
        image = Image.new("RGB", (200, 300), "gray")
        def fail(*args):
            self.fail("Unclassified picture pixels reached ordinary OCR")
        result = extract_region_set(image, {"imageRegions": [{"boundingBox": {"x": 0, "y": 0, "width": 1, "height": 1}}]}, manifest={"test": "synthetic"}, recipe_runner=fail)
        self.assertEqual(result["regions"][0]["hypotheses"], [])

    def test_region_overflow_and_invalid_bounds_fail(self):
        with self.assertRaisesRegex(ValueError, "256"):
            classify_regions({"regions": [{"role": "text", "boundingBox": {"x": 0, "y": 0, "width": 1, "height": 1}}] * 257})
        with self.assertRaises(ValueError):
            classify_regions({"regions": [{"role": "text", "boundingBox": {"x": .9, "y": 0, "width": .5, "height": 1}}]})


if __name__ == "__main__":
    unittest.main()
